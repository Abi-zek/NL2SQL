package com.nl2sql.metadata.execution;

import com.fasterxml.jackson.annotation.JsonAlias;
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
        String token
) {
    public record ParameterItem(
            String name,
            Object value,
            @JsonAlias("data_type") String dataType
    ) {
    }
}
