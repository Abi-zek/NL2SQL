package com.nl2sql.metadata.execution;

import com.nl2sql.metadata.config.ConnectionContextHolder;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.SQLException;
import java.util.Map;

@RestController
@RequestMapping("/api/execute")
public class ExecutionController {

    private final JdbcExecutionService executionService;
    private final String internalToken;

    public ExecutionController(
            JdbcExecutionService executionService,
            @Value("${nl2sql.internal-token:}") String internalToken
    ) {
        this.executionService = executionService;
        this.internalToken = internalToken == null ? "" : internalToken;
    }

    private void verifyInternalToken(String callerToken) {
        if (!internalToken.isBlank()) {
            String provided = callerToken == null ? "" : callerToken;
            if (!MessageDigest.isEqual(
                    internalToken.getBytes(StandardCharsets.UTF_8),
                    provided.getBytes(StandardCharsets.UTF_8))) {
                throw new SecurityException("Invalid internal service token.");
            }
        }
    }

    @PostMapping
    public ResponseEntity<ExecutionResult> execute(
            @RequestHeader(value = "X-Internal-Service-Token", required = false) String callerToken,
            @RequestBody ExecutionRequest request
    ) throws SQLException {
        verifyInternalToken(callerToken);
        if (request.connectionId() != null && !request.connectionId().isBlank()) {
            ConnectionContextHolder.setConnectionId(request.connectionId());
        }
        try {
            return ResponseEntity.ok(executionService.executeApproved(request));
        } finally {
            ConnectionContextHolder.clear();
        }
    }

    @GetMapping("/{executionId}/status")
    public ResponseEntity<ExecutionStatusResponse> status(
            @RequestHeader(value = "X-Internal-Service-Token", required = false) String callerToken,
            @PathVariable String executionId
    ) {
        verifyInternalToken(callerToken);
        ExecutionStatusResponse status = executionService.getStatus(executionId);
        if (status == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).build();
        }
        return ResponseEntity.ok(status);
    }

    @PostMapping("/{executionId}/cancel")
    public ResponseEntity<ExecutionStatusResponse> cancel(
            @RequestHeader(value = "X-Internal-Service-Token", required = false) String callerToken,
            @PathVariable String executionId
    ) {
        verifyInternalToken(callerToken);
        ExecutionStatusResponse status = executionService.cancelExecution(executionId);
        if (status == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND).build();
        }
        return ResponseEntity.ok(status);
    }

    @ExceptionHandler(IllegalStateException.class)
    public ResponseEntity<Map<String, String>> handleCancelled(IllegalStateException ex) {
        return ResponseEntity.status(HttpStatus.CONFLICT).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(SecurityException.class)
    public ResponseEntity<Map<String, String>> handleSecurity(SecurityException ex) {
        return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<Map<String, String>> handleBadRequest(IllegalArgumentException ex) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(Map.of("error", ex.getMessage()));
    }

    @ExceptionHandler(SQLException.class)
    public ResponseEntity<Map<String, String>> handleSql(SQLException ex) {
        return ResponseEntity.status(HttpStatus.BAD_GATEWAY).body(Map.of("error", ex.getMessage()));
    }
}
