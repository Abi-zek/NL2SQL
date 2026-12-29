package com.nl2sql.metadata.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.util.LinkedHashMap;
import java.util.Map;

@ConfigurationProperties(prefix = "nl2sql")
public class MultiConnectionProperties {

    private Map<String, ConnectionEntry> connections = new LinkedHashMap<>();

    public Map<String, ConnectionEntry> getConnections() {
        return connections;
    }

    public void setConnections(Map<String, ConnectionEntry> connections) {
        this.connections = connections != null ? connections : new LinkedHashMap<>();
    }

    public static class ConnectionEntry {
        private DbConfig targetDb = new DbConfig();
        private DbConfig catalogDb = new DbConfig();
        private DbConfig semanticDb = new DbConfig();

        public DbConfig getTargetDb() {
            return targetDb;
        }

        public void setTargetDb(DbConfig targetDb) {
            this.targetDb = targetDb;
        }

        public DbConfig getCatalogDb() {
            return catalogDb;
        }

        public void setCatalogDb(DbConfig catalogDb) {
            this.catalogDb = catalogDb;
        }

        public DbConfig getSemanticDb() {
            return semanticDb;
        }

        public void setSemanticDb(DbConfig semanticDb) {
            this.semanticDb = semanticDb;
        }
    }

    public static class DbConfig {
        private String url;
        private String username;
        private String password;
        private String schemaPattern = "public";

        public String getUrl() {
            return url;
        }

        public void setUrl(String url) {
            this.url = url;
        }

        public String getUsername() {
            return username;
        }

        public void setUsername(String username) {
            this.username = username;
        }

        public String getPassword() {
            return password;
        }

        public void setPassword(String password) {
            this.password = password;
        }

        public String getSchemaPattern() {
            return schemaPattern;
        }

        public void setSchemaPattern(String schemaPattern) {
            this.schemaPattern = schemaPattern;
        }
    }
}
