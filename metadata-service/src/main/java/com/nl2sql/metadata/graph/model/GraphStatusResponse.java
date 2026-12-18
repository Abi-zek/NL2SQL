package com.nl2sql.metadata.graph.model;

import java.util.Map;

public record GraphStatusResponse(
        String status,
        String lastSynchronizedAt,
        Map<String, Long> nodeCounts,
        Map<String, Long> relationshipCounts
) {
}
