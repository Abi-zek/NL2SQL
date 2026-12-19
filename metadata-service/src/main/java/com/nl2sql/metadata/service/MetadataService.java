package com.nl2sql.metadata.service;

import com.nl2sql.metadata.connection.JdbcConnectionManager;
import com.nl2sql.metadata.extraction.JdbcMetadataExtractor;
import com.nl2sql.metadata.model.DatabaseMetadata;
import com.nl2sql.metadata.model.TableMetadata;
import com.nl2sql.metadata.model.TableRelationship;
import com.nl2sql.metadata.normalization.MetadataNormalizer;
import com.nl2sql.metadata.persistence.MetadataRepository;
import org.springframework.stereotype.Service;

import java.sql.SQLException;
import java.util.Map;
import java.util.NoSuchElementException;

@Service
public class MetadataService {

    private final JdbcConnectionManager connectionManager;
    private final JdbcMetadataExtractor extractor;
    private final MetadataRepository repository;
    private final MetadataNormalizer normalizer;

    public MetadataService(
            JdbcConnectionManager connectionManager,
            JdbcMetadataExtractor extractor,
            MetadataRepository repository,
            MetadataNormalizer normalizer
    ) {
        this.connectionManager = connectionManager;
        this.extractor = extractor;
        this.repository = repository;
        this.normalizer = normalizer;
    }

    public Map<String, Object> testConnection() throws SQLException {
        return connectionManager.testConnection();
    }

    public DatabaseMetadata extractAndPersist() throws SQLException {
        DatabaseMetadata metadata = extractor.extract();
        repository.save(metadata);
        return metadata;
    }

    public DatabaseMetadata getLatestMetadata() {
        return repository.findLatest()
                .orElseThrow(() -> new NoSuchElementException("No metadata snapshots found. Trigger extraction first."));
    }

    public TableRelationship getTableRelationships(String tableName) {
        DatabaseMetadata latest = getLatestMetadata();
        TableMetadata table = latest.tables().stream()
                .filter(t -> t.name().equalsIgnoreCase(tableName))
                .findFirst()
                .orElseThrow(() -> new NoSuchElementException("Table not found in latest metadata: " + tableName));

        return new TableRelationship(
                table.name(),
                table.importedKeys(),
                table.exportedKeys()
        );
    }

    public String exportLatestJson() {
        return normalizer.toPrettyJson(getLatestMetadata());
    }
}
