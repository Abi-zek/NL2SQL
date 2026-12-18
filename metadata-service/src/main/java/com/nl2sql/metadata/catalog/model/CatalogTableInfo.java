package com.nl2sql.metadata.catalog.model;

public record CatalogTableInfo(
        Long id,
        String schemaName,
        String tableName,
        String tableType,
        String remarks
) {
}
