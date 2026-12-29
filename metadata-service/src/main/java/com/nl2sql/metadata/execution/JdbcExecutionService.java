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
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

@Service
public class JdbcExecutionService {

    private static final Pattern NAMED_PARAM = Pattern.compile("(?<!:):([a-zA-Z_][a-zA-Z0-9_]*)");
    private static final long RETENTION_MS = 10 * 60 * 1000L;

    private final JdbcConnectionManager connectionManager;
    private final ApprovalEnvelopeVerifier verifier;
    private final int defaultMaxRows;
    private final int defaultTimeoutMs;
    private final ConcurrentHashMap<String, ActiveExecution> executions = new ConcurrentHashMap<>();

    private static final class ActiveExecution {
        final String executionId;
        final String userId;
        final String connectionId;
        final long startedAtMs;
        final AtomicBoolean cancelRequested = new AtomicBoolean(false);
        final AtomicReference<String> status = new AtomicReference<>("RUNNING");
        final AtomicReference<PreparedStatement> statementRef = new AtomicReference<>();
        volatile Long finishedAtMs;
        volatile Integer rowCount;
        volatile String error;

        ActiveExecution(String executionId, String userId, String connectionId, long startedAtMs) {
            this.executionId = executionId;
            this.userId = userId;
            this.connectionId = connectionId;
            this.startedAtMs = startedAtMs;
        }

        ExecutionStatusResponse toResponse() {
            long end = finishedAtMs != null ? finishedAtMs : System.currentTimeMillis();
            return new ExecutionStatusResponse(
                    executionId,
                    status.get(),
                    userId,
                    connectionId,
                    startedAtMs,
                    finishedAtMs,
                    Math.max(0L, end - startedAtMs),
                    rowCount,
                    error
            );
        }
    }

    public JdbcExecutionService(
            JdbcConnectionManager connectionManager,
            ApprovalEnvelopeVerifier verifier,
            @Value("${nl2sql.execution.max-rows:1000}") int defaultMaxRows,
            @Value("${nl2sql.execution.timeout-ms:15000}") int defaultTimeoutMs
    ) {
        this.connectionManager = connectionManager;
        this.verifier = verifier;
        this.defaultMaxRows = defaultMaxRows;
        this.defaultTimeoutMs = defaultTimeoutMs;
    }

    private void cleanupOldExecutions(long nowMs) {
        executions.entrySet().removeIf(entry -> {
            Long finished = entry.getValue().finishedAtMs;
            return finished != null && (nowMs - finished) > RETENTION_MS;
        });
    }

    public ExecutionStatusResponse getStatus(String executionId) {
        ActiveExecution active = executions.get(executionId);
        return active == null ? null : active.toResponse();
    }

    public ExecutionStatusResponse cancelExecution(String executionId) {
        ActiveExecution active = executions.get(executionId);
        if (active == null) {
            return null;
        }
        if ("RUNNING".equals(active.status.get())) {
            active.cancelRequested.set(true);
            active.status.set("CANCELLED");
            active.error = "Execution cancelled by user.";
            active.finishedAtMs = System.currentTimeMillis();
            PreparedStatement stmt = active.statementRef.get();
            if (stmt != null) {
                try {
                    stmt.cancel();
                } catch (SQLException ignored) {
                }
            }
        }
        return active.toResponse();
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
        long nowMs = System.currentTimeMillis();
        cleanupOldExecutions(nowMs);
        String executionId = (request.executionId() != null && !request.executionId().isBlank())
                ? request.executionId().trim()
                : UUID.randomUUID().toString();
        ActiveExecution active = new ActiveExecution(executionId, request.userId(), request.connectionId(), nowMs);
        executions.put(executionId, active);

        try (Connection conn = connectionManager.getConnection()) {
            conn.setAutoCommit(false);
            conn.setReadOnly(true);

            try (Statement guardStmt = conn.createStatement()) {
                guardStmt.execute("SET TRANSACTION READ ONLY");
                guardStmt.execute("SET LOCAL statement_timeout = " + timeoutMs);
            }

            try (PreparedStatement stmt = conn.prepareStatement(jdbcSql)) {
                active.statementRef.set(stmt);
                if (active.cancelRequested.get()) {
                    throw new IllegalStateException("Execution cancelled by user.");
                }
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
                    Map<String, String> columnTypes = new LinkedHashMap<>(colCount);
                    for (int c = 1; c <= colCount; c++) {
                        String label = meta.getColumnLabel(c);
                        columns.add(label);
                        String typeName = meta.getColumnTypeName(c);
                        columnTypes.put(label, typeName == null ? "" : typeName);
                    }

                    List<Map<String, Object>> rows = new ArrayList<>();
                    boolean truncated = false;
                    while (rs.next()) {
                        if (active.cancelRequested.get()) {
                            throw new IllegalStateException("Execution cancelled by user.");
                        }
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
                    active.rowCount = rows.size();
                    active.status.set("COMPLETED");
                    active.finishedAtMs = System.currentTimeMillis();
                    return new ExecutionResult(executionId, columns, rows, rows.size(), truncated, elapsedMs, columnTypes);
                }
            } finally {
                active.statementRef.set(null);
                try {
                    conn.rollback();
                } catch (SQLException ignored) {
                }
            }
        } catch (IllegalStateException ex) {
            active.status.set("CANCELLED");
            active.error = ex.getMessage();
            active.finishedAtMs = System.currentTimeMillis();
            throw ex;
        } catch (SQLException ex) {
            if (active.cancelRequested.get()) {
                active.status.set("CANCELLED");
                active.error = "Execution cancelled by user.";
                active.finishedAtMs = System.currentTimeMillis();
                throw new IllegalStateException("Execution cancelled by user.", ex);
            }
            String sqlState = ex.getSQLState() == null ? "" : ex.getSQLState();
            if ("57014".equals(sqlState)) {
                active.status.set("TIMED_OUT");
            } else {
                active.status.set("FAILED");
            }
            active.error = ex.getMessage();
            active.finishedAtMs = System.currentTimeMillis();
            throw ex;
        } catch (RuntimeException ex) {
            active.status.set(active.cancelRequested.get() ? "CANCELLED" : "FAILED");
            active.error = ex.getMessage();
            active.finishedAtMs = System.currentTimeMillis();
            throw ex;
        }
    }

    static String rewriteNamedParameters(
            String sql,
            Map<String, ExecutionRequest.ParameterItem> paramMap,
            List<ExecutionRequest.ParameterItem> orderedOut
    ) {
        StringBuilder out = new StringBuilder();
        Matcher m = NAMED_PARAM.matcher(sql);
        int last = 0;
        while (m.find()) {
            out.append(sql, last, m.start());
            String name = m.group(1);
            ExecutionRequest.ParameterItem item = paramMap.get(name);
            if (item == null) {
                throw new IllegalArgumentException("Missing declared parameter for placeholder :" + name);
            }
            orderedOut.add(item);
            out.append('?');
            last = m.end();
        }
        out.append(sql, last, sql.length());
        return out.toString();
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
            case "date" -> stmt.setDate(index, Date.valueOf(val.toString()));
            case "timestamp", "timestamptz" -> stmt.setTimestamp(index, Timestamp.from(java.time.Instant.parse(val.toString())));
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
