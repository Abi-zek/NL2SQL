package com.nl2sql.metadata.semantic.model;

import java.time.Instant;

public record SemanticVersionRecord(
        Long id,
        SemanticEntityType entityType,
        Long entityId,
        int version,
        String action,
        String previousStatus,
        String newStatus,
        String snapshotJson,
        String changedBy,
        String changeNotes,
        Instant changedAt
) {
}
