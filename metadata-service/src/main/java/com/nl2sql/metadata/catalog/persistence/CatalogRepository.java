package com.nl2sql.metadata.catalog.persistence;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.nl2sql.metadata.catalog.model.CatalogColumnInfo;
import com.nl2sql.metadata.catalog.model.CatalogConstraintInfo;
import com.nl2sql.metadata.catalog.model.CatalogRelationshipInfo;
import com.nl2sql.metadata.catalog.model.CatalogSchemaInfo;
import com.nl2sql.metadata.catalog.model.CatalogTableInfo;
import com.nl2sql.metadata.catalog.model.IngestionHistoryRecord;
import com.nl2sql.metadata.catalog.model.SchemaDriftReport;
import com.nl2sql.metadata.catalog.service.SchemaDriftDetector.ExistingColumnState;
import com.nl2sql.metadata.catalog.service.SchemaDriftDetector.ExistingTableState;
import com.nl2sql.metadata.config.InternalTableFilter;
import com.nl2sql.metadata.model.ColumnMetadata;
import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.ForeignKeyMetadata;
import com.nl2sql.metadata.model.IndexMetadata;
import com.nl2sql.metadata.model.TableMetadata;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.sql.Timestamp;
import java.time.Instant;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

@Repository
public class CatalogRepository {

    private final JdbcTemplate jdbcTemplate;
    private final ObjectMapper objectMapper;

    public CatalogRepository(JdbcTemplate jdbcTemplate, ObjectMapper objectMapper) {
        this.jdbcTemplate = jdbcTemplate;
        this.objectMapper = objectMapper;
    }

    public Set<String> findActiveSchemas(String databaseType, String catalogName) {
        return new HashSet<>(jdbcTemplate.queryForList(
                """
                SELECT s.schema_name
                FROM catalog_schemas s
                JOIN catalog_databases d ON d.id = s.database_id
                WHERE d.database_type = ? AND d.catalog_name = ? AND s.is_active = TRUE
                """,
                String.class,
                databaseType,
                catalogName
        ));
    }

    public Map<String, ExistingTableState> findActiveTables(String databaseType, String catalogName) {
        Map<String, ExistingTableState> result = new HashMap<>();
        var tables = jdbcTemplate.query(
                """
                SELECT t.id, s.schema_name, t.table_name, t.table_type, t.remarks
                FROM catalog_tables t
                JOIN catalog_schemas s ON s.id = t.schema_id
                JOIN catalog_databases d ON d.id = s.database_id
                WHERE d.database_type = ? AND d.catalog_name = ? AND t.is_active = TRUE
                """,
                (rs, rowNum) -> new Object[]{
                        rs.getLong("id"),
                        rs.getString("schema_name"),
                        rs.getString("table_name"),
                        rs.getString("table_type"),
                        rs.getString("remarks")
                },
                databaseType,
                catalogName
        );

        for (Object[] row : tables) {
            Long tableId = (Long) row[0];
            String schemaName = (String) row[1];
            String tableName = (String) row[2];
            String tableType = (String) row[3];
            String remarks = (String) row[4];

            Map<String, ExistingColumnState> cols = new HashMap<>();
            jdbcTemplate.query(
                    """
                    SELECT column_name, data_type, type_name, column_size, decimal_digits, nullable, default_value, ordinal_position
                    FROM catalog_columns
                    WHERE table_id = ? AND is_active = TRUE
                    """,
                    rs -> {
                        cols.put(rs.getString("column_name"), new ExistingColumnState(
                                rs.getInt("data_type"),
                                rs.getString("type_name"),
                                (Integer) rs.getObject("column_size"),
                                (Integer) rs.getObject("decimal_digits"),
                                rs.getBoolean("nullable"),
                                rs.getString("default_value"),
                                rs.getInt("ordinal_position")
                        ));
                    },
                    tableId
            );

            Set<String> fks = new HashSet<>();
            jdbcTemplate.query(
                    """
                    SELECT constraint_name, string_agg(source_column, ',' ORDER BY key_seq) AS src_cols, target_table
                    FROM catalog_foreign_keys
                    WHERE source_table_id = ?
                    GROUP BY constraint_name, target_table
                    """,
                    rs -> {
                        String cName = rs.getString("constraint_name");
                        String srcCols = rs.getString("src_cols");
                        String tgtTable = rs.getString("target_table");
                        fks.add((cName != null ? cName : "") + "(" + srcCols + "->" + tgtTable + ")");
                    },
                    tableId
            );

            result.put(schemaName + "." + tableName, new ExistingTableState(schemaName, tableName, tableType, remarks, cols, fks));
        }
        return result;
    }

