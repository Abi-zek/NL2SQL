package com.nl2sql.metadata.connection;

import org.springframework.stereotype.Component;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;
import java.util.Set;

@Component
public class PostgresDatabaseAdapter implements DatabaseAdapter {

    private static final Set<String> SYSTEM_SCHEMAS = Set.of(
            "pg_catalog",
            "information_schema",
            "pg_toast"
    );

    @Override
    public String getDatabaseType() {
        return "postgresql";
    }

    @Override
    public List<String> getSupportedTableTypes() {
        return List.of("TABLE", "VIEW");
    }

    @Override
    public boolean isSystemSchema(String schemaName) {
        if (schemaName == null) {
            return false;
        }
        String lower = schemaName.toLowerCase();
        return SYSTEM_SCHEMAS.contains(lower) || lower.startsWith("pg_temp_") || lower.startsWith("pg_toast_temp_");
    }

    @Override
    public String resolveCatalog(Connection connection, String configuredCatalog) throws SQLException {
        if (configuredCatalog != null && !configuredCatalog.isBlank()) {
            return configuredCatalog;
        }
        return connection.getCatalog();
    }

    @Override
    public String resolveSchemaPattern(String configuredSchemaPattern) {
        if (configuredSchemaPattern != null && !configuredSchemaPattern.isBlank()) {
            return configuredSchemaPattern;
        }
        return null;
    }
}
