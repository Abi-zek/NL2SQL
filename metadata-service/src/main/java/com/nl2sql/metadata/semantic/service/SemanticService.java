package com.nl2sql.metadata.semantic.service;

import com.nl2sql.metadata.semantic.model.ApprovalStatus;
import com.nl2sql.metadata.semantic.model.SemanticApprovedJoin;
import com.nl2sql.metadata.semantic.model.SemanticColumnMetadata;
import com.nl2sql.metadata.semantic.model.SemanticEntityType;
import com.nl2sql.metadata.semantic.model.SemanticMetric;
import com.nl2sql.metadata.semantic.model.SemanticSearchCandidate;
import com.nl2sql.metadata.semantic.model.SemanticSearchResponse;
import com.nl2sql.metadata.semantic.model.SemanticTableMetadata;
import com.nl2sql.metadata.semantic.model.SemanticTerm;
import com.nl2sql.metadata.semantic.model.SemanticVersionRecord;
import com.nl2sql.metadata.semantic.persistence.SemanticRepository;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@Service
public class SemanticService {

    private static final int RRF_K = 60;

    private final SemanticRepository repository;
    private final EmbeddingClient embeddingClient;
    private final JdbcTemplate jdbcTemplate;
    private final JdbcTemplate catalogJdbcTemplate;

    public SemanticService(
            SemanticRepository repository,
            EmbeddingClient embeddingClient,
            @Qualifier("semanticJdbcTemplate") JdbcTemplate jdbcTemplate,
            JdbcTemplate catalogJdbcTemplate
    ) {
        this.repository = repository;
        this.embeddingClient = embeddingClient;
        this.jdbcTemplate = jdbcTemplate;
        this.catalogJdbcTemplate = catalogJdbcTemplate;
    }

    @Transactional("semanticTransactionManager")
    public SemanticTableMetadata saveTableMetadata(
            Long catalogTableId, String businessName, String businessDescription,
            String domain, List<String> synonyms, String owner, String changeNotes
    ) {
        Instant now = Instant.now();
        SemanticTableMetadata saved = repository.upsertTableMetadata(
                catalogTableId, businessName, businessDescription, domain, synonyms, owner, now
        );
        repository.recordVersionHistory(
                SemanticEntityType.TABLE, saved.id(), saved.version(),
                saved.version() == 1 ? "CREATE" : "UPDATE",
                null, saved.approvalStatus().name(), saved, owner, changeNotes, now
        );
        String text = businessName + ". " + businessDescription + " Synonyms: " + String.join(", ", saved.synonyms());
        var emb = embeddingClient.embedPassage(text);
        repository.upsertEmbedding(
                SemanticEntityType.TABLE, saved.id(), saved.version(),
                saved.catalogTableId(), null, text, emb.embedding(), emb.modelName(), now
        );
        return saved;
    }

    @Transactional("semanticTransactionManager")
    public SemanticColumnMetadata saveColumnMetadata(
            Long catalogColumnId, String businessName, String businessDescription,
            String semanticRole, List<String> synonyms, String owner, String changeNotes
    ) {
        Instant now = Instant.now();
        SemanticColumnMetadata saved = repository.upsertColumnMetadata(
                catalogColumnId, businessName, businessDescription, semanticRole, synonyms, owner, now
        );
        Long tableId = repository.findTableIdForColumn(catalogColumnId);
        repository.recordVersionHistory(
                SemanticEntityType.COLUMN, saved.id(), saved.version(),
                saved.version() == 1 ? "CREATE" : "UPDATE",
                null, saved.approvalStatus().name(), saved, owner, changeNotes, now
        );
        String text = businessName + " (" + semanticRole + "). " + businessDescription + " Synonyms: " + String.join(", ", saved.synonyms());
        var emb = embeddingClient.embedPassage(text);
        repository.upsertEmbedding(
                SemanticEntityType.COLUMN, saved.id(), saved.version(),
                tableId, saved.catalogColumnId(), text, emb.embedding(), emb.modelName(), now
        );
        return saved;
    }

