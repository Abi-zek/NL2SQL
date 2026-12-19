package com.nl2sql.metadata.graph.model;

public record GraphTableNode(
        Long catalogTableId,
        String schemaName,
        String tableName,
        String tableType,
        String businessName,
        String domain
) {
}
