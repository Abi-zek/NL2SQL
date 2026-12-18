package com.nl2sql.metadata.persistence;

import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.normalization.MetadataNormalizer;
import jakarta.annotation.PostConstruct;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

import java.sql.Timestamp;
import java.util.Optional;

@Repository
public class MetadataRepository {

    private final JdbcTemplate jdbcTemplate;
    private final MetadataNormalizer normalizer;

    public MetadataRepository(JdbcTemplate jdbcTemplate, MetadataNormalizer normalizer) {
        this.jdbcTemplate = jdbcTemplate;
        this.normalizer = normalizer;
    }

    @PostConstruct
    public void initSchema() {
        jdbcTemplate.execute("""
                CREATE TABLE IF NOT EXISTS metadata_snapshots (
                    id BIGSERIAL PRIMARY KEY,
                    database_type VARCHAR(50) NOT NULL,
                    catalog_name VARCHAR(255),
                    extracted_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    metadata_json JSONB NOT NULL
                )
                """);
    }

    public Long save(DatabaseMetadata metadata) {
        String json = normalizer.toJson(metadata);
        return jdbcTemplate.queryForObject(
                """
                INSERT INTO metadata_snapshots (database_type, catalog_name, extracted_at, metadata_json)
                VALUES (?, ?, ?, ?::jsonb)
                RETURNING id
                """,
                Long.class,
                metadata.databaseType(),
                metadata.catalog(),
                Timestamp.from(metadata.extractedAt()),
                json
        );
    }

    public Optional<DatabaseMetadata> findLatest() {
        return findLatestSnapshot().map(SnapshotRecord::metadata);
    }

    public Optional<SnapshotRecord> findLatestSnapshot() {
        var results = jdbcTemplate.query(
                """
                SELECT id, database_type, catalog_name, extracted_at, metadata_json::text
                FROM metadata_snapshots
                ORDER BY extracted_at DESC, id DESC
                LIMIT 1
                """,
                (rs, rowNum) -> new SnapshotRecord(
                        rs.getLong("id"),
                        rs.getString("database_type"),
                        rs.getString("catalog_name"),
                        rs.getTimestamp("extracted_at").toInstant(),
                        normalizer.fromJson(rs.getString(5))
                )
        );
        return results.stream().findFirst();
    }

    public Optional<SnapshotRecord> findSnapshotById(Long snapshotId) {
        var results = jdbcTemplate.query(
                """
                SELECT id, database_type, catalog_name, extracted_at, metadata_json::text
                FROM metadata_snapshots
                WHERE id = ?
                """,
                (rs, rowNum) -> new SnapshotRecord(
                        rs.getLong("id"),
                        rs.getString("database_type"),
                        rs.getString("catalog_name"),
                        rs.getTimestamp("extracted_at").toInstant(),
                        normalizer.fromJson(rs.getString(5))
                ),
                snapshotId
        );
        return results.stream().findFirst();
    }

    public record SnapshotRecord(
            Long id,
            String databaseType,
            String catalogName,
            java.time.Instant extractedAt,
            DatabaseMetadata metadata
    ) {
    }
}
