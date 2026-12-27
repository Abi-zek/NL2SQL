package com.nl2sql.metadata.execution;

import com.nl2sql.metadata.connection.JdbcConnectionManager;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.sql.Connection;
import java.sql.Date;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.Statement;
import java.sql.Timestamp;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

@Service
public class JdbcExecutionService {

    private static final Pattern NAMED_PARAM = Pattern.compile("(?<!:):([a-zA-Z_][a-zA-Z0-9_]*)");

    private final JdbcConnectionManager connectionManager;
    private final ApprovalEnvelopeVerifier verifier;
    private final int defaultMaxRows;
    private final int defaultTimeoutMs;

    public JdbcExecutionService(
            JdbcConnectionManager connectionManager,
            ApprovalEnvelopeVerifier verifier,
            @Value("${nl2sql.execution.max-rows:1000}") int defaultMaxRows,
            @Value("${nl2sql.execution.timeout-ms:60000}") int defaultTimeoutMs
    ) {
        this.connectionManager = connectionManager;
        this.verifier = verifier;
        this.defaultMaxRows = defaultMaxRows;
        this.defaultTimeoutMs = defaultTimeoutMs;
    }

    public ExecutionResult executeApproved(ExecutionRequest request) throws SQLException {
        verifier.verify(request);

        int maxRows = request.maxRows() != null && request.maxRows() > 0
                ? Math.min(request.maxRows(), defaultMaxRows)
                : defaultMaxRows;
        int timeoutMs = request.timeoutMs() != null && request.timeoutMs() > 0
                ? Math.min(request.timeoutMs(), defaultTimeoutMs)
                : defaultTimeoutMs;

        Map<String, ExecutionRequest.ParameterItem> paramMap = new LinkedHashMap<>();
        if (request.parameters() != null) {
            for (var p : request.parameters()) {
                paramMap.put(stripPrefix(p.name()), p);
            }
        }

        List<ExecutionRequest.ParameterItem> orderedParams = new ArrayList<>();
        String jdbcSql = rewriteNamedParameters(request.sql(), paramMap, orderedParams);

        long startNs = System.nanoTime();
        String executionId = UUID.randomUUID().toString();

        try (Connection conn = connectionManager.getConnection()) {
            conn.setAutoCommit(false);
            conn.setReadOnly(true);

            try (Statement guardStmt = conn.createStatement()) {
                guardStmt.execute("SET TRANSACTION READ ONLY");
                guardStmt.execute("SET LOCAL statement_timeout = " + timeoutMs);
            }

            try (PreparedStatement stmt = conn.prepareStatement(jdbcSql)) {
                stmt.setFetchSize(200);
                stmt.setMaxRows(maxRows + 1);
                stmt.setQueryTimeout(Math.max(1, (timeoutMs + 999) / 1000));

                for (int i = 0; i < orderedParams.size(); i++) {
                    bindParameter(stmt, i + 1, orderedParams.get(i));
                }

                try (ResultSet rs = stmt.executeQuery()) {
                    ResultSetMetaData meta = rs.getMetaData();
                    int colCount = meta.getColumnCount();
                    List<String> columns = new ArrayList<>(colCount);
                    for (int c = 1; c <= colCount; c++) {
                        columns.add(meta.getColumnLabel(c));
                    }

                    List<Map<String, Object>> rows = new ArrayList<>();
                    boolean truncated = false;
                    while (rs.next()) {
                        if (rows.size() >= maxRows) {
                            truncated = true;
                            break;
                        }
                        Map<String, Object> row = new LinkedHashMap<>();
                        for (int c = 1; c <= colCount; c++) {
                            row.put(columns.get(c - 1), rs.getObject(c));
                        }
                        rows.add(row);
                    }

                    long elapsedMs = (System.nanoTime() - startNs) / 1_000_000;
                    return new ExecutionResult(executionId, columns, rows, rows.size(), truncated, elapsedMs);
                }
            } finally {
                try {
                    conn.rollback();
                } catch (SQLException ignored) {
                }
            }
        }
    }

    static String rewriteNamedParameters(
            String sql,
            Map<String, ExecutionRequest.ParameterItem> paramMap,
            List<ExecutionRequest.ParameterItem> orderedOut
    ) {
        StringBuilder out = new StringBuilder(sql.length());
        int n = sql.length();
        boolean inSingleQuote = false;
        int i = 0;
        while (i < n) {
            char ch = sql.charAt(i);
            if (ch == '\'') {
                out.append(ch);
                if (inSingleQuote && i + 1 < n && sql.charAt(i + 1) == '\'') {
                    out.append('\'');
                    i += 2;
                    continue;
                }
                inSingleQuote = !inSingleQuote;
                i++;
                continue;
            }
            if (!inSingleQuote && ch == ':') {
                if (i + 1 < n && sql.charAt(i + 1) == ':') {
                    out.append("::");
                    i += 2;
                    continue;
                }
                if (i + 1 < n && isIdentStart(sql.charAt(i + 1))) {
                    int end = i + 2;
                    while (end < n && isIdentPart(sql.charAt(end))) {
                        end++;
                    }
                    String name = sql.substring(i + 1, end);
                    ExecutionRequest.ParameterItem item = paramMap.get(name);
                    if (item == null) {
                        throw new IllegalArgumentException("Missing declared parameter for placeholder :" + name);
                    }
                    orderedOut.add(item);
                    out.append('?');
                    i = end;
                    continue;
                }
            }
            out.append(ch);
            i++;
        }
        return out.toString();
    }

    private static boolean isIdentStart(char c) {
        return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
    }

    private static boolean isIdentPart(char c) {
        return isIdentStart(c) || (c >= '0' && c <= '9');
    }

    private static void bindParameter(PreparedStatement stmt, int index, ExecutionRequest.ParameterItem item) throws SQLException {
        Object val = item.value();
        if (val == null) {
            stmt.setObject(index, null);
            return;
        }
        String dtype = item.dataType() == null ? "text" : item.dataType().toLowerCase(Locale.ROOT);
        switch (dtype) {
            case "int", "integer", "int4" -> stmt.setInt(index, Integer.parseInt(val.toString()));
            case "bigint", "int8", "long" -> stmt.setLong(index, Long.parseLong(val.toString()));
            case "numeric", "decimal" -> stmt.setBigDecimal(index, new BigDecimal(val.toString()));
            case "float", "double", "real" -> stmt.setDouble(index, Double.parseDouble(val.toString()));
            case "boolean", "bool" -> stmt.setBoolean(index, Boolean.parseBoolean(val.toString()));
            case "date" -> stmt.setDate(index, Date.valueOf(val.toString().trim()));
            case "timestamp", "timestamptz" -> {
                String rawTs = val.toString().trim();
                try {
                    stmt.setTimestamp(index, Timestamp.from(java.time.Instant.parse(rawTs)));
                } catch (Exception ignored) {
                    stmt.setTimestamp(index, Timestamp.valueOf(rawTs.replace('T', ' ')));
                }
            }
            default -> stmt.setString(index, val.toString());
        }
    }

    private static String stripPrefix(String name) {
        if (name == null) return "";
        int idx = 0;
        while (idx < name.length() && (name.charAt(idx) == ':' || name.charAt(idx) == '$' || name.charAt(idx) == '@')) {
            idx++;
        }
        return name.substring(idx);
    }
}

