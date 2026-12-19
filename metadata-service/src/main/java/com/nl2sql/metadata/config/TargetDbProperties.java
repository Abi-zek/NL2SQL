package com.nl2sql.metadata.config;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties(prefix = "nl2sql.target-db")
public record TargetDbProperties(
        String type,
        String url,
        String username,
        String password,
        String catalog,
        String schemaPattern
) {
}
