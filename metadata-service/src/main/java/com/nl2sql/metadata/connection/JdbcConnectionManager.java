package com.nl2sql.metadata.connection;

import com.nl2sql.metadata.config.ConnectionContextHolder;
import com.nl2sql.metadata.config.MultiConnectionProperties;
import com.nl2sql.metadata.config.TargetDbProperties;
import org.springframework.beans.factory.annotation.Autowired;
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
    private final MultiConnectionProperties multiConnectionProperties;

    public JdbcConnectionManager(TargetDbProperties properties) {
        this(properties, new MultiConnectionProperties());
    }

    @Autowired
    public JdbcConnectionManager(
            TargetDbProperties properties,
            MultiConnectionProperties multiConnectionProperties
    ) {
        this.properties = properties;
        this.multiConnectionProperties = multiConnectionProperties != null
                ? multiConnectionProperties
                : new MultiConnectionProperties();
    }

    public Connection getConnection() throws SQLException {
        String connId = ConnectionContextHolder.getConnectionId();
        var entry = multiConnectionProperties.getConnections().get(connId);
        if (entry != null && entry.getTargetDb() != null
                && entry.getTargetDb().getUrl() != null
                && !entry.getTargetDb().getUrl().isBlank()) {
            var target = entry.getTargetDb();
            String user = (target.getUsername() != null && !target.getUsername().isBlank())
                    ? target.getUsername()
                    : properties.username();
            String pass = (target.getPassword() != null && !target.getPassword().isBlank())
                    ? target.getPassword()
                    : properties.password();
            return DriverManager.getConnection(target.getUrl(), user, pass);
        }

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
