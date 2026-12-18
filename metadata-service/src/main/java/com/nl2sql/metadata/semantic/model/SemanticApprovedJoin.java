package com.nl2sql.metadata.semantic.model;

import java.time.Instant;
import java.util.List;

public record SemanticApprovedJoin(
        Long id,
        String joinName,
        Long sourceTableId,
        Long targetTableId,
        List<Long> sourceColumnIds,
        List<Long> targetColumnIds,
        String joinType,
        String businessPurpose,
        ApprovalStatus approvalStatus,
        String owner,
        int version,
        Instant createdAt,
        Instant updatedAt
) {
}
