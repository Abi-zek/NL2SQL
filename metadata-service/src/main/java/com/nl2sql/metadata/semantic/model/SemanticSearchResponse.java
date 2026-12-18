package com.nl2sql.metadata.semantic.model;

import java.util.List;

public record SemanticSearchResponse(
        String query,
        String modelName,
        int totalCandidates,
        List<SemanticSearchCandidate> candidates
) {
}