    @Transactional("semanticTransactionManager")
    public SemanticTerm saveTerm(
            String termName, String definition, List<String> synonyms,
            Long catalogTableId, Long catalogColumnId, String owner, String changeNotes
    ) {
        Instant now = Instant.now();
        SemanticTerm saved = repository.upsertTerm(
                termName, definition, synonyms, catalogTableId, catalogColumnId, owner, now
        );
        repository.recordVersionHistory(
                SemanticEntityType.TERM, saved.id(), saved.version(),
                saved.version() == 1 ? "CREATE" : "UPDATE",
                null, saved.approvalStatus().name(), saved, owner, changeNotes, now
        );
        String text = termName + ": " + definition + " Synonyms: " + String.join(", ", saved.synonyms());
        var emb = embeddingClient.embedPassage(text);
        repository.upsertEmbedding(
                SemanticEntityType.TERM, saved.id(), saved.version(),
                saved.catalogTableId(), saved.catalogColumnId(), text, emb.embedding(), emb.modelName(), now
        );
        return saved;
    }

    @Transactional("semanticTransactionManager")
    public SemanticMetric saveMetric(
            String metricName, String description, String calculationFormula, String unit,
            List<String> synonyms, Long baseTableId, String owner, String changeNotes
    ) {
        Instant now = Instant.now();
        SemanticMetric saved = repository.upsertMetric(
                metricName, description, calculationFormula, unit, synonyms, baseTableId, owner, now
        );
        repository.recordVersionHistory(
                SemanticEntityType.METRIC, saved.id(), saved.version(),
                saved.version() == 1 ? "CREATE" : "UPDATE",
                null, saved.approvalStatus().name(), saved, owner, changeNotes, now
        );
        String text = metricName + ": " + description + " Formula: " + calculationFormula + " Synonyms: " + String.join(", ", saved.synonyms());
        var emb = embeddingClient.embedPassage(text);
        repository.upsertEmbedding(
                SemanticEntityType.METRIC, saved.id(), saved.version(),
                saved.baseTableId(), null, text, emb.embedding(), emb.modelName(), now
        );
        return saved;
    }

    @Transactional("semanticTransactionManager")
    public SemanticApprovedJoin saveApprovedJoin(
            String joinName, Long sourceTableId, Long targetTableId,
            List<Long> sourceColumnIds, List<Long> targetColumnIds,
            String joinType, String businessPurpose, String owner, String changeNotes
    ) {
        Instant now = Instant.now();
        SemanticApprovedJoin saved = repository.upsertApprovedJoin(
                joinName, sourceTableId, targetTableId, sourceColumnIds, targetColumnIds,
                joinType, businessPurpose, owner, now
        );
        repository.recordVersionHistory(
                SemanticEntityType.JOIN, saved.id(), saved.version(),
                saved.version() == 1 ? "CREATE" : "UPDATE",
                null, saved.approvalStatus().name(), saved, owner, changeNotes, now
        );
        String text = joinName + " (" + joinType + "): " + businessPurpose;
        var emb = embeddingClient.embedPassage(text);
        repository.upsertEmbedding(
                SemanticEntityType.JOIN, saved.id(), saved.version(),
                saved.sourceTableId(), null, text, emb.embedding(), emb.modelName(), now
        );
        return saved;
    }

    @Transactional("semanticTransactionManager")
    public void updateApprovalStatus(
            SemanticEntityType entityType, Long entityId, ApprovalStatus newStatus,
            String changedBy, String changeNotes
    ) {
        repository.updateApprovalStatus(entityType, entityId, newStatus, changedBy, changeNotes, Instant.now());
    }

    public List<SemanticVersionRecord> getVersionHistory(SemanticEntityType entityType, Long entityId) {
        return repository.findVersionHistory(entityType, entityId);
    }

