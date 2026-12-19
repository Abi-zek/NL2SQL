package com.nl2sql.metadata.config;

import java.util.Locale;
import java.util.Set;

/**
 * Identifies internal NL2SQL metadata, catalog, semantic, and security tables
 * so they are excluded from business-facing catalogs and Neo4j graph sync.
 */
public final class InternalTableFilter {

    private static final Set<String> EXACT_NAMES = Set.of(
            "metadata_snapshots",
            "query_versions",
            "approvals",
            "audit_events",
            "few_shot_examples"
    );

    private InternalTableFilter() {
    }

    public static boolean isInternalAppTable(String tableName) {
        if (tableName == null || tableName.isBlank()) {
            return false;
        }
        String lower = tableName.strip().toLowerCase(Locale.ROOT);
        return EXACT_NAMES.contains(lower)
                || lower.startsWith("catalog_")
                || lower.startsWith("semantic_")
                || lower.startsWith("nl2sql_")
                || lower.startsWith("app_");
    }
}
