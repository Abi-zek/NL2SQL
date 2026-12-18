package com.nl2sql.metadata.graph.model;

import java.util.List;

public record GraphMetricDetail(
        Long semanticMetricId,
        String metricName,
        String description,
        String calculationFormula,
        String unit,
        Long baseTableId,
        String baseTableName,
        List<String> referencedColumns
) {
}
