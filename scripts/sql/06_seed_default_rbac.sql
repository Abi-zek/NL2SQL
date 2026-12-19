-- Idempotent seed for default RBAC roles, users, and Bankcorp connection in nl2sql_app.
-- Safe to run multiple times; preserves existing rows.

INSERT INTO app_roles (role_name, description, max_rows, can_execute, policy_json)
VALUES
    (
        'analyst',
        'Standard banking analyst with PII column restrictions',
        1000,
        TRUE,
        '{"allowed_connections":["conn-bankcorp","conn-pg-banking"],"allowed_schemas":["public"],"allowed_tables":["*"],"denied_tables":[],"denied_columns":["public.customers.email","public.customers.phone"]}'::jsonb
    ),
    (
        'admin',
        'Platform administrator',
        5000,
        TRUE,
        '{"allowed_connections":["*"],"allowed_schemas":["*"],"allowed_tables":["*"],"denied_tables":[],"denied_columns":[]}'::jsonb
    )
ON CONFLICT (role_name) DO UPDATE SET
    max_rows = EXCLUDED.max_rows,
    can_execute = EXCLUDED.can_execute,
    policy_json = EXCLUDED.policy_json;

INSERT INTO app_users (user_id, username, display_name, mfa_enabled, is_active)
VALUES
    ('analyst_1', 'analyst_1', 'Default Analyst', TRUE, TRUE),
    ('admin_1', 'admin_1', 'Default Admin', TRUE, TRUE)
ON CONFLICT (user_id) DO UPDATE SET
    is_active = TRUE;

INSERT INTO app_user_roles (user_id, role_name)
VALUES
    ('analyst_1', 'analyst'),
    ('admin_1', 'admin')
ON CONFLICT (user_id, role_name) DO NOTHING;

INSERT INTO app_db_connections (connection_id, display_name, dialect, jdbc_url, secret_ref, schema_pattern, is_read_only_enforced, is_active)
VALUES
    ('conn-bankcorp', 'Bankcorp PostgreSQL', 'postgresql', 'jdbc:postgresql://localhost:5432/bankcorp', 'env:TARGET_DB_PASSWORD', 'public', TRUE, TRUE)
ON CONFLICT (connection_id) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    dialect = EXCLUDED.dialect,
    jdbc_url = EXCLUDED.jdbc_url,
    is_read_only_enforced = TRUE,
    is_active = TRUE;
