package com.nl2sql.metadata.catalog.controller;

import com.nl2sql.metadata.catalog.model.CatalogColumnInfo;
import com.nl2sql.metadata.catalog.model.CatalogConstraintInfo;
import com.nl2sql.metadata.catalog.model.CatalogIngestionResult;
import com.nl2sql.metadata.catalog.model.CatalogRelationshipInfo;
import com.nl2sql.metadata.catalog.model.CatalogSchemaInfo;
import com.nl2sql.metadata.catalog.model.CatalogTableInfo;
import com.nl2sql.metadata.catalog.model.IngestionHistoryRecord;
import com.nl2sql.metadata.catalog.service.CatalogService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

@RestController
@RequestMapping("/api/catalog")
public class CatalogController {

    private final CatalogService catalogService;

    public CatalogController(CatalogService catalogService) {
        this.catalogService = catalogService;
    }

    @PostMapping("/ingest/latest")
    public ResponseEntity<CatalogIngestionResult> ingestLatest() {
        return ResponseEntity.ok(catalogService.ingestLatestSnapshot());
    }

    @PostMapping("/ingest/{snapshotId}")
    public ResponseEntity<CatalogIngestionResult> ingestSnapshot(@PathVariable Long snapshotId) {
        return ResponseEntity.ok(catalogService.ingestSnapshotById(snapshotId));
    }

    @GetMapping("/ingestion-history")
    public ResponseEntity<List<IngestionHistoryRecord>> getIngestionHistory() {
        return ResponseEntity.ok(catalogService.getIngestionHistory());
    }

    @GetMapping("/schemas")
    public ResponseEntity<List<CatalogSchemaInfo>> getSchemas() {
        return ResponseEntity.ok(catalogService.getSchemas());
    }

    @GetMapping("/tables")
    public ResponseEntity<List<CatalogTableInfo>> getTables(@RequestParam(required = false) String schema) {
        return ResponseEntity.ok(catalogService.getTables(schema));
    }

    @GetMapping("/tables/{tableName}/columns")
    public ResponseEntity<List<CatalogColumnInfo>> getColumns(@PathVariable String tableName) {
        return ResponseEntity.ok(catalogService.getColumns(tableName));
    }

    @GetMapping("/tables/{tableName}/constraints")
    public ResponseEntity<List<CatalogConstraintInfo>> getConstraints(@PathVariable String tableName) {
        return ResponseEntity.ok(catalogService.getConstraints(tableName));
    }

    @GetMapping("/tables/{tableName}/relationships")
    public ResponseEntity<List<CatalogRelationshipInfo>> getRelationships(@PathVariable String tableName) {
        return ResponseEntity.ok(catalogService.getRelationships(tableName));
    }

    @ExceptionHandler(NoSuchElementException.class)
    public ResponseEntity<Map<String, String>> handleNotFound(NoSuchElementException ex) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", ex.getMessage()));
    }
}
