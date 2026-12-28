package com.nl2sql.metadata.semantic.persistence;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.nl2sql.metadata.semantic.model.ApprovalStatus;
import com.nl2sql.metadata.semantic.model.SemanticApprovedJoin;
import com.nl2sql.metadata.semantic.model.SemanticColumnMetadata;
import com.nl2sql.metadata.semantic.model.SemanticEntityType;
import com.nl2sql.metadata.semantic.model.SemanticMetric;
import com.nl2sql.metadata.semantic.model.SemanticTableMetadata;
import com.nl2sql.metadata.semantic.model.SemanticTerm;
import com.nl2sql.metadata.semantic.model.SemanticVersionRecord;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.sql.Array;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import java.util.NoSuchElementException;

@Repository
public class SemanticRepository {

    private final JdbcTemplate jdbcTemplate;
    private final JdbcTemplate catalogJdbcTemplate;
    private final ObjectMapper objectMapper;

    public SemanticRepository(
            @Qualifier("semanticJdbcTemplate") JdbcTemplate jdbcTemplate,
            JdbcTemplate catalogJdbcTemplate,
            ObjectMapper objectMapper
    ) {
        this.jdbcTemplate = jdbcTemplate;
        this.catalogJdbcTemplate = catalogJdbcTemplate;
        this.objectMapper = objectMapper;
    }

