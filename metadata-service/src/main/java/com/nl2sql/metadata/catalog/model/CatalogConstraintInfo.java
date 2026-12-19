package com.nl2sql.metadata.catalog.model;

public record CatalogConstraintInfo(
        Long id,
        String constraintName,
        String constraintType,
        String columnsJson
) {
}
