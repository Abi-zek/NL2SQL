package com.nl2sql.metadata.model;

import java.util.List;

public record IndexMetadata(
        String indexName,
        boolean unique,
        List<String> columnNames
) {
}
