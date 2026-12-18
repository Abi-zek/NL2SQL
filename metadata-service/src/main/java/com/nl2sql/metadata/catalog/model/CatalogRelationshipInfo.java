package com.nl2sql.metadata.catalog.model;

public record CatalogRelationshipInfo(
        Long id,
        String constraintName,
        String sourceSchema,
        String sourceTable,
        String sourceColumn,
        String targetSchema,
        String targetTable,
        String targetColumn,
        short keySeq
) {
}
