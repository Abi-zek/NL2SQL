package com.nl2sql.metadata.connection;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;

/**
 * Abstraction for database-specific metadata discovery behavior.
 * Implementations can handle dialect-specific schema filtering, table types,
 * and catalog resolution for PostgreSQL, SQL Server, Oracle, Redshift, etc.
 */
public interface DatabaseAdapter {

    String getDatabaseType();

    List<String> getSupportedTableTypes();

    boolean isSystemSchema(String schemaName);

    String resolveCatalog(Connection connection, String configuredCatalog) throws SQLException;

    String resolveSchemaPattern(String configuredSchemaPattern);
}