    public SemanticSearchResponse hybridSearch(String query, int limit) {
        Map<Long, CatalogTableMeta> tableMetaById = new HashMap<>();
        catalogJdbcTemplate.query(
                """
                SELECT ct.id, cs.schema_name, ct.table_name
                FROM catalog_tables ct
                LEFT JOIN catalog_schemas cs ON cs.id = ct.schema_id
                """,
                rs -> {
                    tableMetaById.put(
                            rs.getLong("id"),
                            new CatalogTableMeta(rs.getString("schema_name"), rs.getString("table_name"))
                    );
                }
        );

        Map<Long, CatalogColumnMeta> columnMetaById = new HashMap<>();
        catalogJdbcTemplate.query(
                "SELECT id, table_id, column_name FROM catalog_columns",
                rs -> {
                    columnMetaById.put(
                            rs.getLong("id"),
                            new CatalogColumnMeta((Long) rs.getObject("table_id"), rs.getString("column_name"))
                    );
                }
        );

        var queryEmbed = embeddingClient.embedQuery(query);
        String vecLiteral = repository.toVectorLiteral(queryEmbed.embedding());

        List<RankedHit> vectorHits = jdbcTemplate.query(
                """
                WITH approved_entities AS (
                    SELECT 'TABLE' AS entity_type, id AS entity_id, business_name AS title, business_description AS description
                    FROM semantic_table_metadata WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'COLUMN', id, business_name, business_description
                    FROM semantic_column_metadata WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'TERM', id, term_name, definition
                    FROM semantic_terms WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'METRIC', id, metric_name, description
                    FROM semantic_metrics WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'JOIN', id, join_name, business_purpose
                    FROM semantic_approved_joins WHERE approval_status = 'APPROVED'
                )
                SELECT se.entity_type, se.entity_id, se.entity_version,
                       se.catalog_table_id, se.catalog_column_id,
                       ae.title, ae.description,
                       (1 - (se.embedding <=> ?::vector)) AS similarity
                FROM semantic_embeddings se
                JOIN approved_entities ae ON ae.entity_type = se.entity_type AND ae.entity_id = se.entity_id
                ORDER BY se.embedding <=> ?::vector
                LIMIT ?
                """,
                (rs, rowNum) -> enrichHit(
                        SemanticEntityType.valueOf(rs.getString("entity_type")),
                        rs.getLong("entity_id"),
                        rs.getInt("entity_version"),
                        (Long) rs.getObject("catalog_table_id"),
                        (Long) rs.getObject("catalog_column_id"),
                        rs.getString("title"),
                        rs.getString("description"),
                        rs.getDouble("similarity"),
                        tableMetaById,
                        columnMetaById
                ),
                vecLiteral, vecLiteral, limit * 2
        );

        String trimmedQuery = query.trim();
        String likePattern = "%" + trimmedQuery + "%";
        String lowerQuery = trimmedQuery.toLowerCase();
        List<Long> matchingTableIds = new ArrayList<>();
        for (var entry : tableMetaById.entrySet()) {
            String tName = entry.getValue().tableName();
            if (tName != null && tName.toLowerCase().contains(lowerQuery)) {
                matchingTableIds.add(entry.getKey());
            }
        }
        List<Long> matchingColumnIds = new ArrayList<>();
        for (var entry : columnMetaById.entrySet()) {
            String cName = entry.getValue().columnName();
            if (cName != null && cName.toLowerCase().contains(lowerQuery)) {
                matchingColumnIds.add(entry.getKey());
            }
        }

        List<RankedHit> lexicalHits = jdbcTemplate.query(
                """
                WITH approved_lexical AS (
                    SELECT 'TABLE' AS entity_type, id AS entity_id, version, catalog_table_id, NULL::bigint AS catalog_column_id,
                           business_name AS title, business_description AS description, synonyms
                    FROM semantic_table_metadata WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'COLUMN', id, version, NULL::bigint AS catalog_table_id,
                           catalog_column_id, business_name, business_description, synonyms
                    FROM semantic_column_metadata WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'TERM', id, version, catalog_table_id, catalog_column_id, term_name, definition, synonyms
                    FROM semantic_terms WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'METRIC', id, version, base_table_id, NULL::bigint, metric_name, description, synonyms
                    FROM semantic_metrics WHERE approval_status = 'APPROVED'
                    UNION ALL
                    SELECT 'JOIN', id, version, source_table_id, NULL::bigint, join_name, business_purpose, '{}'::text[]
                    FROM semantic_approved_joins WHERE approval_status = 'APPROVED'
                )
                SELECT al.entity_type, al.entity_id, al.version AS entity_version,
                       al.catalog_table_id, al.catalog_column_id,
                       al.title, al.description,
                       CASE WHEN LOWER(al.title) = LOWER(?) THEN 1.0 ELSE 0.5 END AS lex_score
                FROM approved_lexical al
                WHERE al.title ILIKE ? OR al.description ILIKE ? OR array_to_string(al.synonyms, ' ') ILIKE ?
                   OR al.catalog_table_id = ANY(?) OR al.catalog_column_id = ANY(?)
                ORDER BY lex_score DESC, al.title
                LIMIT ?
                """,
                (rs, rowNum) -> enrichHit(
                        SemanticEntityType.valueOf(rs.getString("entity_type")),
                        rs.getLong("entity_id"),
                        rs.getInt("entity_version"),
                        (Long) rs.getObject("catalog_table_id"),
                        (Long) rs.getObject("catalog_column_id"),
                        rs.getString("title"),
                        rs.getString("description"),
                        null,
                        tableMetaById,
                        columnMetaById
                ),
                trimmedQuery, likePattern, likePattern, likePattern,
                matchingTableIds.toArray(new Long[0]),
                matchingColumnIds.toArray(new Long[0]),
                limit * 2
        );

        Map<String, CandidateAccumulator> merged = new LinkedHashMap<>();
        for (int i = 0; i < vectorHits.size(); i++) {
            RankedHit hit = vectorHits.get(i);
            int rank = i + 1;
            String key = hit.entityType() + ":" + hit.entityId();
            merged.computeIfAbsent(key, k -> new CandidateAccumulator(hit)).setVectorRank(rank, hit.similarity());
        }
        for (int i = 0; i < lexicalHits.size(); i++) {
            RankedHit hit = lexicalHits.get(i);
            int rank = i + 1;
            String key = hit.entityType() + ":" + hit.entityId();
            merged.computeIfAbsent(key, k -> new CandidateAccumulator(hit)).setLexicalRank(rank);
        }

        List<SemanticSearchCandidate> candidates = new ArrayList<>();
        for (CandidateAccumulator acc : merged.values()) {
            double rrf = (acc.vectorRank != null ? 1.0 / (RRF_K + acc.vectorRank) : 0.0)
                    + (acc.lexicalRank != null ? 1.0 / (RRF_K + acc.lexicalRank) : 0.0);
            RankedHit h = acc.hit;
            candidates.add(new SemanticSearchCandidate(
                    h.entityType(), h.entityId(), h.entityVersion(),
                    h.catalogTableId(), h.schemaName(), h.tableName(),
                    h.catalogColumnId(), h.columnName(),
                    h.title(), h.description(),
                    rrf, acc.vectorSimilarity, acc.vectorRank, acc.lexicalRank
            ));
        }

        candidates.sort(Comparator.comparingDouble(SemanticSearchCandidate::rrfScore).reversed());
        if (candidates.size() > limit) {
            candidates = candidates.subList(0, limit);
        }

        return new SemanticSearchResponse(query, queryEmbed.modelName(), candidates.size(), candidates);
    }

