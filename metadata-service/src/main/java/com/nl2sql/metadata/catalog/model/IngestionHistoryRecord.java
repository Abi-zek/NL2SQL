package com.nl2sql.metadata.catalog.model;

import java.time.Instant;

public record IngestionHistoryRecord(
        Long id,
        Long snapshotId,
        String databaseType,
        String catalogName,
        String status,
        String driftSummaryJson,
        String errorMessage,
        Instant ingestedAt
) {
}
