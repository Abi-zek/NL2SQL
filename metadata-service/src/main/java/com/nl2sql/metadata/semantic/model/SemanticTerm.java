package com.nl2sql.metadata.semantic.model;

import java.time.Instant;
import java.util.List;

public record SemanticTerm(
        Long id,
        String termName,
        String definition,
        List<String> synonyms,
        Long catalogTableId,
        Long catalogColumnId,
        ApprovalStatus approvalStatus,
        String owner,
        int version,
        Instant createdAt,
        Instant updatedAt
) {
}
