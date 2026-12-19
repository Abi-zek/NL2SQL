package com.nl2sql.metadata.model;

import java.time.Instant;
import java.util.List;

public record DatabaseMetadata(
        String databaseProductName,
        String databaseProductVersion,
        String databaseType,
        String catalog,
        List<String> availableCatalogs,
        List<String> availableSchemas,
        Instant extractedAt,
        List<TableMetadata> tables
) {
}
