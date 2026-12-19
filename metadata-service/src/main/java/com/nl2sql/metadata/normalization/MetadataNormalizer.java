package com.nl2sql.metadata.normalization;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.nl2sql.metadata.model.DatabaseMetadata;
import org.springframework.stereotype.Component;

@Component
public class MetadataNormalizer {

    private final ObjectMapper objectMapper;

    public MetadataNormalizer(ObjectMapper objectMapper) {
        this.objectMapper = objectMapper;
    }

    public String toJson(DatabaseMetadata metadata) {
        try {
            return objectMapper.writeValueAsString(metadata);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Failed to serialize DatabaseMetadata to JSON", e);
        }
    }

    public String toPrettyJson(DatabaseMetadata metadata) {
        try {
            return objectMapper.writerWithDefaultPrettyPrinter().writeValueAsString(metadata);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Failed to serialize DatabaseMetadata to pretty JSON", e);
        }
    }

    public DatabaseMetadata fromJson(String json) {
        try {
            return objectMapper.readValue(json, DatabaseMetadata.class);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("Failed to deserialize DatabaseMetadata from JSON", e);
        }
    }
}