    private RankedHit enrichHit(
            SemanticEntityType entityType, Long entityId, int entityVersion,
            Long catalogTableId, Long catalogColumnId,
            String title, String description, Double similarity,
            Map<Long, CatalogTableMeta> tableMetaById,
            Map<Long, CatalogColumnMeta> columnMetaById
    ) {
        CatalogColumnMeta colMeta = catalogColumnId != null ? columnMetaById.get(catalogColumnId) : null;
        Long resolvedTableId = catalogTableId != null ? catalogTableId : (colMeta != null ? colMeta.tableId() : null);
        CatalogTableMeta tableMeta = resolvedTableId != null ? tableMetaById.get(resolvedTableId) : null;
        return new RankedHit(
                entityType,
                entityId,
                entityVersion,
                resolvedTableId,
                tableMeta != null ? tableMeta.schemaName() : null,
                tableMeta != null ? tableMeta.tableName() : null,
                catalogColumnId,
                colMeta != null ? colMeta.columnName() : null,
                title,
                description,
                similarity
        );
    }

    private record CatalogTableMeta(String schemaName, String tableName) {}

    private record CatalogColumnMeta(Long tableId, String columnName) {}

    private record RankedHit(
            SemanticEntityType entityType, Long entityId, int entityVersion,
            Long catalogTableId, String schemaName, String tableName,
            Long catalogColumnId, String columnName,
            String title, String description, Double similarity
    ) {
    }

    private static class CandidateAccumulator {
        final RankedHit hit;
        Integer vectorRank;
        Double vectorSimilarity;
        Integer lexicalRank;

        CandidateAccumulator(RankedHit hit) {
            this.hit = hit;
        }

        void setVectorRank(int rank, Double similarity) {
            this.vectorRank = rank;
            this.vectorSimilarity = similarity;
        }

        void setLexicalRank(int rank) {
            this.lexicalRank = rank;
        }
    }
}
