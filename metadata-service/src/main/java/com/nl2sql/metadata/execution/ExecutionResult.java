package com.nl2sql.metadata.execution;

import java.util.List;
import java.util.Map;

public record ExecutionResult(
        String executionId,
        List<String> columns,
        List<Map<String, Object>> rows,
        int rowCount,
        boolean truncated,
        long executionMs,
        Map<String, String> columnTypes
) {
    public ExecutionResult(
            String executionId,
            List<String> columns,
            List<Map<String, Object>> rows,
            int rowCount,
            boolean truncated,
            long executionMs
    ) {
        this(executionId, columns, rows, rowCount, truncated, executionMs, Map.of());
    }
}
