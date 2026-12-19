package com.nl2sql.metadata.catalog.model;

import java.util.List;

public record SchemaDriftReport(
        List<String> addedSchemas,
        List<String> removedSchemas,
        List<String> addedTables,
        List<String> removedTables,
        List<String> modifiedTables,
        List<String> addedColumns,
        List<String> removedColumns,
        List<String> modifiedColumns,
        List<String> addedForeignKeys,
        List<String> removedForeignKeys
) {
    public boolean hasChanges() {
        return !addedSchemas.isEmpty() || !removedSchemas.isEmpty()
                || !addedTables.isEmpty() || !removedTables.isEmpty() || !modifiedTables.isEmpty()
                || !addedColumns.isEmpty() || !removedColumns.isEmpty() || !modifiedColumns.isEmpty()
                || !addedForeignKeys.isEmpty() || !removedForeignKeys.isEmpty();
    }
}