    // --- Referential integrity helpers ---
    public void assertCatalogTableExists(Long catalogTableId) {
        Integer count = catalogJdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM catalog_tables WHERE id = ? AND is_active = TRUE",
                Integer.class, catalogTableId
        );
        if (count == null || count == 0) {
            throw new NoSuchElementException("Active catalog_table not found with id: " + catalogTableId);
        }
    }

    public void assertCatalogColumnExists(Long catalogColumnId) {
        Integer count = catalogJdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM catalog_columns WHERE id = ? AND is_active = TRUE",
                Integer.class, catalogColumnId
        );
        if (count == null || count == 0) {
            throw new NoSuchElementException("Active catalog_column not found with id: " + catalogColumnId);
        }
    }

    public Long findTableIdForColumn(Long catalogColumnId) {
        return catalogJdbcTemplate.queryForObject(
                "SELECT table_id FROM catalog_columns WHERE id = ?",
                Long.class, catalogColumnId
        );
    }

    // --- Upserts ---
    public SemanticTableMetadata upsertTableMetadata(
            Long catalogTableId, String businessName, String businessDescription,
            String domain, List<String> synonyms, String owner, Instant now
    ) {
        assertCatalogTableExists(catalogTableId);
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO semantic_table_metadata
                    (catalog_table_id, business_name, business_description, domain, synonyms, approval_status, owner, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'DRAFT', ?, 1, ?, ?)
                ON CONFLICT (catalog_table_id)
                DO UPDATE SET business_name = EXCLUDED.business_name,
                              business_description = EXCLUDED.business_description,
                              domain = EXCLUDED.domain,
                              synonyms = EXCLUDED.synonyms,
                              approval_status = 'DRAFT',
                              owner = EXCLUDED.owner,
                              version = semantic_table_metadata.version + 1,
                              updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                (rs, rowNum) -> new SemanticTableMetadata(
                        rs.getLong("id"),
                        rs.getLong("catalog_table_id"),
                        rs.getString("business_name"),
                        rs.getString("business_description"),
                        rs.getString("domain"),
                        toStringList(rs.getArray("synonyms")),
                        ApprovalStatus.valueOf(rs.getString("approval_status")),
                        rs.getString("owner"),
                        rs.getInt("version"),
                        rs.getTimestamp("created_at").toInstant(),
                        rs.getTimestamp("updated_at").toInstant()
                ),
                catalogTableId, businessName, businessDescription, domain,
                toSqlTextArray(synonyms), owner, Timestamp.from(now), Timestamp.from(now)
        );
    }

    public SemanticColumnMetadata upsertColumnMetadata(
            Long catalogColumnId, String businessName, String businessDescription,
            String semanticRole, List<String> synonyms, String owner, Instant now
    ) {
        assertCatalogColumnExists(catalogColumnId);
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO semantic_column_metadata
                    (catalog_column_id, business_name, business_description, semantic_role, synonyms, approval_status, owner, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'DRAFT', ?, 1, ?, ?)
                ON CONFLICT (catalog_column_id)
                DO UPDATE SET business_name = EXCLUDED.business_name,
                              business_description = EXCLUDED.business_description,
                              semantic_role = EXCLUDED.semantic_role,
                              synonyms = EXCLUDED.synonyms,
                              approval_status = 'DRAFT',
                              owner = EXCLUDED.owner,
                              version = semantic_column_metadata.version + 1,
                              updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                (rs, rowNum) -> new SemanticColumnMetadata(
                        rs.getLong("id"),
                        rs.getLong("catalog_column_id"),
                        rs.getString("business_name"),
                        rs.getString("business_description"),
                        rs.getString("semantic_role"),
                        toStringList(rs.getArray("synonyms")),
                        ApprovalStatus.valueOf(rs.getString("approval_status")),
                        rs.getString("owner"),
                        rs.getInt("version"),
                        rs.getTimestamp("created_at").toInstant(),
                        rs.getTimestamp("updated_at").toInstant()
                ),
                catalogColumnId, businessName, businessDescription, semanticRole,
                toSqlTextArray(synonyms), owner, Timestamp.from(now), Timestamp.from(now)
        );
    }

    public SemanticTerm upsertTerm(
            String termName, String definition, List<String> synonyms,
            Long catalogTableId, Long catalogColumnId, String owner, Instant now
    ) {
        if (catalogTableId != null) assertCatalogTableExists(catalogTableId);
        if (catalogColumnId != null) assertCatalogColumnExists(catalogColumnId);

        return jdbcTemplate.queryForObject(
                """
                INSERT INTO semantic_terms
                    (term_name, definition, synonyms, catalog_table_id, catalog_column_id, approval_status, owner, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'DRAFT', ?, 1, ?, ?)
                ON CONFLICT (term_name)
                DO UPDATE SET definition = EXCLUDED.definition,
                              synonyms = EXCLUDED.synonyms,
                              catalog_table_id = EXCLUDED.catalog_table_id,
                              catalog_column_id = EXCLUDED.catalog_column_id,
                              approval_status = 'DRAFT',
                              owner = EXCLUDED.owner,
                              version = semantic_terms.version + 1,
                              updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                (rs, rowNum) -> new SemanticTerm(
                        rs.getLong("id"),
                        rs.getString("term_name"),
                        rs.getString("definition"),
                        toStringList(rs.getArray("synonyms")),
                        (Long) rs.getObject("catalog_table_id"),
                        (Long) rs.getObject("catalog_column_id"),
                        ApprovalStatus.valueOf(rs.getString("approval_status")),
                        rs.getString("owner"),
                        rs.getInt("version"),
                        rs.getTimestamp("created_at").toInstant(),
                        rs.getTimestamp("updated_at").toInstant()
                ),
                termName, definition, toSqlTextArray(synonyms), catalogTableId, catalogColumnId,
                owner, Timestamp.from(now), Timestamp.from(now)
        );
    }

    public SemanticMetric upsertMetric(
            String metricName, String description, String calculationFormula, String unit,
            List<String> synonyms, Long baseTableId, String owner, Instant now
    ) {
        assertCatalogTableExists(baseTableId);
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO semantic_metrics
                    (metric_name, description, calculation_formula, unit, synonyms, base_table_id, approval_status, owner, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'DRAFT', ?, 1, ?, ?)
                ON CONFLICT (metric_name)
                DO UPDATE SET description = EXCLUDED.description,
                              calculation_formula = EXCLUDED.calculation_formula,
                              unit = EXCLUDED.unit,
                              synonyms = EXCLUDED.synonyms,
                              base_table_id = EXCLUDED.base_table_id,
                              approval_status = 'DRAFT',
                              owner = EXCLUDED.owner,
                              version = semantic_metrics.version + 1,
                              updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                (rs, rowNum) -> new SemanticMetric(
                        rs.getLong("id"),
                        rs.getString("metric_name"),
                        rs.getString("description"),
                        rs.getString("calculation_formula"),
                        rs.getString("unit"),
                        toStringList(rs.getArray("synonyms")),
                        rs.getLong("base_table_id"),
                        ApprovalStatus.valueOf(rs.getString("approval_status")),
                        rs.getString("owner"),
                        rs.getInt("version"),
                        rs.getTimestamp("created_at").toInstant(),
                        rs.getTimestamp("updated_at").toInstant()
                ),
                metricName, description, calculationFormula, unit, toSqlTextArray(synonyms),
                baseTableId, owner, Timestamp.from(now), Timestamp.from(now)
        );
    }

    public SemanticApprovedJoin upsertApprovedJoin(
            String joinName, Long sourceTableId, Long targetTableId,
            List<Long> sourceColumnIds, List<Long> targetColumnIds,
            String joinType, String businessPurpose, String owner, Instant now
    ) {
        assertCatalogTableExists(sourceTableId);
        assertCatalogTableExists(targetTableId);
        if (sourceColumnIds.size() != targetColumnIds.size() || sourceColumnIds.isEmpty()) {
            throw new IllegalArgumentException("sourceColumnIds and targetColumnIds must be non-empty and of equal length");
        }
        sourceColumnIds.forEach(this::assertCatalogColumnExists);
        targetColumnIds.forEach(this::assertCatalogColumnExists);

        return jdbcTemplate.queryForObject(
                """
                INSERT INTO semantic_approved_joins
                    (join_name, source_table_id, target_table_id, source_column_ids, target_column_ids, join_type, business_purpose, approval_status, owner, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'DRAFT', ?, 1, ?, ?)
                ON CONFLICT (join_name)
                DO UPDATE SET source_table_id = EXCLUDED.source_table_id,
                              target_table_id = EXCLUDED.target_table_id,
                              source_column_ids = EXCLUDED.source_column_ids,
                              target_column_ids = EXCLUDED.target_column_ids,
                              join_type = EXCLUDED.join_type,
                              business_purpose = EXCLUDED.business_purpose,
                              approval_status = 'DRAFT',
                              owner = EXCLUDED.owner,
                              version = semantic_approved_joins.version + 1,
                              updated_at = EXCLUDED.updated_at
                RETURNING *
                """,
                (rs, rowNum) -> new SemanticApprovedJoin(
                        rs.getLong("id"),
                        rs.getString("join_name"),
                        rs.getLong("source_table_id"),
                        rs.getLong("target_table_id"),
                        toLongList(rs.getArray("source_column_ids")),
                        toLongList(rs.getArray("target_column_ids")),
                        rs.getString("join_type"),
                        rs.getString("business_purpose"),
                        ApprovalStatus.valueOf(rs.getString("approval_status")),
                        rs.getString("owner"),
                        rs.getInt("version"),
                        rs.getTimestamp("created_at").toInstant(),
                        rs.getTimestamp("updated_at").toInstant()
                ),
                joinName, sourceTableId, targetTableId,
                toSqlBigIntArray(sourceColumnIds), toSqlBigIntArray(targetColumnIds),
                joinType, businessPurpose, owner, Timestamp.from(now), Timestamp.from(now)
        );
    }

    // --- Approval & Version History ---
    public void updateApprovalStatus(
            SemanticEntityType entityType, Long entityId, ApprovalStatus newStatus,
            String changedBy, String changeNotes, Instant now
    ) {
        String table = tableFor(entityType);
        String prevStatus = jdbcTemplate.queryForObject(
                "SELECT approval_status FROM " + table + " WHERE id = ?",
                String.class, entityId
        );
        if (prevStatus == null) {
            throw new NoSuchElementException(entityType + " not found with id: " + entityId);
        }

        jdbcTemplate.update(
                "UPDATE " + table + " SET approval_status = ?, version = version + 1, updated_at = ? WHERE id = ?",
                newStatus.name(), Timestamp.from(now), entityId
        );

        Integer newVersion = jdbcTemplate.queryForObject(
                "SELECT version FROM " + table + " WHERE id = ?", Integer.class, entityId
        );
        String snapshotJson = jdbcTemplate.queryForObject(
                "SELECT row_to_json(t)::text FROM (SELECT * FROM " + table + " WHERE id = ?) t",
                String.class, entityId
        );

        recordVersionHistory(entityType, entityId, newVersion != null ? newVersion : 1,
                "STATUS_CHANGE", prevStatus, newStatus.name(), snapshotJson, changedBy, changeNotes, now);
    }

    public void recordVersionHistory(
            SemanticEntityType entityType, Long entityId, int version, String action,
            String previousStatus, String newStatus, Object entitySnapshot,
            String changedBy, String changeNotes, Instant now
    ) {
        String json;
        if (entitySnapshot instanceof String s) {
            json = s;
        } else {
            try {
                json = objectMapper.writeValueAsString(entitySnapshot);
            } catch (JsonProcessingException e) {
                throw new IllegalStateException("Failed to serialize semantic snapshot", e);
            }
        }
        jdbcTemplate.update(
                """
                INSERT INTO semantic_version_history
                    (entity_type, entity_id, version, action, previous_status, new_status, snapshot_json, changed_by, change_notes, changed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?)
                """,
                entityType.name(), entityId, version, action, previousStatus, newStatus, json,
                changedBy, changeNotes, Timestamp.from(now)
        );
    }

    public List<SemanticVersionRecord> findVersionHistory(SemanticEntityType entityType, Long entityId) {
        return jdbcTemplate.query(
                """
                SELECT id, entity_type, entity_id, version, action, previous_status, new_status, snapshot_json::text, changed_by, change_notes, changed_at
                FROM semantic_version_history
                WHERE entity_type = ? AND entity_id = ?
                ORDER BY version DESC, id DESC
                """,
                (rs, rowNum) -> new SemanticVersionRecord(
                        rs.getLong("id"),
                        SemanticEntityType.valueOf(rs.getString("entity_type")),
                        rs.getLong("entity_id"),
                        rs.getInt("version"),
                        rs.getString("action"),
                        rs.getString("previous_status"),
                        rs.getString("new_status"),
                        rs.getString(8),
                        rs.getString("changed_by"),
                        rs.getString("change_notes"),
                        rs.getTimestamp("changed_at").toInstant()
                ),
                entityType.name(), entityId
        );
    }

    public void upsertEmbedding(
            SemanticEntityType entityType, Long entityId, int entityVersion,
            Long catalogTableId, Long catalogColumnId,
            String contentText, float[] embedding, String modelName, Instant now
    ) {
        String vectorLiteral = toVectorLiteral(embedding);
        jdbcTemplate.update(
                """
                INSERT INTO semantic_embeddings
                    (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id, content_text, embedding, model_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?::vector, ?, ?)
                ON CONFLICT (entity_type, entity_id)
                DO UPDATE SET entity_version = EXCLUDED.entity_version,
                              catalog_table_id = EXCLUDED.catalog_table_id,
                              catalog_column_id = EXCLUDED.catalog_column_id,
                              content_text = EXCLUDED.content_text,
                              embedding = EXCLUDED.embedding,
                              model_name = EXCLUDED.model_name,
                              updated_at = EXCLUDED.updated_at
                """,
                entityType.name(), entityId, entityVersion, catalogTableId, catalogColumnId,
                contentText, vectorLiteral, modelName, Timestamp.from(now)
        );
    }

    public String toVectorLiteral(float[] embedding) {
        StringBuilder sb = new StringBuilder("[");
        for (int i = 0; i < embedding.length; i++) {
            if (i > 0) sb.append(",");
            sb.append(embedding[i]);
        }
        sb.append("]");
        return sb.toString();
    }

    private String tableFor(SemanticEntityType type) {
        return switch (type) {
            case TABLE -> "semantic_table_metadata";
            case COLUMN -> "semantic_column_metadata";
            case TERM -> "semantic_terms";
            case METRIC -> "semantic_metrics";
            case JOIN -> "semantic_approved_joins";
        };
    }

    private Array toSqlTextArray(List<String> list) {
        String[] arr = list == null ? new String[0] : list.toArray(String[]::new);
        return jdbcTemplate.execute((Connection con) -> con.createArrayOf("text", arr));
    }

    private Array toSqlBigIntArray(List<Long> list) {
        Long[] arr = list == null ? new Long[0] : list.toArray(Long[]::new);
        return jdbcTemplate.execute((Connection con) -> con.createArrayOf("bigint", arr));
    }

    private List<String> toStringList(Array sqlArray) throws SQLException {
        if (sqlArray == null) return List.of();
        return Arrays.asList((String[]) sqlArray.getArray());
    }

    private List<Long> toLongList(Array sqlArray) throws SQLException {
        if (sqlArray == null) return List.of();
        return Arrays.asList((Long[]) sqlArray.getArray());
    }
}
