-- Enterprise security, approval, audit, and few-shot schema for nl2sql_app ONLY.
-- Do NOT execute against bankcorp.

CREATE TABLE IF NOT EXISTS app_roles (
    role_name VARCHAR(64) PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    max_rows INTEGER NOT NULL DEFAULT 1000,
    can_execute BOOLEAN NOT NULL DEFAULT TRUE,
    policy_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS app_users (
    user_id VARCHAR(128) PRIMARY KEY,
    username VARCHAR(128) NOT NULL UNIQUE,
    display_name VARCHAR(255) NOT NULL DEFAULT '',
    sso_subject VARCHAR(255) UNIQUE,
    mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS app_user_roles (
    user_id VARCHAR(128) NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
    role_name VARCHAR(64) NOT NULL REFERENCES app_roles(role_name) ON DELETE CASCADE,
    PRIMARY KEY (user_id, role_name)
);

CREATE TABLE IF NOT EXISTS app_db_connections (
    connection_id VARCHAR(128) PRIMARY KEY,
    display_name VARCHAR(255) NOT NULL,
    dialect VARCHAR(32) NOT NULL,
    jdbc_url TEXT NOT NULL,
    secret_ref VARCHAR(255) NOT NULL,
    schema_pattern VARCHAR(128) NOT NULL DEFAULT 'public',
    is_read_only_enforced BOOLEAN NOT NULL DEFAULT TRUE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS query_versions (
    query_version_id UUID PRIMARY KEY,
    user_id VARCHAR(128) NOT NULL REFERENCES app_users(user_id),
    session_id VARCHAR(255) NOT NULL,
    connection_id VARCHAR(128) NOT NULL REFERENCES app_db_connections(connection_id),
    metadata_version VARCHAR(128) NOT NULL,
    dialect VARCHAR(32) NOT NULL,
    question TEXT NOT NULL,
    sql_text TEXT NOT NULL,
    parameters_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    sql_sha256 CHAR(64) NOT NULL,
    max_rows INTEGER NOT NULL DEFAULT 1000,
    explanation_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id UUID PRIMARY KEY,
    query_version_id UUID NOT NULL REFERENCES query_versions(query_version_id) ON DELETE CASCADE,
    sql_sha256 CHAR(64) NOT NULL,
    approved_by VARCHAR(128) NOT NULL REFERENCES app_users(user_id),
    session_id VARCHAR(255) NOT NULL,
    connection_id VARCHAR(128) NOT NULL,
    metadata_version VARCHAR(128) NOT NULL,
    state VARCHAR(24) NOT NULL CHECK (state IN ('ACTIVE','CONSUMED','INVALIDATED','REJECTED','EXPIRED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    invalidation_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_approvals_lookup
    ON approvals (approval_id, state, expires_at);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id BIGSERIAL PRIMARY KEY,
    event_type VARCHAR(32) NOT NULL,
    user_id VARCHAR(128),
    session_id VARCHAR(255),
    connection_id VARCHAR(128),
    query_version_id UUID,
    approval_id UUID,
    outcome VARCHAR(32) NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_events_user_time
    ON audit_events (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS few_shot_examples (
    example_id VARCHAR(128) PRIMARY KEY,
    connection_id VARCHAR(128) NOT NULL REFERENCES app_db_connections(connection_id),
    dialect VARCHAR(32) NOT NULL,
    question TEXT NOT NULL,
    sql_text TEXT NOT NULL,
    tables_used TEXT[] NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    is_approved BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Reference atomic single-use consumption SQL executed by ApprovalService:
-- UPDATE approvals
-- SET state = 'CONSUMED', used_at = NOW()
-- WHERE approval_id = $1
--   AND state = 'ACTIVE'
--   AND expires_at > NOW()
--   AND sql_sha256 = $2
--   AND approved_by = $3
--   AND session_id = $4
--   AND connection_id = $5
--   AND metadata_version = $6
-- RETURNING *;
