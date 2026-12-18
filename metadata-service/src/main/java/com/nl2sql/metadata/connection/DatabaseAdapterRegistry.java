package com.nl2sql.metadata.connection;

import org.springframework.stereotype.Component;

import java.util.List;
import java.util.Map;
import java.util.function.Function;
import java.util.stream.Collectors;

@Component
public class DatabaseAdapterRegistry {

    private final Map<String, DatabaseAdapter> adapters;

    public DatabaseAdapterRegistry(List<DatabaseAdapter> adapterList) {
        this.adapters = adapterList.stream()
                .collect(Collectors.toMap(
                        adapter -> adapter.getDatabaseType().toLowerCase(),
                        Function.identity()
                ));
    }

    public DatabaseAdapter getAdapter(String databaseType) {
        String key = (databaseType == null || databaseType.isBlank()) ? "postgresql" : databaseType.toLowerCase();
        DatabaseAdapter adapter = adapters.get(key);
        if (adapter == null) {
            throw new IllegalArgumentException("Unsupported database type: " + databaseType);
        }
        return adapter;
    }
}
