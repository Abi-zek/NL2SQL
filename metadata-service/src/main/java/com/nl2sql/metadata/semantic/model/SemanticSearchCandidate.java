package com.nl2sql.metadata.semantic.model;

public record SemanticSearchCandidate(
        SemanticEntityType entityType,
        Long entityId,
        int entityVersion,
        Long catalogTableId,
        String schemaName,
        String tableName,
        Long catalogColumnId,
        String columnName,
        String title,
        String description,
        double rrfScore,
        Double vectorSimilarity,
        Integer vectorRank,
        Integer lexicalRank
) {
}
