package com.nl2sql.metadata.execution;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class ApprovalEnvelopeVerifierTest {

    private static final String SECRET = "test-signing-secret-32-chars-min!!";
    private final ObjectMapper mapper = new ObjectMapper();
    private final ApprovalEnvelopeVerifier verifier = new ApprovalEnvelopeVerifier(mapper, SECRET);

    @Test
    void verifiesValidSignedEnvelopeAndRejectsTampering() throws Exception {
        Instant now = Instant.parse("2026-12-18T12:00:00Z");
        long exp = now.plusSeconds(300).getEpochSecond();

        ExecutionRequest base = new ExecutionRequest(
                "app-1", "qv-1",
                "SELECT a.account_id FROM public.accounts a WHERE a.status = :status LIMIT 10",
                "postgresql",
                List.of(new ExecutionRequest.ParameterItem("status", "Active", "text")),
                "", "alice", "sess-1", "conn-pg-banking", "snap-2", 500, 10000, ""
        );
        String hash = verifier.computeExecutionHash(base);
        String token = signClaims(Map.of(
                "approval_id", "app-1",
                "query_version_id", "qv-1",
                "sql_sha256", hash,
                "user_id", "alice",
                "session_id", "sess-1",
                "connection_id", "conn-pg-banking",
                "exp", exp
        ));

        ExecutionRequest valid = new ExecutionRequest(
                base.approvalId(), base.queryVersionId(), base.sql(), base.dialect(), base.parameters(),
                hash, base.userId(), base.sessionId(), base.connectionId(), base.metadataVersion(),
                base.maxRows(), base.timeoutMs(), token
        );
        verifier.verify(valid, now);

        // Tampered SQL must fail hash verification
        ExecutionRequest tamperedSql = new ExecutionRequest(
                valid.approvalId(), valid.queryVersionId(),
                "SELECT a.account_id FROM public.accounts a WHERE a.status = :status LIMIT 999",
                valid.dialect(), valid.parameters(), valid.sqlSha256(),
                valid.userId(), valid.sessionId(), valid.connectionId(), valid.metadataVersion(),
                valid.maxRows(), valid.timeoutMs(), valid.token()
        );
        assertThrows(SecurityException.class, () -> verifier.verify(tamperedSql, now));

        // Replay of already-consumed approvalId must fail
        assertThrows(SecurityException.class, () -> verifier.verify(valid, now));

        // SQL comments and system catalog probing must fail
        ExecutionRequest commentSql = new ExecutionRequest(
                "app-2", "qv-1",
                "SELECT a.account_id FROM public.accounts a -- comment",
                valid.dialect(), List.of(), valid.sqlSha256(),
                valid.userId(), valid.sessionId(), valid.connectionId(), valid.metadataVersion(),
                valid.maxRows(), valid.timeoutMs(), valid.token()
        );
        assertThrows(SecurityException.class, () -> verifier.verify(commentSql, now));

        // Expired token must fail
        assertThrows(SecurityException.class, () -> verifier.verify(valid, now.plusSeconds(600)));
    }

    @Test
    void rewritesNamedParametersSafely() {
        List<ExecutionRequest.ParameterItem> ordered = new ArrayList<>();
        String rewritten = JdbcExecutionService.rewriteNamedParameters(
                "SELECT * FROM public.accounts WHERE status = :st AND balance > :min_bal",
                Map.of(
                        "st", new ExecutionRequest.ParameterItem("st", "Active", "text"),
                        "min_bal", new ExecutionRequest.ParameterItem("min_bal", 100, "int")
                ),
                ordered
        );
        assertEquals("SELECT * FROM public.accounts WHERE status = ? AND balance > ?", rewritten);
        assertEquals(2, ordered.size());
        assertEquals("st", ordered.get(0).name());
        assertEquals("min_bal", ordered.get(1).name());
    }

    private String signClaims(Map<String, Object> claims) throws Exception {
        String raw = mapper.writeValueAsString(claims);
        String b64Body = Base64.getUrlEncoder().withoutPadding().encodeToString(raw.getBytes(StandardCharsets.UTF_8));
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(SECRET.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        String b64Sig = Base64.getUrlEncoder().withoutPadding().encodeToString(mac.doFinal(b64Body.getBytes(StandardCharsets.US_ASCII)));
        return b64Body + "." + b64Sig;
    }
}
