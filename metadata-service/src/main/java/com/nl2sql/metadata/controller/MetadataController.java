package com.nl2sql.metadata.controller;

import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.TableRelationship;
import com.nl2sql.metadata.service.MetadataService;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.sql.SQLException;
import java.util.Map;
import java.util.NoSuchElementException;

@RestController
@RequestMapping("/api/metadata")
public class MetadataController {

    private final MetadataService metadataService;

    public MetadataController(MetadataService metadataService) {
        this.metadataService = metadataService;
    }

    @PostMapping("/test-connection")
    public ResponseEntity<Map<String, Object>> testConnection() throws SQLException {
        return ResponseEntity.ok(metadataService.testConnection());
    }

    @PostMapping("/extract")
    public ResponseEntity<DatabaseMetadata> extractMetadata() throws SQLException {
        return ResponseEntity.ok(metadataService.extractAndPersist());
    }

    @GetMapping("/latest")
    public ResponseEntity<DatabaseMetadata> getLatestMetadata() {
        return ResponseEntity.ok(metadataService.getLatestMetadata());
    }

    @GetMapping("/tables/{tableName}/relationships")
    public ResponseEntity<TableRelationship> getTableRelationships(@PathVariable String tableName) {
        return ResponseEntity.ok(metadataService.getTableRelationships(tableName));
    }

    @GetMapping(value = "/export", produces = MediaType.APPLICATION_JSON_VALUE)
    public ResponseEntity<String> exportJson() {
        String json = metadataService.exportLatestJson();
        return ResponseEntity.ok()
                .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"metadata-export.json\"")
                .contentType(MediaType.APPLICATION_JSON)
                .body(json);
    }

    @ExceptionHandler(NoSuchElementException.class)
    public ResponseEntity<Map<String, String>> handleNotFound(NoSuchElementException ex) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(SQLException.class)
    public ResponseEntity<Map<String, String>> handleSqlException(SQLException ex) {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY).body(Map.of("error", ex.getMessage()));
    }
}
