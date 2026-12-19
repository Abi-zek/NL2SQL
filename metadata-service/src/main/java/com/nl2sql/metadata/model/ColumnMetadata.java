package com.nl2sql.metadata.model;

public record ColumnMetadata(
        String name,
        int dataType,
        String typeName,
        Integer columnSize,
        Integer decimalDigits,
        boolean nullable,
        String defaultValue,
        int ordinalPosition
) {
}
