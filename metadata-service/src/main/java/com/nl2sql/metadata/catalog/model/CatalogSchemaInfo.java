package com.nl2sql.metadata.catalog.model;

public record CatalogSchemaInfo(
        Long id,
        String databaseType,
        String catalogName,
        String schemaName
) {
}
