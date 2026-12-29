package com.nl2sql.metadata.config;

import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.jdbc.DataSourceProperties;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.jdbc.DataSourceBuilder;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Primary;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.lookup.AbstractRoutingDataSource;
import org.springframework.transaction.PlatformTransactionManager;

import javax.sql.DataSource;
import java.util.HashMap;
import java.util.Map;

@Configuration
public class DatabaseConfig {

    @Bean
    @Primary
    @ConfigurationProperties("spring.datasource")
    public DataSourceProperties catalogDataSourceProperties() {
        return new DataSourceProperties();
    }

    @Bean(name = "catalogDataSource")
    @Primary
    public DataSource catalogDataSource(
            @Qualifier("catalogDataSourceProperties") DataSourceProperties defaultProps,
            MultiConnectionProperties multiConnProps
    ) {
        DataSource defaultDs = defaultProps.initializeDataSourceBuilder().build();
        Map<Object, Object> targets = new HashMap<>();
        targets.put(ConnectionContextHolder.DEFAULT_CONNECTION_ID, defaultDs);

        for (var entry : multiConnProps.getConnections().entrySet()) {
            var db = entry.getValue().getCatalogDb();
            if (db != null && db.getUrl() != null && !db.getUrl().isBlank()) {
                targets.put(entry.getKey(), buildDataSource(db, defaultProps));
            }
        }
        return routingDataSource(defaultDs, targets);
    }

    @Bean(name = "jdbcTemplate")
    @Primary
    public JdbcTemplate jdbcTemplate(@Qualifier("catalogDataSource") DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean(name = "transactionManager")
    @Primary
    public PlatformTransactionManager transactionManager(
            @Qualifier("catalogDataSource") DataSource dataSource
    ) {
        return new DataSourceTransactionManager(dataSource);
    }

    @Bean
    @ConfigurationProperties("nl2sql.semantic-db")
    public DataSourceProperties semanticDataSourceProperties() {
        return new DataSourceProperties();
    }

    @Bean(name = "semanticDataSource")
    public DataSource semanticDataSource(
            @Qualifier("semanticDataSourceProperties") DataSourceProperties defaultProps,
            MultiConnectionProperties multiConnProps,
            @Qualifier("catalogDataSourceProperties") DataSourceProperties fallbackCreds
    ) {
        DataSource defaultDs = defaultProps.initializeDataSourceBuilder().build();
        Map<Object, Object> targets = new HashMap<>();
        targets.put(ConnectionContextHolder.DEFAULT_CONNECTION_ID, defaultDs);

        for (var entry : multiConnProps.getConnections().entrySet()) {
            var db = entry.getValue().getSemanticDb();
            if (db != null && db.getUrl() != null && !db.getUrl().isBlank()) {
                DataSourceProperties creds = (defaultProps.getUsername() != null && !defaultProps.getUsername().isBlank())
                        ? defaultProps
                        : fallbackCreds;
                targets.put(entry.getKey(), buildDataSource(db, creds));
            }
        }
        return routingDataSource(defaultDs, targets);
    }

    @Bean(name = "semanticJdbcTemplate")
    public JdbcTemplate semanticJdbcTemplate(@Qualifier("semanticDataSource") DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean(name = "semanticTransactionManager")
    public PlatformTransactionManager semanticTransactionManager(
            @Qualifier("semanticDataSource") DataSource dataSource
    ) {
        return new DataSourceTransactionManager(dataSource);
    }

    private static DataSource buildDataSource(MultiConnectionProperties.DbConfig db, DataSourceProperties fallback) {
        String username = (db.getUsername() != null && !db.getUsername().isBlank())
                ? db.getUsername()
                : fallback.getUsername();
        String password = (db.getPassword() != null && !db.getPassword().isBlank())
                ? db.getPassword()
                : fallback.getPassword();
        return DataSourceBuilder.create()
                .url(db.getUrl())
                .username(username)
                .password(password)
                .driverClassName("org.postgresql.Driver")
                .build();
    }

    private static AbstractRoutingDataSource routingDataSource(DataSource defaultDs, Map<Object, Object> targets) {
        AbstractRoutingDataSource routing = new AbstractRoutingDataSource() {
            @Override
            protected Object determineCurrentLookupKey() {
                return ConnectionContextHolder.getConnectionId();
            }
        };
        routing.setDefaultTargetDataSource(defaultDs);
        routing.setTargetDataSources(targets);
        routing.afterPropertiesSet();
        return routing;
    }
}
