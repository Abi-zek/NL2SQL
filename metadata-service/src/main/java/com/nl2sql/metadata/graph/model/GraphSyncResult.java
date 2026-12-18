package com.nl2sql.metadata.graph.model;

import java.time.Instant;
import java.util.Map;

public record GraphSyncResult(
        String status,
        Instant synchronizedAt,
        Map<String, Integer> nodesSynced,
        Map<String, Integer> relationshipsSynced
) {
}
