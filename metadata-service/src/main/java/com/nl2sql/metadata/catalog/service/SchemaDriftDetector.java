package com.nl2sql.metadata.catalog.service;

import com.nl2sql.metadata.catalog.model.SchemaDriftReport;
import com.nl2sql.metadata.model.ColumnMetadata;
import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.ForeignKeyMetadata;
import com.nl2sql.metadata.model.TableMetadata;
import org.springframework.stereotype.Component;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

@Component
public class SchemaDriftDetector {

    public record ExistingColumnState(
            int dataType,
            String typeName,
            Integer columnSize,
            Integer decimalDigits,
            boolean nullable,
            String defaultValue,
            int ordinalPosition
    ) {
    }

    public record ExistingTableState(
            String schemaName,
            String tableName,
            String tableType,
            String remarks,
            Map<String, ExistingColumnState> columns,
            Set<String> foreignKeyKeys
    ) {
    }

    public SchemaDriftReport detect(
            DatabaseMetadata incoming,
            Set<String> existingSchemas,
            Map<String, ExistingTableState> existingTables
    ) {
        Set<String> incomingSchemas = new HashSet<>();
        Map<String, TableMetadata> incomingTableMap = new HashMap<>();

        for (TableMetadata table : incoming.tables()) {
            String schema = table.schema() != null ? table.schema() : "public";
            incomingSchemas.add(schema);
            incomingTableMap.put(schema + "." + table.name(), table);
        }

        List<String> addedSchemas = incomingSchemas.stream().filter(s -> !existingSchemas.contains(s)).sorted().toList();
        List<String> removedSchemas = existingSchemas.stream().filter(s -> !incomingSchemas.contains(s)).sorted().toList();

        List<String> addedTables = new ArrayList<>();
        List<String> removedTables = new ArrayList<>();
        List<String> modifiedTables = new ArrayList<>();
        List<String> addedColumns = new ArrayList<>();
        List<String> removedColumns = new ArrayList<>();
        List<String> modifiedColumns = new ArrayList<>();
        List<String> addedForeignKeys = new ArrayList<>();
        List<String> removedForeignKeys = new ArrayList<>();

        for (var entry : incomingTableMap.entrySet()) {
            String fullTable = entry.getKey();
            TableMetadata incTable = entry.getValue();
            ExistingTableState extTable = existingTables.get(fullTable);

            if (extTable == null) {
                addedTables.add(fullTable);
                for (ColumnMetadata col : incTable.columns()) {
                    addedColumns.add(fullTable + "." + col.name());
                }
                for (ForeignKeyMetadata fk : incTable.importedKeys()) {
                    addedForeignKeys.add(fullTable + ":" + fkKey(fk));
                }
                continue;
            }

            if (!Objects.equals(extTable.tableType(), incTable.type())
                    || !Objects.equals(extTable.remarks(), incTable.remarks())) {
                modifiedTables.add(fullTable);
            }

            Map<String, ColumnMetadata> incCols = new HashMap<>();
            for (ColumnMetadata col : incTable.columns()) {
                incCols.put(col.name(), col);
                ExistingColumnState extCol = extTable.columns().get(col.name());
                if (extCol == null) {
                    addedColumns.add(fullTable + "." + col.name());
                } else if (isColumnModified(extCol, col)) {
                    modifiedColumns.add(fullTable + "." + col.name());
                }
            }
            for (String extColName : extTable.columns().keySet()) {
                if (!incCols.containsKey(extColName)) {
                    removedColumns.add(fullTable + "." + extColName);
                }
            }

            Set<String> incFks = new HashSet<>();
            for (ForeignKeyMetadata fk : incTable.importedKeys()) {
                String k = fkKey(fk);
                incFks.add(k);
                if (!extTable.foreignKeyKeys().contains(k)) {
                    addedForeignKeys.add(fullTable + ":" + k);
                }
            }
            for (String extFk : extTable.foreignKeyKeys()) {
                if (!incFks.contains(extFk)) {
                    removedForeignKeys.add(fullTable + ":" + extFk);
                }
            }
        }

        for (String extTable : existingTables.keySet()) {
            if (!incomingTableMap.containsKey(extTable)) {
                removedTables.add(extTable);
            }
        }

        return new SchemaDriftReport(
                addedSchemas, removedSchemas,
                addedTables, removedTables, modifiedTables,
                addedColumns, removedColumns, modifiedColumns,
                addedForeignKeys, removedForeignKeys
        );
    }

    private boolean isColumnModified(ExistingColumnState ext, ColumnMetadata inc) {
        return ext.dataType() != inc.dataType()
                || !Objects.equals(ext.typeName(), inc.typeName())
                || !Objects.equals(ext.columnSize(), inc.columnSize())
                || !Objects.equals(ext.decimalDigits(), inc.decimalDigits())
                || ext.nullable() != inc.nullable()
                || !Objects.equals(ext.defaultValue(), inc.defaultValue())
                || ext.ordinalPosition() != inc.ordinalPosition();
    }

    private String fkKey(ForeignKeyMetadata fk) {
        return (fk.constraintName() != null ? fk.constraintName() : "")
                + "(" + String.join(",", fk.sourceColumns()) + "->" + fk.targetTable() + ")";
    }
}
