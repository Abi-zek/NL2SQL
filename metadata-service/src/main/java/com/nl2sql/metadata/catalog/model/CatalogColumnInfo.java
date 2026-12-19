package com.nl2sql.metadata.catalog.model;

public record CatalogColumnInfo(
        Long id,
        String columnName,
        int dataType,
        String typeName,
        Integer columnSize,
        Integer decimalDigits,
        boolean nullable,
        String defaultValue,
        int ordinalPosition
) {
}
