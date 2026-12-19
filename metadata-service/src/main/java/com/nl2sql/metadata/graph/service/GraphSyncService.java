package com.nl2sql.metadata.graph.service;

import com.nl2sql.metadata.config.InternalTableFilter;
import com.nl2sql.metadata.graph.model.GraphSyncResult;
import com.nl2sql.metadata.graph.persistence.Neo4jSchemaInitializer;
import org.neo4j.driver.Driver;
import org.neo4j.driver.Session;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

import java.sql.Array;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

@Service
public class GraphSyncService {

    private final Driver driver;
    private final JdbcTemplate jdbcTemplate;
    private final Neo4jSchemaInitializer schemaInitializer;

    public GraphSyncService(
            Driver driver,
            JdbcTemplate jdbcTemplate,
            Neo4jSchemaInitializer schemaInitializer
    ) {
        this.driver = driver;
        this.jdbcTemplate = jdbcTemplate;
        this.schemaInitializer = schemaInitializer;
    }

    public GraphSyncResult synchronize() {
        schemaInitializer.ensureConstraints();
        String syncTs = Instant.now().toString();
        Map<String, Integer> nodesSynced = new LinkedHashMap<>();
        Map<String, Integer> relsSynced = new LinkedHashMap<>();

        try (Session session = driver.session()) {
            // 1. Databases
            var dbs = jdbcTemplate.queryForList(
                    "SELECT id, database_type, catalog_name, product_name, product_version, last_snapshot_id FROM catalog_databases"
            );
            for (var db : dbs) {
                session.run("""
                        MERGE (d:Database {catalogDatabaseId: $id})
                        SET d.databaseType = $dbType, d.catalogName = $catalogName,
                            d.productName = $productName, d.productVersion = $productVersion,
                            d.lastSnapshotId = $snapshotId, d.lastSynchronizedAt = $syncTs
                        """, Map.of(
                        "id", ((Number) db.get("id")).longValue(),
                        "dbType", str(db.get("database_type")),
                        "catalogName", str(db.get("catalog_name")),
                        "productName", str(db.get("product_name")),
                        "productVersion", str(db.get("product_version")),
                        "snapshotId", db.get("last_snapshot_id") != null ? ((Number) db.get("last_snapshot_id")).longValue() : -1L,
                        "syncTs", syncTs
                )).consume();
            }
            nodesSynced.put("Database", dbs.size());

            // 2. Schemas
            var schemas = jdbcTemplate.queryForList(
                    "SELECT id, database_id, schema_name FROM catalog_schemas WHERE is_active = TRUE"
            );
            for (var s : schemas) {
                session.run("""
                        MERGE (s:Schema {catalogSchemaId: $id})
                        SET s.schemaName = $schemaName, s.lastSynchronizedAt = $syncTs
                        WITH s
                        MATCH (d:Database {catalogDatabaseId: $dbId})
                        MERGE (d)-[r:CONTAINS]->(s)
                        SET r.lastSynchronizedAt = $syncTs
                        """, Map.of(
                        "id", ((Number) s.get("id")).longValue(),
                        "dbId", ((Number) s.get("database_id")).longValue(),
                        "schemaName", str(s.get("schema_name")),
                        "syncTs", syncTs
                )).consume();
            }
            nodesSynced.put("Schema", schemas.size());

            // 3. Tables (enriched with APPROVED semantic_table_metadata if present)
            var tables = jdbcTemplate.queryForList("""
                    SELECT ct.id, ct.schema_id, cs.schema_name, ct.table_name, ct.table_type, ct.remarks,
                           stm.business_name, stm.business_description, stm.domain
                    FROM catalog_tables ct
                    JOIN catalog_schemas cs ON cs.id = ct.schema_id
                    LEFT JOIN semantic_table_metadata stm ON stm.catalog_table_id = ct.id AND stm.approval_status = 'APPROVED'
                    WHERE ct.is_active = TRUE AND cs.is_active = TRUE
                    """);
            List<Long> activeTableIds = new ArrayList<>();
            for (var t : tables) {
                String tblName = str(t.get("table_name"));
                if (InternalTableFilter.isInternalAppTable(tblName)) {
                    continue;
                }
                long tid = ((Number) t.get("id")).longValue();
                activeTableIds.add(tid);
                session.run("""
                        MERGE (t:Table {catalogTableId: $id})
                        SET t.schemaName = $schemaName, t.tableName = $tableName, t.tableType = $tableType,
                            t.remarks = $remarks, t.businessName = $businessName,
                            t.businessDescription = $businessDesc, t.domain = $domain,
                            t.lastSynchronizedAt = $syncTs
                        WITH t
                        MATCH (s:Schema {catalogSchemaId: $schemaId})
                        MERGE (s)-[r:CONTAINS]->(t)
                        SET r.lastSynchronizedAt = $syncTs
                        """, Map.of(
                        "id", tid,
                        "schemaId", ((Number) t.get("schema_id")).longValue(),
                        "schemaName", str(t.get("schema_name")),
                        "tableName", tblName,
                        "tableType", str(t.get("table_type")),
                        "remarks", str(t.get("remarks")),
                        "businessName", str(t.get("business_name")),
                        "businessDesc", str(t.get("business_description")),
                        "domain", str(t.get("domain")),
                        "syncTs", syncTs
                )).consume();
            }
            if (!activeTableIds.isEmpty()) {
                session.run("MATCH (t:Table) WHERE NOT t.catalogTableId IN $activeIds DETACH DELETE t",
                        Map.of("activeIds", activeTableIds)).consume();
            }
            nodesSynced.put("Table", activeTableIds.size());

            // 4. Columns (enriched with APPROVED semantic_column_metadata)
            var columns = jdbcTemplate.queryForList("""
                    SELECT cc.id, cc.table_id, ct.table_name, cc.column_name, cc.type_name, cc.nullable, cc.ordinal_position,
                           scm.id AS semantic_col_id, scm.business_name, scm.semantic_role
                    FROM catalog_columns cc
                    JOIN catalog_tables ct ON ct.id = cc.table_id
                    LEFT JOIN semantic_column_metadata scm ON scm.catalog_column_id = cc.id AND scm.approval_status = 'APPROVED'
                    WHERE cc.is_active = TRUE AND ct.is_active = TRUE
                    """);
            int dimCount = 0;
            int colCount = 0;
            for (var c : columns) {
                if (InternalTableFilter.isInternalAppTable(str(c.get("table_name")))) {
                    continue;
                }
                colCount++;
                long cid = ((Number) c.get("id")).longValue();
                session.run("""
                        MERGE (c:Column {catalogColumnId: $id})
                        SET c.columnName = $colName, c.typeName = $typeName, c.nullable = $nullable,
                            c.ordinalPosition = $ord, c.businessName = $businessName,
                            c.semanticRole = $semanticRole, c.lastSynchronizedAt = $syncTs
                        WITH c
                        MATCH (t:Table {catalogTableId: $tableId})
                        MERGE (t)-[r:HAS_COLUMN]->(c)
                        SET r.lastSynchronizedAt = $syncTs
                        """, Map.of(
                        "id", cid,
                        "tableId", ((Number) c.get("table_id")).longValue(),
                        "colName", str(c.get("column_name")),
                        "typeName", str(c.get("type_name")),
                        "nullable", Boolean.TRUE.equals(c.get("nullable")),
                        "ord", ((Number) c.get("ordinal_position")).intValue(),
                        "businessName", str(c.get("business_name")),
                        "semanticRole", str(c.get("semantic_role")),
                        "syncTs", syncTs
                )).consume();

                if ("DIMENSION".equalsIgnoreCase(str(c.get("semantic_role"))) && c.get("semantic_col_id") != null) {
                    long scid = ((Number) c.get("semantic_col_id")).longValue();
                    session.run("""
                            MERGE (d:Dimension {semanticColumnId: $scid})
                            SET d.name = $bname, d.lastSynchronizedAt = $syncTs
                            WITH d
                            MATCH (c:Column {catalogColumnId: $cid})
                            MERGE (d)-[r:MAPS_TO]->(c)
                            SET r.lastSynchronizedAt = $syncTs
                            """, Map.of("scid", scid, "bname", str(c.get("business_name")), "cid", cid, "syncTs", syncTs)).consume();
                    dimCount++;
                }
            }
            nodesSynced.put("Column", colCount);
            nodesSynced.put("Dimension", dimCount);

            // 5. Remove stale REFERENCES and APPROVED_JOIN edges before re-merging active ones
            session.run("MATCH ()-[r:REFERENCES]-() DELETE r").consume();
            session.run("MATCH ()-[r:APPROVED_JOIN]-() DELETE r").consume();

            // 6. Foreign Key Relationships (composite-safe, grouped by constraint)
            var fkRows = jdbcTemplate.queryForList("""
                    SELECT cr.constraint_name, cr.source_table_id, cr.target_table_id,
                           array_agg(sc.id ORDER BY cr.key_seq) AS src_col_ids,
                           array_agg(sc.column_name ORDER BY cr.key_seq) AS src_col_names,
                           array_agg(tc.id ORDER BY cr.key_seq) AS tgt_col_ids,
                           array_agg(tc.column_name ORDER BY cr.key_seq) AS tgt_col_names
                    FROM catalog_relationships cr
                    JOIN catalog_columns sc ON sc.table_id = cr.source_table_id AND sc.column_name = cr.source_column
                    JOIN catalog_columns tc ON tc.table_id = cr.target_table_id AND tc.column_name = cr.target_column
                    GROUP BY cr.constraint_name, cr.source_table_id, cr.target_table_id
                    """);
            int colRefCount = 0;
            for (var fk : fkRows) {
                List<Long> srcColIds = toLongList(fk.get("src_col_ids"));
                List<String> srcColNames = toStringList(fk.get("src_col_names"));
                List<Long> tgtColIds = toLongList(fk.get("tgt_col_ids"));
                List<String> tgtColNames = toStringList(fk.get("tgt_col_names"));
                String fkName = str(fk.get("constraint_name"));

                session.run("""
                        MATCH (st:Table {catalogTableId: $srcId}), (tt:Table {catalogTableId: $tgtId})
                        CREATE (st)-[r:REFERENCES {
                            constraintName: $fkName,
                            sourceColumnIds: $srcColIds,
                            sourceColumnNames: $srcColNames,
                            targetColumnIds: $tgtColIds,
                            targetColumnNames: $tgtColNames,
                            origin: 'PHYSICAL_FK',
                            approvalStatus: 'SYSTEM',
                            lastSynchronizedAt: $syncTs
                        }]->(tt)
                        """, Map.of(
                        "srcId", ((Number) fk.get("source_table_id")).longValue(),
                        "tgtId", ((Number) fk.get("target_table_id")).longValue(),
                        "fkName", fkName,
                        "srcColIds", srcColIds,
                        "srcColNames", srcColNames,
                        "tgtColIds", tgtColIds,
                        "tgtColNames", tgtColNames,
                        "syncTs", syncTs
                )).consume();

                for (int i = 0; i < srcColIds.size(); i++) {
                    session.run("""
                            MATCH (sc:Column {catalogColumnId: $scId}), (tc:Column {catalogColumnId: $tcId})
                            CREATE (sc)-[:REFERENCES {constraintName: $fkName, keySeq: $seq, lastSynchronizedAt: $syncTs}]->(tc)
                            """, Map.of("scId", srcColIds.get(i), "tcId", tgtColIds.get(i), "fkName", fkName, "seq", i + 1, "syncTs", syncTs)).consume();
                    colRefCount++;
                }
            }
            relsSynced.put("TABLE_REFERENCES", fkRows.size());
            relsSynced.put("COLUMN_REFERENCES", colRefCount);

            // 7. Approved Business Joins (APPROVED only)
            var joins = jdbcTemplate.queryForList("""
                    SELECT id, join_name, source_table_id, target_table_id, source_column_ids, target_column_ids,
                           join_type, business_purpose, version
                    FROM semantic_approved_joins
                    WHERE approval_status = 'APPROVED'
                    """);
            Map<Long, String> colNameById = new LinkedHashMap<>();
            for (var c : columns) {
                colNameById.put(((Number) c.get("id")).longValue(), str(c.get("column_name")));
            }
            for (var j : joins) {
                List<Long> srcColIds = toLongList(j.get("source_column_ids"));
                List<Long> tgtColIds = toLongList(j.get("target_column_ids"));
                List<String> srcColNames = srcColIds.stream().map(id -> colNameById.getOrDefault(id, "")).toList();
                List<String> tgtColNames = tgtColIds.stream().map(id -> colNameById.getOrDefault(id, "")).toList();
                session.run("""
                        MATCH (st:Table {catalogTableId: $srcId}), (tt:Table {catalogTableId: $tgtId})
                        CREATE (st)-[r:APPROVED_JOIN {
                            semanticJoinId: $joinId,
                            joinName: $joinName,
                            joinType: $joinType,
                            sourceColumnIds: $srcColIds,
                            sourceColumnNames: $srcColNames,
                            targetColumnIds: $tgtColIds,
                            targetColumnNames: $tgtColNames,
                            businessPurpose: $purpose,
                            origin: 'APPROVED_JOIN',
                            approvalStatus: 'APPROVED',
                            version: $version,
                            lastSynchronizedAt: $syncTs
                        }]->(tt)
                        """, Map.ofEntries(
                        Map.entry("srcId", ((Number) j.get("source_table_id")).longValue()),
                        Map.entry("tgtId", ((Number) j.get("target_table_id")).longValue()),
                        Map.entry("joinId", ((Number) j.get("id")).longValue()),
                        Map.entry("joinName", str(j.get("join_name"))),
                        Map.entry("joinType", str(j.get("join_type"))),
                        Map.entry("srcColIds", srcColIds),
                        Map.entry("srcColNames", srcColNames),
                        Map.entry("tgtColIds", tgtColIds),
                        Map.entry("tgtColNames", tgtColNames),
                        Map.entry("purpose", str(j.get("business_purpose"))),
                        Map.entry("version", ((Number) j.get("version")).intValue()),
                        Map.entry("syncTs", syncTs)
                )).consume();
            }
            relsSynced.put("APPROVED_JOIN", joins.size());

            // 8. Business Terms (APPROVED only)
            var terms = jdbcTemplate.queryForList("""
                    SELECT id, term_name, definition, catalog_table_id, catalog_column_id, version
                    FROM semantic_terms
                    WHERE approval_status = 'APPROVED'
                    """);
            for (var term : terms) {
                long termId = ((Number) term.get("id")).longValue();
                session.run("""
                        MERGE (bt:BusinessTerm {semanticTermId: $id})
                        SET bt.termName = $name, bt.definition = $def, bt.version = $ver, bt.lastSynchronizedAt = $syncTs
                        """, Map.of(
                        "id", termId, "name", str(term.get("term_name")),
                        "def", str(term.get("definition")), "ver", ((Number) term.get("version")).intValue(),
                        "syncTs", syncTs
                )).consume();
                if (term.get("catalog_table_id") != null) {
                    session.run("""
                            MATCH (bt:BusinessTerm {semanticTermId: $tid}), (t:Table {catalogTableId: $tabId})
                            MERGE (bt)-[:MAPS_TO]->(t)
                            """, Map.of("tid", termId, "tabId", ((Number) term.get("catalog_table_id")).longValue())).consume();
                }
                if (term.get("catalog_column_id") != null) {
                    session.run("""
                            MATCH (bt:BusinessTerm {semanticTermId: $tid}), (c:Column {catalogColumnId: $colId})
                            MERGE (bt)-[:MAPS_TO]->(c)
                            """, Map.of("tid", termId, "colId", ((Number) term.get("catalog_column_id")).longValue())).consume();
                }
            }
            nodesSynced.put("BusinessTerm", terms.size());

            // 9. Metrics (APPROVED only)
            var metrics = jdbcTemplate.queryForList("""
                    SELECT id, metric_name, description, calculation_formula, unit, base_table_id, version
                    FROM semantic_metrics
                    WHERE approval_status = 'APPROVED'
                    """);
            for (var m : metrics) {
                long mid = ((Number) m.get("id")).longValue();
                session.run("""
                        MERGE (m:Metric {semanticMetricId: $id})
                        SET m.metricName = $name, m.description = $desc, m.calculationFormula = $formula,
                            m.unit = $unit, m.version = $ver, m.lastSynchronizedAt = $syncTs
                        WITH m
                        MATCH (t:Table {catalogTableId: $baseTableId})
                        MERGE (m)-[:USES_TABLE]->(t)
                        """, Map.of(
                        "id", mid, "name", str(m.get("metric_name")), "desc", str(m.get("description")),
                        "formula", str(m.get("calculation_formula")), "unit", str(m.get("unit")),
                        "ver", ((Number) m.get("version")).intValue(),
                        "baseTableId", ((Number) m.get("base_table_id")).longValue(),
                        "syncTs", syncTs
                )).consume();
            }
            nodesSynced.put("Metric", metrics.size());
        }

        return new GraphSyncResult("SUCCESS", Instant.now(), nodesSynced, relsSynced);
    }

    private String str(Object o) {
        return o == null ? "" : o.toString();
    }

    private List<Long> toLongList(Object sqlArrayObj) {
        if (sqlArrayObj == null) return List.of();
        try {
            Object[] arr = (Object[]) ((Array) sqlArrayObj).getArray();
            return Arrays.stream(arr).map(x -> ((Number) x).longValue()).toList();
        } catch (Exception e) {
            return List.of();
        }
    }

    private List<String> toStringList(Object sqlArrayObj) {
        if (sqlArrayObj == null) return List.of();
        try {
            Object[] arr = (Object[]) ((Array) sqlArrayObj).getArray();
            return Arrays.stream(arr).map(Object::toString).toList();
        } catch (Exception e) {
            return List.of();
        }
    }
}
