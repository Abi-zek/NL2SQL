package com.nl2sql.metadata.model;

import java.util.List;

public record TableMetadata(
        String catalog,
        String schema,
        String name,
        String type,
        String remarks,
        List<ColumnMetadata> columns,
        PrimaryKeyMetadata primaryKey,
        List<ForeignKeyMetadata> importedKeys,
        List<ForeignKeyMetadata> exportedKeys,
        List<IndexMetadata> indexes
) {
}
