package com.nl2sql.metadata.extraction;

import com.nl2sql.metadata.config.InternalTableFilter;
import com.nl2sql.metadata.config.TargetDbProperties;
import com.nl2sql.metadata.connection.DatabaseAdapter;
import com.nl2sql.metadata.connection.DatabaseAdapterRegistry;
import com.nl2sql.metadata.connection.JdbcConnectionManager;
import com.nl2sql.metadata.model.ColumnMetadata;
import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.ForeignKeyMetadata;
import com.nl2sql.metadata.model.IndexMetadata;
import com.nl2sql.metadata.model.PrimaryKeyMetadata;
import com.nl2sql.metadata.model.TableMetadata;
import org.springframework.stereotype.Component;

import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

@Component
public class JdbcMetadataExtractor {

    private final JdbcConnectionManager connectionManager;
    private final DatabaseAdapterRegistry adapterRegistry;
    private final TargetDbProperties properties;

    public JdbcMetadataExtractor(
            JdbcConnectionManager connectionManager,
            DatabaseAdapterRegistry adapterRegistry,
            TargetDbProperties properties
    ) {
        this.connectionManager = connectionManager;
        this.adapterRegistry = adapterRegistry;
        this.properties = properties;
    }

    public DatabaseMetadata extract() throws SQLException {
        DatabaseAdapter adapter = adapterRegistry.getAdapter(properties.type());

        try (Connection connection = connectionManager.getConnection()) {
            DatabaseMetaData metaData = connection.getMetaData();
            String catalog = adapter.resolveCatalog(connection, properties.catalog());
            String schemaPattern = adapter.resolveSchemaPattern(properties.schemaPattern());

            List<String> catalogs = extractCatalogs(metaData);
            List<String> schemas = extractSchemas(metaData, adapter);
            List<TableMetadata> tables = extractTables(metaData, adapter, catalog, schemaPattern);

            return new DatabaseMetadata(
                    metaData.getDatabaseProductName(),
                    metaData.getDatabaseProductVersion(),
                    adapter.getDatabaseType(),
                    catalog,
                    catalogs,
                    schemas,
                    Instant.now(),
                    tables
            );
        }
    }

    private List<String> extractCatalogs(DatabaseMetaData metaData) throws SQLException {
        List<String> catalogs = new ArrayList<>();
        try (ResultSet rs = metaData.getCatalogs()) {
            while (rs.next()) {
                catalogs.add(rs.getString("TABLE_CAT"));
            }
        }
        return catalogs;
    }

    private List<String> extractSchemas(DatabaseMetaData metaData, DatabaseAdapter adapter) throws SQLException {
        List<String> schemas = new ArrayList<>();
        try (ResultSet rs = metaData.getSchemas()) {
            while (rs.next()) {
                String schemaName = rs.getString("TABLE_SCHEM");
                if (!adapter.isSystemSchema(schemaName)) {
                    schemas.add(schemaName);
                }
            }
        }
        return schemas;
    }

    private List<TableMetadata> extractTables(
            DatabaseMetaData metaData,
            DatabaseAdapter adapter,
            String catalog,
            String schemaPattern
    ) throws SQLException {
        List<TableMetadata> tables = new ArrayList<>();
        String[] types = adapter.getSupportedTableTypes().toArray(String[]::new);

        try (ResultSet rs = metaData.getTables(catalog, schemaPattern, "%", types)) {
            while (rs.next()) {
                String tableCatalog = rs.getString("TABLE_CAT");
                String tableSchema = rs.getString("TABLE_SCHEM");
                if (adapter.isSystemSchema(tableSchema)) {
                    continue;
                }
                String tableName = rs.getString("TABLE_NAME");
                if (InternalTableFilter.isInternalAppTable(tableName)) {
                    continue;
                }
                String tableType = rs.getString("TABLE_TYPE");
                String remarks = rs.getString("REMARKS");

                List<ColumnMetadata> columns = extractColumns(metaData, tableCatalog, tableSchema, tableName);
                PrimaryKeyMetadata primaryKey = extractPrimaryKey(metaData, tableCatalog, tableSchema, tableName);
                List<ForeignKeyMetadata> importedKeys = extractForeignKeys(metaData, tableCatalog, tableSchema, tableName, true);
                List<ForeignKeyMetadata> exportedKeys = extractForeignKeys(metaData, tableCatalog, tableSchema, tableName, false);
                List<IndexMetadata> indexes = extractIndexes(metaData, tableCatalog, tableSchema, tableName);

                tables.add(new TableMetadata(
                        tableCatalog,
                        tableSchema,
                        tableName,
                        tableType,
                        remarks,
                        columns,
                        primaryKey,
                        importedKeys,
                        exportedKeys,
                        indexes
                ));
            }
        }
        return tables;
    }

    private List<ColumnMetadata> extractColumns(
            DatabaseMetaData metaData,
            String catalog,
            String schema,
            String tableName
    ) throws SQLException {
        List<ColumnMetadata> columns = new ArrayList<>();
        try (ResultSet rs = metaData.getColumns(catalog, schema, tableName, "%")) {
            while (rs.next()) {
                Integer columnSize = rs.getObject("COLUMN_SIZE") != null ? rs.getInt("COLUMN_SIZE") : null;
                Integer decimalDigits = rs.getObject("DECIMAL_DIGITS") != null ? rs.getInt("DECIMAL_DIGITS") : null;
                boolean nullable = rs.getInt("NULLABLE") == DatabaseMetaData.columnNullable;

                columns.add(new ColumnMetadata(
                        rs.getString("COLUMN_NAME"),
                        rs.getInt("DATA_TYPE"),
                        rs.getString("TYPE_NAME"),
                        columnSize,
                        decimalDigits,
                        nullable,
                        rs.getString("COLUMN_DEF"),
                        rs.getInt("ORDINAL_POSITION")
                ));
            }
        }
        columns.sort(Comparator.comparingInt(ColumnMetadata::ordinalPosition));
        return columns;
    }

