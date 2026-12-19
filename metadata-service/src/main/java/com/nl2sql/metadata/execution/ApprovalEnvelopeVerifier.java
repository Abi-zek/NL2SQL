package com.nl2sql.metadata.execution;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Base64;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;

@Component
public class ApprovalEnvelopeVerifier {

    private static final Pattern MULTI_WS = Pattern.compile("\\s+");
    private static final Pattern FORBIDDEN_SQL = Pattern.compile(
            "\\b(insert|update|delete|drop|alter|truncate|create|merge|grant|revoke|copy|call|execute|pg_sleep|dblink|pg_read_file|pg_read_binary_file|pg_ls_dir|pg_terminate_backend|lo_import|lo_export)\\b",
            Pattern.CASE_INSENSITIVE
    );
    private static final Pattern SYSTEM_SCHEMA = Pattern.compile(
            "\\b(pg_catalog|information_schema)\\s*\\.",
            Pattern.CASE_INSENSITIVE
    );

    private final ObjectMapper objectMapper;
    private final String signingSecret;
    private final ConcurrentHashMap<String, Long> consumedApprovals = new ConcurrentHashMap<>();

    public ApprovalEnvelopeVerifier(
            ObjectMapper objectMapper,
            @Value("${nl2sql.approval.signing-secret:}") String signingSecret
    ) {
        this.objectMapper = objectMapper;
        this.signingSecret = signingSecret == null ? "" : signingSecret;
    }

    public void verify(ExecutionRequest req) {
        verify(req, Instant.now());
    }

    public void verify(ExecutionRequest req, Instant now) {
        if (signingSecret.length() < 16) {
            throw new SecurityException("Execution signing secret is not configured.");
        }
        if (req == null || req.token() == null || req.token().isBlank()) {
            throw new SecurityException("Missing approval token.");
        }
        if (req.sql() == null || req.sql().isBlank()) {
            throw new IllegalArgumentException("SQL must not be empty.");
        }
        verifyReadOnlyShape(req.sql());

        String[] parts = req.token().split("\\.");
        if (parts.length != 2) {
            throw new SecurityException("Malformed approval token.");
        }

        String b64Body = parts[0];
        String b64Sig = parts[1];
        byte[] expectedSig = hmacSha256(b64Body.getBytes(StandardCharsets.US_ASCII));
        byte[] actualSig;
        try {
            actualSig = Base64.getUrlDecoder().decode(b64Sig);
        } catch (IllegalArgumentException ex) {
            throw new SecurityException("Invalid approval token signature encoding.");
        }
        if (!MessageDigest.isEqual(expectedSig, actualSig)) {
            throw new SecurityException("Approval token signature mismatch.");
        }

        JsonNode claims;
        try {
            byte[] decoded = Base64.getUrlDecoder().decode(b64Body);
            claims = objectMapper.readTree(decoded);
        } catch (Exception ex) {
            throw new SecurityException("Failed to decode approval token claims.");
        }

        long exp = claims.path("exp").asLong(0);
        if (now.getEpochSecond() >= exp) {
            throw new SecurityException("Approval token has expired.");
        }

        assertClaimMatches(claims, "approval_id", req.approvalId());
        assertClaimMatches(claims, "query_version_id", req.queryVersionId());
        assertClaimMatches(claims, "sql_sha256", req.sqlSha256());
        assertClaimMatches(claims, "user_id", req.userId());
        assertClaimMatches(claims, "session_id", req.sessionId());
        assertClaimMatches(claims, "connection_id", req.connectionId());

        String recomputedHash = computeExecutionHash(req);
        if (!MessageDigest.isEqual(
                recomputedHash.getBytes(StandardCharsets.UTF_8),
                req.sqlSha256().getBytes(StandardCharsets.UTF_8))) {
            throw new SecurityException("Execution payload hash mismatch.");
        }

        // Evict expired replay entries and enforce single-use at the Java boundary
        long nowSec = now.getEpochSecond();
        consumedApprovals.entrySet().removeIf(e -> e.getValue() <= nowSec);
        if (consumedApprovals.putIfAbsent(req.approvalId(), exp) != null) {
            throw new SecurityException("Approval token replay detected at execution boundary.");
        }
    }