    public Long upsertDatabase(DatabaseMetadata metadata, Long snapshotId, Instant now) {
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO catalog_databases (database_type, catalog_name, product_name, product_version, last_snapshot_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (database_type, catalog_name)
                DO UPDATE SET product_name = EXCLUDED.product_name,
                              product_version = EXCLUDED.product_version,
                              last_snapshot_id = EXCLUDED.last_snapshot_id,
                              updated_at = EXCLUDED.updated_at
                RETURNING id
                """,
                Long.class,
                metadata.databaseType(),
                metadata.catalog(),
                metadata.databaseProductName(),
                metadata.databaseProductVersion(),
                snapshotId,
                Timestamp.from(now)
        );
    }

    public void deactivateMissingSchemas(Long databaseId, Set<String> activeSchemas, Instant now) {
        if (activeSchemas.isEmpty()) {
            jdbcTemplate.update("UPDATE catalog_schemas SET is_active = FALSE, updated_at = ? WHERE database_id = ?", Timestamp.from(now), databaseId);
            return;
        }
        String placeholders = String.join(",", activeSchemas.stream().map(s -> "?").toList());
        Object[] params = new Object[activeSchemas.size() + 2];
        params[0] = Timestamp.from(now);
        params[1] = databaseId;
        int i = 2;
        for (String s : activeSchemas) {
            params[i++] = s;
        }
        jdbcTemplate.update(
                "UPDATE catalog_schemas SET is_active = FALSE, updated_at = ? WHERE database_id = ? AND schema_name NOT IN (" + placeholders + ")",
                params
        );
    }

    public Long upsertSchema(Long databaseId, String schemaName, Instant now) {
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO catalog_schemas (database_id, schema_name, is_active, updated_at)
                VALUES (?, ?, TRUE, ?)
                ON CONFLICT (database_id, schema_name)
                DO UPDATE SET is_active = TRUE, updated_at = EXCLUDED.updated_at
                RETURNING id
                """,
                Long.class,
                databaseId,
                schemaName,
                Timestamp.from(now)
        );
    }

    public void deactivateMissingTables(Long schemaId, Set<String> activeTables, Instant now) {
        if (activeTables.isEmpty()) {
            jdbcTemplate.update("UPDATE catalog_tables SET is_active = FALSE, updated_at = ? WHERE schema_id = ?", Timestamp.from(now), schemaId);
            return;
        }
        String placeholders = String.join(",", activeTables.stream().map(t -> "?").toList());
        Object[] params = new Object[activeTables.size() + 2];
        params[0] = Timestamp.from(now);
        params[1] = schemaId;
        int i = 2;
        for (String t : activeTables) {
            params[i++] = t;
        }
        jdbcTemplate.update(
                "UPDATE catalog_tables SET is_active = FALSE, updated_at = ? WHERE schema_id = ? AND table_name NOT IN (" + placeholders + ")",
                params
        );
    }

