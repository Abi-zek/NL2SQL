package com.nl2sql.metadata.catalog.service;

import com.nl2sql.metadata.catalog.model.CatalogColumnInfo;
import com.nl2sql.metadata.catalog.model.CatalogConstraintInfo;
import com.nl2sql.metadata.catalog.model.CatalogIngestionResult;
import com.nl2sql.metadata.catalog.model.CatalogRelationshipInfo;
import com.nl2sql.metadata.catalog.model.CatalogSchemaInfo;
import com.nl2sql.metadata.catalog.model.CatalogTableInfo;
import com.nl2sql.metadata.catalog.model.IngestionHistoryRecord;
import com.nl2sql.metadata.catalog.model.SchemaDriftReport;
import com.nl2sql.metadata.catalog.persistence.CatalogRepository;
import com.nl2sql.metadata.model.ColumnMetadata;
import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.TableMetadata;
import com.nl2sql.metadata.persistence.MetadataRepository;
import com.nl2sql.metadata.persistence.MetadataRepository.SnapshotRecord;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Instant;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;
import java.util.Set;

@Service
public class CatalogService {

    private final MetadataRepository metadataRepository;
    private final CatalogRepository catalogRepository;
    private final SchemaDriftDetector driftDetector;

    public CatalogService(
            MetadataRepository metadataRepository,
            CatalogRepository catalogRepository,
            SchemaDriftDetector driftDetector
    ) {
        this.metadataRepository = metadataRepository;
        this.catalogRepository = catalogRepository;
        this.driftDetector = driftDetector;
    }

    @Transactional
    public CatalogIngestionResult ingestLatestSnapshot() {
        SnapshotRecord snapshot = metadataRepository.findLatestSnapshot()
                .orElseThrow(() -> new NoSuchElementException("No metadata snapshots found."));
        return ingestSnapshot(snapshot);
    }

    @Transactional
    public CatalogIngestionResult ingestSnapshotById(Long snapshotId) {
        SnapshotRecord snapshot = metadataRepository.findSnapshotById(snapshotId)
                .orElseThrow(() -> new NoSuchElementException("Snapshot not found with id: " + snapshotId));
        return ingestSnapshot(snapshot);
    }

    private CatalogIngestionResult ingestSnapshot(SnapshotRecord snapshot) {
        DatabaseMetadata metadata = snapshot.metadata();
        if (metadata == null || metadata.tables() == null) {
            throw new IllegalArgumentException("Snapshot " + snapshot.id() + " has invalid or empty metadata.");
        }

        String dbType = metadata.databaseType();
        String catalogName = metadata.catalog() != null ? metadata.catalog() : snapshot.catalogName();
        Instant now = Instant.now();

        Set<String> existingSchemas = catalogRepository.findActiveSchemas(dbType, catalogName);
        var existingTables = catalogRepository.findActiveTables(dbType, catalogName);
        SchemaDriftReport driftReport = driftDetector.detect(metadata, existingSchemas, existingTables);

        Long databaseId = catalogRepository.upsertDatabase(metadata, snapshot.id(), now);

        Map<String, List<TableMetadata>> tablesBySchema = new HashMap<>();
        for (TableMetadata table : metadata.tables()) {
            String schema = table.schema() != null ? table.schema() : "public";
            tablesBySchema.computeIfAbsent(schema, k -> new java.util.ArrayList<>()).add(table);
        }

        catalogRepository.deactivateMissingSchemas(databaseId, tablesBySchema.keySet(), now);

        Map<String, Long> tableIdMap = new HashMap<>();
        for (var entry : tablesBySchema.entrySet()) {
            String schemaName = entry.getKey();
            List<TableMetadata> schemaTables = entry.getValue();

            Long schemaId = catalogRepository.upsertSchema(databaseId, schemaName, now);
            Set<String> activeTableNames = new HashSet<>();
            for (TableMetadata t : schemaTables) {
                activeTableNames.add(t.name());
            }
            catalogRepository.deactivateMissingTables(schemaId, activeTableNames, now);

            for (TableMetadata table : schemaTables) {
                Long tableId = catalogRepository.upsertTable(schemaId, table, now);
                tableIdMap.put(schemaName + "." + table.name(), tableId);

                Set<String> activeColumns = new HashSet<>();
                for (ColumnMetadata col : table.columns()) {
                    activeColumns.add(col.name());
                    catalogRepository.upsertColumn(tableId, col, now);
                }
                catalogRepository.deactivateMissingColumns(tableId, activeColumns, now);
                catalogRepository.replaceTableDetails(tableId, table);
            }
        }

        catalogRepository.populateRelationships(databaseId, tableIdMap, metadata.tables());

        Long ingestionId = catalogRepository.recordIngestionHistory(
                snapshot.id(), dbType, catalogName, "SUCCESS", driftReport, null, now
        );

        return new CatalogIngestionResult(
                ingestionId, snapshot.id(), dbType, catalogName, "SUCCESS", now, driftReport
        );
    }

    public List<IngestionHistoryRecord> getIngestionHistory() {
        return catalogRepository.findIngestionHistory();
    }

    public List<CatalogSchemaInfo> getSchemas() {
        return catalogRepository.findSchemas();
    }

    public List<CatalogTableInfo> getTables(String schema) {
        return catalogRepository.findTables(schema);
    }

    public List<CatalogColumnInfo> getColumns(String tableName) {
        return catalogRepository.findColumnsByTable(tableName);
    }

    public List<CatalogConstraintInfo> getConstraints(String tableName) {
        return catalogRepository.findConstraintsByTable(tableName);
    }

    public List<CatalogRelationshipInfo> getRelationships(String tableName) {
        return catalogRepository.findRelationshipsByTable(tableName);
    }
}
