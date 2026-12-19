package com.nl2sql.metadata.model;

import java.util.List;

public record TableRelationship(
        String tableName,
        List<ForeignKeyMetadata> importedKeys,
        List<ForeignKeyMetadata> exportedKeys
) {
}
