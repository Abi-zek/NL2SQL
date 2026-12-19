package com.nl2sql.metadata.connection;

import com.nl2sql.metadata.config.TargetDbProperties;
import org.springframework.stereotype.Component;

import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.LinkedHashMap;
import java.util.Map;

@Component
public class JdbcConnectionManager {

    private final TargetDbProperties properties;

    public JdbcConnectionManager(TargetDbProperties properties) {
        this.properties = properties;
    }

    public Connection getConnection() throws SQLException {
        if (properties.url() == null || properties.url().isBlank()) {
            throw new IllegalStateException("Target database URL (nl2sql.target-db.url) is not configured.");
        }
        return DriverManager.getConnection(
                properties.url(),
                properties.username(),
                properties.password()
        );
    }

    public Map<String, Object> testConnection() throws SQLException {
        try (Connection connection = getConnection()) {
            DatabaseMetaData metaData = connection.getMetaData();
            Map<String, Object> info = new LinkedHashMap<>();
            info.put("status", "CONNECTED");
            info.put("databaseProductName", metaData.getDatabaseProductName());
            info.put("databaseProductVersion", metaData.getDatabaseProductVersion());
            info.put("driverName", metaData.getDriverName());
            info.put("driverVersion", metaData.getDriverVersion());
            info.put("catalog", connection.getCatalog());
            info.put("schema", connection.getSchema());
            return info;
        }
    }
}
