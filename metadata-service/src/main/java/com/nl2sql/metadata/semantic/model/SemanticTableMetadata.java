package com.nl2sql.metadata.semantic.model;

import java.time.Instant;
import java.util.List;

public record SemanticTableMetadata(
        Long id,
        Long catalogTableId,
        String businessName,
        String businessDescription,
        String domain,
        List<String> synonyms,
        ApprovalStatus approvalStatus,
        String owner,
        int version,
        Instant createdAt,
        Instant updatedAt
) {
}
