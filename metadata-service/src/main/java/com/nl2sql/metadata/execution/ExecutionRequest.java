package com.nl2sql.metadata.execution;

import java.util.List;

public record ExecutionRequest(
        String approvalId,
        String queryVersionId,
        String sql,
        String dialect,
        List<ParameterItem> parameters,
        String sqlSha256,
        String userId,
        String sessionId,
        String connectionId,
        String metadataVersion,
        Integer maxRows,
        Integer timeoutMs,
        String token,
        String executionId
) {
    public ExecutionRequest(
            String approvalId,
            String queryVersionId,
            String sql,
            String dialect,
            List<ParameterItem> parameters,
            String sqlSha256,
            String userId,
            String sessionId,
            String connectionId,
            String metadataVersion,
            Integer maxRows,
            Integer timeoutMs,
            String token
    ) {
        this(approvalId, queryVersionId, sql, dialect, parameters, sqlSha256, userId, sessionId, connectionId, metadataVersion, maxRows, timeoutMs, token, null);
    }

    public record ParameterItem(
            String name,
            Object value,
            String dataType
    ) {
    }
}
