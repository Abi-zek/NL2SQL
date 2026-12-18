package com.nl2sql.metadata.graph.controller;

import com.nl2sql.metadata.graph.model.GraphJoinPath;
import com.nl2sql.metadata.graph.model.GraphMetricDetail;
import com.nl2sql.metadata.graph.model.GraphRelationshipEdge;
import com.nl2sql.metadata.graph.model.GraphStatusResponse;
import com.nl2sql.metadata.graph.model.GraphSyncResult;
import com.nl2sql.metadata.graph.model.GraphTableNode;
import com.nl2sql.metadata.graph.service.GraphQueryService;
import com.nl2sql.metadata.graph.service.GraphSyncService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;
import java.util.NoSuchElementException;

@RestController
@RequestMapping("/api/graph")
public class GraphController {

    private final GraphSyncService syncService;
    private final GraphQueryService queryService;

    public GraphController(GraphSyncService syncService, GraphQueryService queryService) {
        this.syncService = syncService;
        this.queryService = queryService;
    }

    @PostMapping("/sync")
    public ResponseEntity<GraphSyncResult> sync() {
        return ResponseEntity.ok(syncService.synchronize());
    }

    @GetMapping("/status")
    public ResponseEntity<GraphStatusResponse> status() {
        return ResponseEntity.ok(queryService.getStatus());
    }

    @GetMapping("/tables")
    public ResponseEntity<List<GraphTableNode>> listTables() {
        return ResponseEntity.ok(queryService.listTables());
    }

    @GetMapping("/tables/{tableId}/relationships")
    public ResponseEntity<List<GraphRelationshipEdge>> getTableRelationships(@PathVariable Long tableId) {
        return ResponseEntity.ok(queryService.getTableRelationships(tableId));
    }

    @PostMapping("/traverse")
    public ResponseEntity<List<GraphJoinPath>> traverse(@RequestBody TraverseRequest req) {
        int depth = req.maxDepth() != null ? req.maxDepth() : 2;
        return ResponseEntity.ok(queryService.traverseFromTables(req.startTableIds(), depth));
    }

    @PostMapping("/join-path")
    public ResponseEntity<List<GraphJoinPath>> joinPath(@RequestBody JoinPathRequest req) {
        int depth = req.maxDepth() != null ? req.maxDepth() : 4;
        return ResponseEntity.ok(queryService.findJoinPaths(req.tableIds(), depth));
    }

    @GetMapping("/metrics/{metricId}")
    public ResponseEntity<GraphMetricDetail> getMetric(@PathVariable Long metricId) {
        return ResponseEntity.ok(queryService.getMetricDetail(metricId));
    }

    @ExceptionHandler(NoSuchElementException.class)
    public ResponseEntity<Map<String, String>> handleNotFound(NoSuchElementException ex) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<Map<String, String>> handleBadRequest(IllegalArgumentException ex) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(Map.of("error", ex.getMessage()));
    }

    public record TraverseRequest(List<Long> startTableIds, Integer maxDepth) {}
    public record JoinPathRequest(List<Long> tableIds, Integer maxDepth) {}
}
