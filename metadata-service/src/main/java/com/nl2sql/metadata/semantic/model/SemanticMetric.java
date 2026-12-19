package com.nl2sql.metadata.semantic.model;

import java.time.Instant;
import java.util.List;

public record SemanticMetric(
        Long id,
        String metricName,
        String description,
        String calculationFormula,
        String unit,
        List<String> synonyms,
        Long baseTableId,
        ApprovalStatus approvalStatus,
        String owner,
        int version,
        Instant createdAt,
        Instant updatedAt
) {
}
