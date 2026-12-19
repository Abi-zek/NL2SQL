package com.nl2sql.metadata.model;

import java.util.List;

public record PrimaryKeyMetadata(
        String constraintName,
        List<String> columnNames
) {
}