    public Long upsertTable(Long schemaId, TableMetadata table, Instant now) {
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO catalog_tables (schema_id, table_name, table_type, remarks, is_active, updated_at)
                VALUES (?, ?, ?, ?, TRUE, ?)
                ON CONFLICT (schema_id, table_name)
                DO UPDATE SET table_type = EXCLUDED.table_type,
                              remarks = EXCLUDED.remarks,
                              is_active = TRUE,
                              updated_at = EXCLUDED.updated_at
                RETURNING id
                """,
                Long.class,
                schemaId,
                table.name(),
                table.type(),
                table.remarks(),
                Timestamp.from(now)
        );
    }

    public void deactivateMissingColumns(Long tableId, Set<String> activeColumns, Instant now) {
        if (activeColumns.isEmpty()) {
            jdbcTemplate.update("UPDATE catalog_columns SET is_active = FALSE, updated_at = ? WHERE table_id = ?", Timestamp.from(now), tableId);
            return;
        }
        String placeholders = String.join(",", activeColumns.stream().map(c -> "?").toList());
        Object[] params = new Object[activeColumns.size() + 2];
        params[0] = Timestamp.from(now);
        params[1] = tableId;
        int i = 2;
        for (String c : activeColumns) {
            params[i++] = c;
        }
        jdbcTemplate.update(
                "UPDATE catalog_columns SET is_active = FALSE, updated_at = ? WHERE table_id = ? AND column_name NOT IN (" + placeholders + ")",
                params
        );
    }

    public void upsertColumn(Long tableId, ColumnMetadata col, Instant now) {
        jdbcTemplate.update(
                """
                INSERT INTO catalog_columns (table_id, column_name, data_type, type_name, column_size, decimal_digits, nullable, default_value, ordinal_position, is_active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, TRUE, ?)
                ON CONFLICT (table_id, column_name)
                DO UPDATE SET data_type = EXCLUDED.data_type,
                              type_name = EXCLUDED.type_name,
                              column_size = EXCLUDED.column_size,
                              decimal_digits = EXCLUDED.decimal_digits,
                              nullable = EXCLUDED.nullable,
                              default_value = EXCLUDED.default_value,
                              ordinal_position = EXCLUDED.ordinal_position,
                              is_active = TRUE,
                              updated_at = EXCLUDED.updated_at
                """,
                tableId,
                col.name(),
                col.dataType(),
                col.typeName(),
                col.columnSize(),
                col.decimalDigits(),
                col.nullable(),
                col.defaultValue(),
                col.ordinalPosition(),
                Timestamp.from(now)
        );
    }

    public void replaceTableDetails(Long tableId, TableMetadata table) {
        jdbcTemplate.update("DELETE FROM catalog_primary_keys WHERE table_id = ?", tableId);
        jdbcTemplate.update("DELETE FROM catalog_foreign_keys WHERE source_table_id = ?", tableId);
        jdbcTemplate.update("DELETE FROM catalog_indexes WHERE table_id = ?", tableId);
        jdbcTemplate.update("DELETE FROM catalog_constraints WHERE table_id = ?", tableId);
        jdbcTemplate.update("DELETE FROM catalog_relationships WHERE source_table_id = ?", tableId);

        if (table.primaryKey() != null) {
            var pk = table.primaryKey();
            for (int i = 0; i < pk.columnNames().size(); i++) {
                jdbcTemplate.update(
                        "INSERT INTO catalog_primary_keys (table_id, constraint_name, column_name, key_seq) VALUES (?, ?, ?, ?)",
                        tableId, pk.constraintName(), pk.columnNames().get(i), (short) (i + 1)
                );
            }
            insertConstraint(tableId, pk.constraintName(), "PRIMARY_KEY", pk.columnNames());
        }

        for (ForeignKeyMetadata fk : table.importedKeys()) {
            for (int i = 0; i < fk.sourceColumns().size(); i++) {
                jdbcTemplate.update(
                        """
                        INSERT INTO catalog_foreign_keys (source_table_id, constraint_name, source_column, target_schema, target_table, target_column, key_seq, update_rule, delete_rule)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        tableId,
                        fk.constraintName(),
                        fk.sourceColumns().get(i),
                        fk.targetSchema(),
                        fk.targetTable(),
                        fk.targetColumns().get(i),
                        (short) (i + 1),
                        fk.updateRule(),
                        fk.deleteRule()
                );
            }
            insertConstraint(tableId, fk.constraintName(), "FOREIGN_KEY", fk.sourceColumns());
        }

        for (IndexMetadata idx : table.indexes()) {
            for (int i = 0; i < idx.columnNames().size(); i++) {
                jdbcTemplate.update(
                        "INSERT INTO catalog_indexes (table_id, index_name, is_unique, column_name, ordinal_position) VALUES (?, ?, ?, ?, ?)",
                        tableId, idx.indexName(), idx.unique(), idx.columnNames().get(i), i + 1
                );
            }
            if (idx.unique()) {
                insertConstraint(tableId, idx.indexName(), "UNIQUE_INDEX", idx.columnNames());
            }
        }
    }

    public void populateRelationships(Long databaseId, Map<String, Long> tableIdMap, List<TableMetadata> tables) {
        for (TableMetadata table : tables) {
            String sourceSchema = table.schema() != null ? table.schema() : "public";
            Long sourceTableId = tableIdMap.get(sourceSchema + "." + table.name());
            if (sourceTableId == null) {
                continue;
            }
            for (ForeignKeyMetadata fk : table.importedKeys()) {
                String targetSchema = fk.targetSchema() != null ? fk.targetSchema() : sourceSchema;
                Long targetTableId = tableIdMap.get(targetSchema + "." + fk.targetTable());
                if (targetTableId == null) {
                    continue;
                }
                for (int i = 0; i < fk.sourceColumns().size(); i++) {
                    jdbcTemplate.update(
                            """
                            INSERT INTO catalog_relationships (source_table_id, target_table_id, constraint_name, source_column, target_column, key_seq)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            sourceTableId,
                            targetTableId,
                            fk.constraintName(),
                            fk.sourceColumns().get(i),
                            fk.targetColumns().get(i),
                            (short) (i + 1)
                    );
                }
            }
        }
    }

    public Long recordIngestionHistory(
            Long snapshotId,
            String databaseType,
            String catalogName,
            String status,
            SchemaDriftReport driftReport,
            String errorMessage,
            Instant ingestedAt
    ) {
        String driftJson = null;
        if (driftReport != null) {
            try {
                driftJson = objectMapper.writeValueAsString(driftReport);
            } catch (JsonProcessingException e) {
                throw new IllegalStateException("Failed to serialize drift report", e);
            }
        }
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO catalog_ingestion_history (snapshot_id, database_type, catalog_name, status, drift_summary, error_message, ingested_at)
                VALUES (?, ?, ?, ?, ?::jsonb, ?, ?)
                RETURNING id
                """,
                Long.class,
                snapshotId,
                databaseType,
                catalogName,
                status,
                driftJson,
                errorMessage,
                Timestamp.from(ingestedAt)
        );
    }

    public List<IngestionHistoryRecord> findIngestionHistory() {
        return jdbcTemplate.query(
                """
                SELECT id, snapshot_id, database_type, catalog_name, status, drift_summary::text, error_message, ingested_at
                FROM catalog_ingestion_history
                ORDER BY ingested_at DESC, id DESC
                """,
                (rs, rowNum) -> new IngestionHistoryRecord(
                        rs.getLong("id"),
                        rs.getLong("snapshot_id"),
                        rs.getString("database_type"),
                        rs.getString("catalog_name"),
                        rs.getString("status"),
                        rs.getString(6),
                        rs.getString("error_message"),
                        rs.getTimestamp("ingested_at").toInstant()
                )
        );
    }

    public List<CatalogSchemaInfo> findSchemas() {
        return jdbcTemplate.query(
                """
                SELECT s.id, d.database_type, d.catalog_name, s.schema_name
                FROM catalog_schemas s
                JOIN catalog_databases d ON d.id = s.database_id
                WHERE s.is_active = TRUE
                ORDER BY d.catalog_name, s.schema_name
                """,
                (rs, rowNum) -> new CatalogSchemaInfo(
                        rs.getLong("id"),
                        rs.getString("database_type"),
                        rs.getString("catalog_name"),
                        rs.getString("schema_name")
                )
        );
    }

    public List<CatalogTableInfo> findTables(String schemaFilter) {
        List<CatalogTableInfo> rows;
        if (schemaFilter != null && !schemaFilter.isBlank()) {
            rows = jdbcTemplate.query(
                    """
                    SELECT t.id, s.schema_name, t.table_name, t.table_type, t.remarks
                    FROM catalog_tables t
                    JOIN catalog_schemas s ON s.id = t.schema_id
                    WHERE t.is_active = TRUE AND s.is_active = TRUE AND LOWER(s.schema_name) = LOWER(?)
                    ORDER BY s.schema_name, t.table_name
                    """,
                    (rs, rowNum) -> new CatalogTableInfo(
                            rs.getLong("id"),
                            rs.getString("schema_name"),
                            rs.getString("table_name"),
                            rs.getString("table_type"),
                            rs.getString("remarks")
                    ),
                    schemaFilter
            );
        } else {
            rows = jdbcTemplate.query(
                    """
                    SELECT t.id, s.schema_name, t.table_name, t.table_type, t.remarks
                    FROM catalog_tables t
                    JOIN catalog_schemas s ON s.id = t.schema_id
                    WHERE t.is_active = TRUE AND s.is_active = TRUE
                    ORDER BY s.schema_name, t.table_name
                    """,
                    (rs, rowNum) -> new CatalogTableInfo(
                            rs.getLong("id"),
                            rs.getString("schema_name"),
                            rs.getString("table_name"),
                            rs.getString("table_type"),
                            rs.getString("remarks")
                    )
            );
        }
        return rows.stream()
                .filter(t -> !InternalTableFilter.isInternalAppTable(t.tableName()))
                .toList();
    }

    public List<CatalogColumnInfo> findColumnsByTable(String tableName) {
        if (InternalTableFilter.isInternalAppTable(tableName)) {
            return List.of();
        }
        return jdbcTemplate.query(
                """
                SELECT c.id, c.column_name, c.data_type, c.type_name, c.column_size, c.decimal_digits, c.nullable, c.default_value, c.ordinal_position
                FROM catalog_columns c
                JOIN catalog_tables t ON t.id = c.table_id
                WHERE LOWER(t.table_name) = LOWER(?) AND t.is_active = TRUE AND c.is_active = TRUE
                ORDER BY c.ordinal_position
                """,
                (rs, rowNum) -> new CatalogColumnInfo(
                        rs.getLong("id"),
                        rs.getString("column_name"),
                        rs.getInt("data_type"),
                        rs.getString("type_name"),
                        (Integer) rs.getObject("column_size"),
                        (Integer) rs.getObject("decimal_digits"),
                        rs.getBoolean("nullable"),
                        rs.getString("default_value"),
                        rs.getInt("ordinal_position")
                ),
                tableName
        );
    }

    public List<CatalogConstraintInfo> findConstraintsByTable(String tableName) {
        if (InternalTableFilter.isInternalAppTable(tableName)) {
            return List.of();
        }
        return jdbcTemplate.query(
                """
                SELECT cc.id, cc.constraint_name, cc.constraint_type, cc.columns_json::text
                FROM catalog_constraints cc
                JOIN catalog_tables t ON t.id = cc.table_id
                WHERE LOWER(t.table_name) = LOWER(?) AND t.is_active = TRUE
                ORDER BY cc.constraint_type, cc.constraint_name
                """,
                (rs, rowNum) -> new CatalogConstraintInfo(
                        rs.getLong("id"),
                        rs.getString("constraint_name"),
                        rs.getString("constraint_type"),
                        rs.getString(4)
                ),
                tableName
        );
    }

    public List<CatalogRelationshipInfo> findRelationshipsByTable(String tableName) {
        if (InternalTableFilter.isInternalAppTable(tableName)) {
            return List.of();
        }
        return jdbcTemplate.query(
                """
                SELECT r.id, r.constraint_name,
                       ss.schema_name AS source_schema, st.table_name AS source_table, r.source_column,
                       ts.schema_name AS target_schema, tt.table_name AS target_table, r.target_column,
                       r.key_seq
                FROM catalog_relationships r
                JOIN catalog_tables st ON st.id = r.source_table_id
                JOIN catalog_schemas ss ON ss.id = st.schema_id
                JOIN catalog_tables tt ON tt.id = r.target_table_id
                JOIN catalog_schemas ts ON ts.id = tt.schema_id
                WHERE (LOWER(st.table_name) = LOWER(?) OR LOWER(tt.table_name) = LOWER(?))
                  AND st.is_active = TRUE AND tt.is_active = TRUE
                ORDER BY r.constraint_name, r.key_seq
                """,
                (rs, rowNum) -> new CatalogRelationshipInfo(
                        rs.getLong("id"),
                        rs.getString("constraint_name"),
                        rs.getString("source_schema"),
                        rs.getString("source_table"),
                        rs.getString("source_column"),
                        rs.getString("target_schema"),
                        rs.getString("target_table"),
                        rs.getString("target_column"),
                        rs.getShort("key_seq")
                ),
                tableName,
                tableName
        ).stream()
                .filter(r -> !InternalTableFilter.isInternalAppTable(r.sourceTable())
                        && !InternalTableFilter.isInternalAppTable(r.targetTable()))
                .toList();
    }

    private void insertConstraint(Long tableId, String constraintName, String constraintType, List<String> columns) {
        try {
            String json = objectMapper.writeValueAsString(columns);
            jdbcTemplate.update(
                    "INSERT INTO catalog_constraints (table_id, constraint_name, constraint_type, columns_json) VALUES (?, ?, ?, ?::jsonb)",
                    tableId, constraintName, constraintType, json
            );
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Failed to serialize constraint columns", e);
        }
    }
}
