package com.nl2sql.metadata.catalog.model;

import java.time.Instant;

public record CatalogIngestionResult(
        Long ingestionId,
        Long snapshotId,
        String databaseType,
        String catalogName,
        String status,
        Instant ingestedAt,
        SchemaDriftReport driftReport
) {
}
