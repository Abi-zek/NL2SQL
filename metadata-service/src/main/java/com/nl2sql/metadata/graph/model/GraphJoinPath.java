package com.nl2sql.metadata.graph.model;

import java.util.List;

public record GraphJoinPath(
        int hopCount,
        List<Long> tableIds,
        List<String> tableNames,
        List<GraphRelationshipEdge> edges
) {
}
