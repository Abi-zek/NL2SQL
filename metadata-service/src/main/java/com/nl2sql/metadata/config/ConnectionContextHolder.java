package com.nl2sql.metadata.config;

public final class ConnectionContextHolder {

    public static final String DEFAULT_CONNECTION_ID = "conn-bankcorp";
    private static final ThreadLocal<String> CONTEXT = new ThreadLocal<>();

    private ConnectionContextHolder() {
    }

    public static void setConnectionId(String connectionId) {
        if (connectionId == null || connectionId.isBlank()) {
            CONTEXT.remove();
        } else {
            CONTEXT.set(connectionId.trim());
        }
    }

    public static String getConnectionId() {
        String id = CONTEXT.get();
        return (id == null || id.isBlank()) ? DEFAULT_CONNECTION_ID : id;
    }

    public static void clear() {
        CONTEXT.remove();
    }
}
