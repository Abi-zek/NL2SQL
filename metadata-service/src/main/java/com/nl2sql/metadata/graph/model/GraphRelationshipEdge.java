package com.nl2sql.metadata.graph.model;

import java.util.List;

public record GraphRelationshipEdge(
        String relationshipType,
        Long sourceTableId,
        String sourceTableName,
        Long targetTableId,
        String targetTableName,
        String constraintOrJoinName,
        String joinType,
        String origin,
        String approvalStatus,
        List<Long> sourceColumnIds,
        List<String> sourceColumnNames,
        List<Long> targetColumnIds,
        List<String> targetColumnNames
) {
}
