package com.nl2sql.metadata.semantic.controller;

import com.nl2sql.metadata.config.ConnectionContextHolder;
import com.nl2sql.metadata.semantic.model.ApprovalStatus;
import com.nl2sql.metadata.semantic.model.SemanticApprovedJoin;
import com.nl2sql.metadata.semantic.model.SemanticColumnMetadata;
import com.nl2sql.metadata.semantic.model.SemanticEntityType;
import com.nl2sql.metadata.semantic.model.SemanticMetric;
import com.nl2sql.metadata.semantic.model.SemanticSearchResponse;
import com.nl2sql.metadata.semantic.model.SemanticTableMetadata;
import com.nl2sql.metadata.semantic.model.SemanticTerm;
import com.nl2sql.metadata.semantic.model.SemanticVersionRecord;
import com.nl2sql.metadata.semantic.service.SemanticService;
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
@RequestMapping("/api/semantic")
public class SemanticController {

    private final SemanticService semanticService;

    public SemanticController(SemanticService semanticService) {
        this.semanticService = semanticService;
    }

    @PostMapping("/tables")
    public ResponseEntity<SemanticTableMetadata> saveTable(@RequestBody TableRequest req) {
        return ResponseEntity.ok(semanticService.saveTableMetadata(
                req.catalogTableId(), req.businessName(), req.businessDescription(),
                req.domain(), req.synonyms(), req.owner(), req.changeNotes()
        ));
    }

    @PostMapping("/columns")
    public ResponseEntity<SemanticColumnMetadata> saveColumn(@RequestBody ColumnRequest req) {
        return ResponseEntity.ok(semanticService.saveColumnMetadata(
                req.catalogColumnId(), req.businessName(), req.businessDescription(),
                req.semanticRole(), req.synonyms(), req.owner(), req.changeNotes()
        ));
    }

    @PostMapping("/terms")
    public ResponseEntity<SemanticTerm> saveTerm(@RequestBody TermRequest req) {
        return ResponseEntity.ok(semanticService.saveTerm(
                req.termName(), req.definition(), req.synonyms(),
                req.catalogTableId(), req.catalogColumnId(), req.owner(), req.changeNotes()
        ));
    }

    @PostMapping("/metrics")
    public ResponseEntity<SemanticMetric> saveMetric(@RequestBody MetricRequest req) {
        return ResponseEntity.ok(semanticService.saveMetric(
                req.metricName(), req.description(), req.calculationFormula(), req.unit(),
                req.synonyms(), req.baseTableId(), req.owner(), req.changeNotes()
        ));
    }

    @PostMapping("/joins")
    public ResponseEntity<SemanticApprovedJoin> saveJoin(@RequestBody JoinRequest req) {
        return ResponseEntity.ok(semanticService.saveApprovedJoin(
                req.joinName(), req.sourceTableId(), req.targetTableId(),
                req.sourceColumnIds(), req.targetColumnIds(), req.joinType(),
                req.businessPurpose(), req.owner(), req.changeNotes()
        ));
    }

    @PostMapping("/{entityType}/{entityId}/approval")
    public ResponseEntity<Map<String, String>> updateApproval(
            @PathVariable SemanticEntityType entityType,
            @PathVariable Long entityId,
            @RequestBody ApprovalRequest req
    ) {
        semanticService.updateApprovalStatus(entityType, entityId, req.status(), req.changedBy(), req.changeNotes());
        return ResponseEntity.ok(Map.of("status", "UPDATED", "newApprovalStatus", req.status().name()));
    }

    @GetMapping("/{entityType}/{entityId}/history")
    public ResponseEntity<List<SemanticVersionRecord>> getHistory(
            @PathVariable SemanticEntityType entityType,
            @PathVariable Long entityId
    ) {
        return ResponseEntity.ok(semanticService.getVersionHistory(entityType, entityId));
    }

    @PostMapping("/search")
    public ResponseEntity<SemanticSearchResponse> search(@RequestBody SearchRequest req) {
        if (req.connectionId() != null && !req.connectionId().isBlank()) {
            ConnectionContextHolder.setConnectionId(req.connectionId());
        }
        int limit = req.limit() != null && req.limit() > 0 ? req.limit() : 10;
        return ResponseEntity.ok(semanticService.hybridSearch(req.query(), limit));
    }

    @ExceptionHandler(NoSuchElementException.class)
    public ResponseEntity<Map<String, String>> handleNotFound(NoSuchElementException ex) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<Map<String, String>> handleBadRequest(IllegalArgumentException ex) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(Map.of("error", ex.getMessage()));
    }

    public record TableRequest(Long catalogTableId, String businessName, String businessDescription, String domain, List<String> synonyms, String owner, String changeNotes) {}
    public record ColumnRequest(Long catalogColumnId, String businessName, String businessDescription, String semanticRole, List<String> synonyms, String owner, String changeNotes) {}
    public record TermRequest(String termName, String definition, List<String> synonyms, Long catalogTableId, Long catalogColumnId, String owner, String changeNotes) {}
    public record MetricRequest(String metricName, String description, String calculationFormula, String unit, List<String> synonyms, Long baseTableId, String owner, String changeNotes) {}
    public record JoinRequest(String joinName, Long sourceTableId, Long targetTableId, List<Long> sourceColumnIds, List<Long> targetColumnIds, String joinType, String businessPurpose, String owner, String changeNotes) {}
    public record ApprovalRequest(ApprovalStatus status, String changedBy, String changeNotes) {}
    public record SearchRequest(String query, Integer limit, String connectionId) {}
}
