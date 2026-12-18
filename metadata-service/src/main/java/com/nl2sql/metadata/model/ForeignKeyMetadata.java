package com.nl2sql.metadata.model;

import java.util.List;

public record ForeignKeyMetadata(
        String constraintName,
        String sourceSchema,
        String sourceTable,
        List<String> sourceColumns,
        String targetSchema,
        String targetTable,
        List<String> targetColumns,
        short updateRule,
        short deleteRule
) {
}
