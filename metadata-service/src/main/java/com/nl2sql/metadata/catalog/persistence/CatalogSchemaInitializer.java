package com.nl2sql.metadata.catalog.persistence;

import jakarta.annotation.PostConstruct;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

@Component
public class CatalogSchemaInitializer {

    private final JdbcTemplate jdbcTemplate;

    public CatalogSchemaInitializer(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @PostConstruct
    public void initSchema() {
        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_ingestion_history (
                    id BIGSERIAL PRIMARY KEY,
                    snapshot_id BIGINT NOT NULL REFERENCES metadata_snapshots(id),
                    database_type VARCHAR(50) NOT NULL,
                    catalog_name VARCHAR(255) NOT NULL,
                    status VARCHAR(20) NOT NULL,
                    drift_summary JSONB,
                    error_message TEXT,
                    ingested_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_databases (
                    id BIGSERIAL PRIMARY KEY,
                    database_type VARCHAR(50) NOT NULL,
                    catalog_name VARCHAR(255) NOT NULL,
                    product_name VARCHAR(255),
                    product_version VARCHAR(255),
                    last_snapshot_id BIGINT REFERENCES metadata_snapshots(id),
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    UNIQUE (database_type, catalog_name)
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_schemas (
                    id BIGSERIAL PRIMARY KEY,
                    database_id BIGINT NOT NULL REFERENCES catalog_databases(id) ON DELETE CASCADE,
                    schema_name VARCHAR(255) NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    UNIQUE (database_id, schema_name)
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_tables (
                    id BIGSERIAL PRIMARY KEY,
                    schema_id BIGINT NOT NULL REFERENCES catalog_schemas(id) ON DELETE CASCADE,
                    table_name VARCHAR(255) NOT NULL,
                    table_type VARCHAR(50) NOT NULL,
                    remarks TEXT,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    UNIQUE (schema_id, table_name)
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_columns (
                    id BIGSERIAL PRIMARY KEY,
                    table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    column_name VARCHAR(255) NOT NULL,
                    data_type INT NOT NULL,
                    type_name VARCHAR(255) NOT NULL,
                    column_size INT,
                    decimal_digits INT,
                    nullable BOOLEAN NOT NULL,
                    default_value TEXT,
                    ordinal_position INT NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    UNIQUE (table_id, column_name)
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_primary_keys (
                    id BIGSERIAL PRIMARY KEY,
                    table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    constraint_name VARCHAR(255),
                    column_name VARCHAR(255) NOT NULL,
                    key_seq SMALLINT NOT NULL,
                    UNIQUE (table_id, column_name)
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_foreign_keys (
                    id BIGSERIAL PRIMARY KEY,
                    source_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    constraint_name VARCHAR(255),
                    source_column VARCHAR(255) NOT NULL,
                    target_schema VARCHAR(255),
                    target_table VARCHAR(255) NOT NULL,
                    target_column VARCHAR(255) NOT NULL,
                    key_seq SMALLINT NOT NULL,
                    update_rule SMALLINT NOT NULL,
                    delete_rule SMALLINT NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_indexes (
                    id BIGSERIAL PRIMARY KEY,
                    table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    index_name VARCHAR(255) NOT NULL,
                    is_unique BOOLEAN NOT NULL,
                    column_name VARCHAR(255) NOT NULL,
                    ordinal_position INT NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_constraints (
                    id BIGSERIAL PRIMARY KEY,
                    table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    constraint_name VARCHAR(255),
                    constraint_type VARCHAR(50) NOT NULL,
                    columns_json JSONB NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS catalog_relationships (
                    id BIGSERIAL PRIMARY KEY,
                    source_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    target_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    constraint_name VARCHAR(255),
                    source_column VARCHAR(255) NOT NULL,
                    target_column VARCHAR(255) NOT NULL,
                    key_seq SMALLINT NOT NULL
                )
                """);
    }
}
