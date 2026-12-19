package com.nl2sql.metadata.graph.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "nl2sql.neo4j")
public record Neo4jProperties(
        String uri,
        String username,
        String password
) {
}
