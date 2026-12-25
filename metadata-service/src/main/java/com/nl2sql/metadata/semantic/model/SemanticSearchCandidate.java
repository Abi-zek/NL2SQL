package com.nl2sql.metadata.semantic.model;

import java.util.List;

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
        String calculationFormula,
        List<String> synonyms,
        double rrfScore,
        Double vectorSimilarity,
        Integer vectorRank,
        Integer lexicalRank
) {
}