    private PrimaryKeyMetadata extractPrimaryKey(
            DatabaseMetaData metaData,
            String catalog,
            String schema,
            String tableName
    ) throws SQLException {
        String pkName = null;
        Map<Short, String> orderedColumns = new TreeMap<>();

        try (ResultSet rs = metaData.getPrimaryKeys(catalog, schema, tableName)) {
            while (rs.next()) {
                if (pkName == null) {
                    pkName = rs.getString("PK_NAME");
                }
                short keySeq = rs.getShort("KEY_SEQ");
                String columnName = rs.getString("COLUMN_NAME");
                orderedColumns.put(keySeq, columnName);
            }
        }

        if (orderedColumns.isEmpty()) {
            return null;
        }
        return new PrimaryKeyMetadata(pkName, new ArrayList<>(orderedColumns.values()));
    }

    private List<ForeignKeyMetadata> extractForeignKeys(
            DatabaseMetaData metaData,
            String catalog,
            String schema,
            String tableName,
            boolean imported
    ) throws SQLException {
        Map<String, ForeignKeyAccumulator> grouped = new LinkedHashMap<>();

        try (ResultSet rs = imported
                ? metaData.getImportedKeys(catalog, schema, tableName)
                : metaData.getExportedKeys(catalog, schema, tableName)) {
            while (rs.next()) {
                String fkName = rs.getString("FK_NAME");
                String pkTable = rs.getString("PKTABLE_NAME");
                String fkTable = rs.getString("FKTABLE_NAME");
                String key = fkName != null ? fkName : (fkTable + "->" + pkTable);

                ForeignKeyAccumulator acc = grouped.computeIfAbsent(key, k -> {
                    try {
                        return new ForeignKeyAccumulator(
                                fkName,
                                rs.getString("FKTABLE_SCHEM"),
                                fkTable,
                                rs.getString("PKTABLE_SCHEM"),
                                pkTable,
                                rs.getShort("UPDATE_RULE"),
                                rs.getShort("DELETE_RULE")
                        );
                    } catch (SQLException e) {
                        throw new RuntimeException(e);
                    }
                });

                short keySeq = rs.getShort("KEY_SEQ");
                acc.sourceColumns.put(keySeq, rs.getString("FKCOLUMN_NAME"));
                acc.targetColumns.put(keySeq, rs.getString("PKCOLUMN_NAME"));
            }
        }

        List<ForeignKeyMetadata> result = new ArrayList<>();
        for (ForeignKeyAccumulator acc : grouped.values()) {
            result.add(acc.toMetadata());
        }
        return result;
    }

    private List<IndexMetadata> extractIndexes(
            DatabaseMetaData metaData,
            String catalog,
            String schema,
            String tableName
    ) throws SQLException {
        Map<String, IndexAccumulator> grouped = new LinkedHashMap<>();

        try (ResultSet rs = metaData.getIndexInfo(catalog, schema, tableName, false, false)) {
            while (rs.next()) {
                short type = rs.getShort("TYPE");
                if (type == DatabaseMetaData.tableIndexStatistic) {
                    continue;
                }
                String indexName = rs.getString("INDEX_NAME");
                if (indexName == null) {
                    continue;
                }
                boolean unique = !rs.getBoolean("NON_UNIQUE");
                short ordinal = rs.getShort("ORDINAL_POSITION");
                String columnName = rs.getString("COLUMN_NAME");

                IndexAccumulator acc = grouped.computeIfAbsent(indexName, k -> new IndexAccumulator(indexName, unique));
                if (columnName != null) {
                    acc.columns.put(ordinal, columnName);
                }
            }
        }

        List<IndexMetadata> result = new ArrayList<>();
        for (IndexAccumulator acc : grouped.values()) {
            result.add(new IndexMetadata(acc.indexName, acc.unique, new ArrayList<>(acc.columns.values())));
        }
        return result;
    }

    private static class ForeignKeyAccumulator {
        final String constraintName;
        final String sourceSchema;
        final String sourceTable;
        final String targetSchema;
        final String targetTable;
        final short updateRule;
        final short deleteRule;
        final Map<Short, String> sourceColumns = new TreeMap<>();
        final Map<Short, String> targetColumns = new TreeMap<>();

        ForeignKeyAccumulator(
                String constraintName,
                String sourceSchema,
                String sourceTable,
                String targetSchema,
                String targetTable,
                short updateRule,
                short deleteRule
        ) {
            this.constraintName = constraintName;
            this.sourceSchema = sourceSchema;
            this.sourceTable = sourceTable;
            this.targetSchema = targetSchema;
            this.targetTable = targetTable;
            this.updateRule = updateRule;
            this.deleteRule = deleteRule;
        }

        ForeignKeyMetadata toMetadata() {
            return new ForeignKeyMetadata(
                    constraintName,
                    sourceSchema,
                    sourceTable,
                    new ArrayList<>(sourceColumns.values()),
                    targetSchema,
                    targetTable,
                    new ArrayList<>(targetColumns.values()),
                    updateRule,
                    deleteRule
            );
        }
    }

    private static class IndexAccumulator {
        final String indexName;
        final boolean unique;
        final Map<Short, String> columns = new TreeMap<>();

        IndexAccumulator(String indexName, boolean unique) {
            this.indexName = indexName;
            this.unique = unique;
        }
    }
}