    public String computeExecutionHash(ExecutionRequest req) {
        try {
            List<ExecutionRequest.ParameterItem> params = req.parameters() == null ? List.of() : req.parameters();
            List<Map<String, Object>> canonicalParams = params.stream()
                    .map(p -> {
                        Map<String, Object> m = new TreeMap<>();
                        m.put("data_type", p.dataType() == null ? "text" : p.dataType());
                        m.put("name", stripParamPrefix(p.name()));
                        m.put("value", p.value());
                        return m;
                    })
                    .sorted(Comparator.comparing(m -> String.valueOf(m.get("name"))))
                    .toList();

            Map<String, Object> payload = new TreeMap<>();
            payload.put("connection_id", req.connectionId());
            payload.put("dialect", req.dialect() == null ? "postgresql" : req.dialect().toLowerCase(Locale.ROOT));
            payload.put("metadata_version", req.metadataVersion());
            payload.put("parameters", canonicalParams);
            payload.put("session_id", req.sessionId());
            payload.put("sql", normalizeSql(req.sql()));
            payload.put("user_id", req.userId());

            String json = objectMapper.writeValueAsString(payload);
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(json.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                hex.append(String.format("%02x", b));
            }
            return hex.toString();
        } catch (Exception ex) {
            throw new IllegalStateException("Failed to compute execution hash", ex);
        }
    }

    private void verifyReadOnlyShape(String sql) {
        String trimmed = sql.strip();
        String lower = trimmed.toLowerCase(Locale.ROOT);
        if (!(lower.startsWith("select") || lower.startsWith("with"))) {
            throw new SecurityException("Only single SELECT/WITH read-only queries are permitted.");
        }
        String withoutTrailingSemi = trimmed.endsWith(";")
                ? trimmed.substring(0, trimmed.length() - 1).strip()
                : trimmed;
        if (withoutTrailingSemi.contains(";")) {
            throw new SecurityException("Multiple SQL statements are prohibited.");
        }
        if (withoutTrailingSemi.contains("--") || withoutTrailingSemi.contains("/*") || withoutTrailingSemi.contains("*/")) {
            throw new SecurityException("SQL comments are prohibited at execution boundary.");
        }
        if (SYSTEM_SCHEMA.matcher(withoutTrailingSemi).find()) {
            throw new SecurityException("System catalog schema access is prohibited.");
        }
        if (FORBIDDEN_SQL.matcher(withoutTrailingSemi).find()) {
            throw new SecurityException("Disallowed SQL keyword detected at execution boundary.");
        }
    }

    private void assertClaimMatches(JsonNode claims, String key, String expected) {
        String actual = claims.path(key).asText("");
        if (expected == null || !MessageDigest.isEqual(
                actual.getBytes(StandardCharsets.UTF_8),
                expected.getBytes(StandardCharsets.UTF_8))) {
            throw new SecurityException("Approval token claim mismatch for " + key);
        }
    }

    private byte[] hmacSha256(byte[] data) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(signingSecret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return mac.doFinal(data);
        } catch (Exception ex) {
            throw new IllegalStateException("HMAC computation failed", ex);
        }
    }

    private static String normalizeSql(String sql) {
        return MULTI_WS.matcher(sql.strip()).replaceAll(" ");
    }

    private static String stripParamPrefix(String name) {
        if (name == null) return "";
        int idx = 0;
        while (idx < name.length() && (name.charAt(idx) == ':' || name.charAt(idx) == '$' || name.charAt(idx) == '@')) {
            idx++;
        }
        return name.substring(idx);
    }
}
