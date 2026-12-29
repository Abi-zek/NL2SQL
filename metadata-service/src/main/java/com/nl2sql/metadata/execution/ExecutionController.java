package com.nl2sql.metadata.execution;

import com.nl2sql.metadata.config.ConnectionContextHolder;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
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

    @PostMapping
    public ResponseEntity<ExecutionResult> execute(
            @RequestHeader(value = "X-Internal-Service-Token", required = false) String callerToken,
            @RequestBody ExecutionRequest request
    ) throws SQLException {
        if (!internalToken.isBlank()) {
            String provided = callerToken == null ? "" : callerToken;
            if (!MessageDigest.isEqual(
                    internalToken.getBytes(StandardCharsets.UTF_8),
                    provided.getBytes(StandardCharsets.UTF_8))) {
                throw new SecurityException("Invalid internal service token.");
            }
        }
        if (request.connectionId() != null && !request.connectionId().isBlank()) {
            ConnectionContextHolder.setConnectionId(request.connectionId());
        }
        try {
            return ResponseEntity.ok(executionService.executeApproved(request));
        } finally {
            ConnectionContextHolder.clear();
        }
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
