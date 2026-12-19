package com.nl2sql.metadata.graph.service;

import com.nl2sql.metadata.config.InternalTableFilter;
import com.nl2sql.metadata.graph.model.GraphJoinPath;
import com.nl2sql.metadata.graph.model.GraphRelationshipEdge;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class GraphDeduplicationAndFilterTest {

    @Test
    void filtersInternalApplicationTablesFromBusinessCatalogAndGraph() {
        assertTrue(InternalTableFilter.isInternalAppTable("metadata_snapshots"));
        assertTrue(InternalTableFilter.isInternalAppTable("catalog_tables"));
        assertTrue(InternalTableFilter.isInternalAppTable("semantic_metrics"));
        assertTrue(InternalTableFilter.isInternalAppTable("app_users"));
        assertTrue(InternalTableFilter.isInternalAppTable("nl2sql_semantic_chunks"));
        assertFalse(InternalTableFilter.isInternalAppTable("accounts"));
        assertFalse(InternalTableFilter.isInternalAppTable("customers"));
    }

    @Test
    void deduplicatesEquivalentJoinPathsPreferringApprovedJoinOverPhysicalFk() {
        GraphJoinPath fkPath = new GraphJoinPath(
                1,
                List.of(1L, 2L),
                List.of("accounts", "customers"),
                List.of(new GraphRelationshipEdge(
                        "REFERENCES", 1L, "accounts", 2L, "customers",
                        "accounts_customer_id_fkey", "INNER", "PHYSICAL_FK", "SYSTEM",
                        List.of(2L), List.of("customer_id"), List.of(28L), List.of("customer_id")
                ))
        );
        GraphJoinPath approvedPathReversed = new GraphJoinPath(
                1,
                List.of(2L, 1L),
                List.of("customers", "accounts"),
                List.of(new GraphRelationshipEdge(
                        "APPROVED_JOIN", 1L, "accounts", 2L, "customers",
                        "accounts_to_customers", "INNER", "APPROVED_JOIN", "APPROVED",
                        List.of(2L), List.of("customer_id"), List.of(28L), List.of("customer_id")
                ))
        );
        GraphJoinPath loansFkPath = new GraphJoinPath(
                1,
                List.of(3L, 2L),
                List.of("loans", "customers"),
                List.of(new GraphRelationshipEdge(
                        "REFERENCES", 3L, "loans", 2L, "customers",
                        "loans_customer_id_fkey", "INNER", "PHYSICAL_FK", "SYSTEM",
                        List.of(54L), List.of("customer_id"), List.of(28L), List.of("customer_id")
                ))
        );

        List<GraphJoinPath> deduped = GraphQueryService.deduplicateJoinPaths(
                List.of(fkPath, approvedPathReversed, loansFkPath)
        );
        assertEquals(2, deduped.size());
        assertEquals("APPROVED_JOIN", deduped.get(0).edges().get(0).relationshipType());
        assertEquals("accounts_to_customers", deduped.get(0).edges().get(0).constraintOrJoinName());
        assertEquals("REFERENCES", deduped.get(1).edges().get(0).relationshipType());
    }
}
