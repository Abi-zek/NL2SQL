package com.nl2sql.metadata.execution;

public record ExecutionStatusResponse(
        String executionId,
        String status,
        String userId,
        String connectionId,
        long startedAtMs,
        Long finishedAtMs,
        long elapsedMs,
        Integer rowCount,
        String error
) {
}
