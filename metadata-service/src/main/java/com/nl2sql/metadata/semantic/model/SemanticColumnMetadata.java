package com.nl2sql.metadata.semantic.model;

import java.time.Instant;
import java.util.List;

public record SemanticColumnMetadata(
        Long id,
        Long catalogColumnId,
        String businessName,
        String businessDescription,
        String semanticRole,
        List<String> synonyms,
        ApprovalStatus approvalStatus,
        String owner,
        int version,
        Instant createdAt,
        Instant updatedAt
) {
}
