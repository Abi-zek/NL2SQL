package com.nl2sql.metadata.semantic.persistence;

import jakarta.annotation.PostConstruct;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

@Component
public class SemanticSchemaInitializer {

    private final JdbcTemplate jdbcTemplate;

    public SemanticSchemaInitializer(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    @PostConstruct
    public void initSchema() {
        jdbcTemplate.execute("CREATE EXTENSION IF NOT EXISTS vector");

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_table_metadata (
                    id BIGSERIAL PRIMARY KEY,
                    catalog_table_id BIGINT NOT NULL UNIQUE REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    business_name VARCHAR(255) NOT NULL,
                    business_description TEXT NOT NULL,
                    domain VARCHAR(100),
                    synonyms TEXT[] NOT NULL DEFAULT '{}',
                    approval_status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                    owner VARCHAR(255) NOT NULL,
                    version INT NOT NULL DEFAULT 1,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_column_metadata (
                    id BIGSERIAL PRIMARY KEY,
                    catalog_column_id BIGINT NOT NULL UNIQUE REFERENCES catalog_columns(id) ON DELETE CASCADE,
                    business_name VARCHAR(255) NOT NULL,
                    business_description TEXT NOT NULL,
                    semantic_role VARCHAR(50),
                    synonyms TEXT[] NOT NULL DEFAULT '{}',
                    approval_status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                    owner VARCHAR(255) NOT NULL,
                    version INT NOT NULL DEFAULT 1,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_terms (
                    id BIGSERIAL PRIMARY KEY,
                    term_name VARCHAR(255) NOT NULL UNIQUE,
                    definition TEXT NOT NULL,
                    synonyms TEXT[] NOT NULL DEFAULT '{}',
                    catalog_table_id BIGINT REFERENCES catalog_tables(id) ON DELETE SET NULL,
                    catalog_column_id BIGINT REFERENCES catalog_columns(id) ON DELETE SET NULL,
                    approval_status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                    owner VARCHAR(255) NOT NULL,
                    version INT NOT NULL DEFAULT 1,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_metrics (
                    id BIGSERIAL PRIMARY KEY,
                    metric_name VARCHAR(255) NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    calculation_formula TEXT NOT NULL,
                    unit VARCHAR(50),
                    synonyms TEXT[] NOT NULL DEFAULT '{}',
                    base_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    approval_status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                    owner VARCHAR(255) NOT NULL,
                    version INT NOT NULL DEFAULT 1,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_approved_joins (
                    id BIGSERIAL PRIMARY KEY,
                    join_name VARCHAR(255) NOT NULL UNIQUE,
                    source_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    target_table_id BIGINT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    source_column_ids BIGINT[] NOT NULL,
                    target_column_ids BIGINT[] NOT NULL,
                    join_type VARCHAR(30) NOT NULL,
                    business_purpose TEXT NOT NULL,
                    approval_status VARCHAR(20) NOT NULL DEFAULT 'DRAFT',
                    owner VARCHAR(255) NOT NULL,
                    version INT NOT NULL DEFAULT 1,
                    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_version_history (
                    id BIGSERIAL PRIMARY KEY,
                    entity_type VARCHAR(30) NOT NULL,
                    entity_id BIGINT NOT NULL,
                    version INT NOT NULL,
                    action VARCHAR(30) NOT NULL,
                    previous_status VARCHAR(20),
                    new_status VARCHAR(20) NOT NULL,
                    snapshot_json JSONB NOT NULL,
                    changed_by VARCHAR(255) NOT NULL,
                    change_notes TEXT,
                    changed_at TIMESTAMP WITH TIME ZONE NOT NULL
                )
                """);

        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS semantic_embeddings (
                    id BIGSERIAL PRIMARY KEY,
                    entity_type VARCHAR(30) NOT NULL,
                    entity_id BIGINT NOT NULL,
                    entity_version INT NOT NULL,
                    catalog_table_id BIGINT REFERENCES catalog_tables(id) ON DELETE CASCADE,
                    catalog_column_id BIGINT REFERENCES catalog_columns(id) ON DELETE CASCADE,
                    content_text TEXT NOT NULL,
                    embedding vector(384) NOT NULL,
                    model_name VARCHAR(100) NOT NULL,
                    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    UNIQUE (entity_type, entity_id)
                )
                """);

        jdbcTemplate.execute("""
                CREATE INDEX IF NOT EXISTS idx_semantic_embeddings_hnsw
                ON semantic_embeddings USING hnsw (embedding vector_cosine_ops)
                """);
    }
}
