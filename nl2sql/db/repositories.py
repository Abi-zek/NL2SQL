"""PostgreSQL persistence repositories for RBAC, query versions, approvals, and audit events in nl2sql_app."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any
import uuid

from nl2sql.approval.service import (
    ApprovalError,
    ApprovalRecord,
    ApprovalState,
    QueryVersion,
)
from nl2sql.contracts.pipeline import SQLParameter
from nl2sql.contracts.upstream import Dialect
from nl2sql.security.audit import AuditEvent, AuditEventType, _redact
from nl2sql.security.rbac import RBACPolicyEngine, RolePolicy


def _connect(dsn: str):
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL persistence requires `psycopg[binary]`. Install with `pip install .[pgvector]`."
        ) from exc
    return psycopg.connect(dsn)


class PostgresRBACRepository:
    """Loads and persists RBAC roles, user assignments, and DB connections in nl2sql_app."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresRBACRepository requires a non-empty DSN.")
        self._dsn = dsn

    def ensure_user_and_role(
        self,
        *,
        user_id: str,
        username: str,
        role: RolePolicy,
        mfa_enabled: bool = True,
    ) -> None:
        policy_json = json.dumps(
            {
                "allowed_connections": sorted(role.allowed_connections),
                "allowed_schemas": sorted(role.allowed_schemas),
                "allowed_tables": sorted(role.allowed_tables),
                "denied_schemas": sorted(role.denied_schemas),
                "denied_tables": sorted(role.denied_tables),
                "denied_columns": sorted(role.denied_columns),
            }
        )
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_roles (role_name, max_rows, can_execute, policy_json)
                    VALUES (%s, %s, %s, %s::jsonb)
                    ON CONFLICT (role_name) DO UPDATE SET
                        max_rows = EXCLUDED.max_rows,
                        can_execute = EXCLUDED.can_execute,
                        policy_json = EXCLUDED.policy_json;
                    """,
                    (role.role_name, role.max_rows, role.can_execute, policy_json),
                )
                cur.execute(
                    """
                    INSERT INTO app_users (user_id, username, display_name, mfa_enabled, is_active)
                    VALUES (%s, %s, %s, %s, TRUE)
                    ON CONFLICT (user_id) DO UPDATE SET
                        username = EXCLUDED.username,
                        mfa_enabled = EXCLUDED.mfa_enabled,
                        is_active = TRUE;
                    """,
                    (user_id, username, username, mfa_enabled),
                )
                cur.execute(
                    """
                    INSERT INTO app_user_roles (user_id, role_name)
                    VALUES (%s, %s)
                    ON CONFLICT (user_id, role_name) DO NOTHING;
                    """,
                    (user_id, role.role_name),
                )
            conn.commit()

    def ensure_connection(
        self,
        *,
        connection_id: str,
        display_name: str,
        dialect: Dialect,
        jdbc_url: str,
        secret_ref: str = "env:TARGET_DB_PASSWORD",
    ) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_db_connections
                        (connection_id, display_name, dialect, jdbc_url, secret_ref, is_read_only_enforced, is_active)
                    VALUES (%s, %s, %s, %s, %s, TRUE, TRUE)
                    ON CONFLICT (connection_id) DO UPDATE SET
                        display_name = EXCLUDED.display_name,
                        dialect = EXCLUDED.dialect,
                        jdbc_url = EXCLUDED.jdbc_url,
                        secret_ref = EXCLUDED.secret_ref,
                        is_read_only_enforced = TRUE,
                        is_active = TRUE;
                    """,
                    (connection_id, display_name, dialect.value, jdbc_url, secret_ref),
                )
            conn.commit()

    def load_policy_engine(self) -> RBACPolicyEngine:
        engine = RBACPolicyEngine()
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT role_name, max_rows, can_execute, policy_json FROM app_roles;"
                )
                for role_name, max_rows, can_execute, policy_json in cur.fetchall():
                    p = policy_json if isinstance(policy_json, dict) else json.loads(policy_json or "{}")
                    engine.register_policy(
                        RolePolicy(
                            role_name=role_name,
                            max_rows=int(max_rows),
                            can_execute=bool(can_execute),
                            allowed_connections=set(p.get("allowed_connections") or []),
                            allowed_schemas=set(p.get("allowed_schemas") or []),
                            allowed_tables=set(p.get("allowed_tables") or []),
                            denied_schemas=set(p.get("denied_schemas") or []),
                            denied_tables=set(p.get("denied_tables") or []),
                            denied_columns=set(p.get("denied_columns") or []),
                        )
                    )
        return engine

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.user_id, u.username, u.is_active, u.mfa_enabled,
                           COALESCE(
                               array_agg(ur.role_name)
                               FILTER (WHERE ur.role_name IS NOT NULL), '{}'
                           )
                    FROM app_users u
                    LEFT JOIN app_user_roles ur ON ur.user_id = u.user_id
                    WHERE u.user_id = %s
                    GROUP BY u.user_id;
                    """,
                    (user_id,),
                )
                row = cur.fetchone()

        if row is None:
            return None

        return {
            "user_id": row[0],
            "username": row[1],
            "is_active": bool(row[2]),
            "mfa_enabled": bool(row[3]),
            "roles": list(row[4] or []),
        }

    def get_user_roles(self, user_id: str) -> list[str]:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT ur.role_name
                    FROM app_user_roles ur
                    JOIN app_users u ON u.user_id = ur.user_id
                    WHERE ur.user_id = %s AND u.is_active = TRUE;
                    """,
                    (user_id,),
                )
                return [row[0] for row in cur.fetchall()]

    def get_user_by_sso_subject(self, subject: str) -> dict[str, Any] | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.user_id, u.username, u.display_name, u.is_active, u.mfa_enabled,
                           COALESCE(array_agg(ur.role_name) FILTER (WHERE ur.role_name IS NOT NULL), '{}')
                    FROM app_users u
                    LEFT JOIN app_user_roles ur ON ur.user_id = u.user_id
                    WHERE u.sso_subject = %s
                    GROUP BY u.user_id;
                    """,
                    (subject,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        return {
            "user_id": row[0],
            "username": row[1],
            "display_name": row[2],
            "is_active": bool(row[3]),
            "mfa_enabled": bool(row[4]),
            "roles": list(row[5] or []),
        }

    def list_users(self) -> list[dict[str, Any]]:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT u.user_id, u.username, u.display_name, u.sso_subject,
                           u.mfa_enabled, u.is_active, u.created_at,
                           COALESCE(array_agg(ur.role_name) FILTER (WHERE ur.role_name IS NOT NULL), '{}')
                    FROM app_users u
                    LEFT JOIN app_user_roles ur ON ur.user_id = u.user_id
                    GROUP BY u.user_id
                    ORDER BY u.username;
                    """
                )
                return [
                    {
                        "user_id": row[0],
                        "username": row[1],
                        "display_name": row[2],
                        "sso_subject": row[3],
                        "mfa_enabled": bool(row[4]),
                        "is_active": bool(row[5]),
                        "created_at": row[6],
                        "roles": list(row[7] or []),
                    }
                    for row in cur.fetchall()
                ]

    def create_user(
        self,
        *,
        user_id: str,
        username: str,
        display_name: str,
        sso_subject: str,
        role_names: list[str],
    ) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_users (user_id, username, display_name, sso_subject, mfa_enabled, is_active)
                    VALUES (%s, %s, %s, %s, TRUE, TRUE)
                    ON CONFLICT DO NOTHING
                    RETURNING user_id;
                    """,
                    (user_id, username, display_name, sso_subject),
                )
                if cur.fetchone() is None:
                    raise ValueError("User ID, username, or SSO subject already exists.")
                for role_name in sorted(set(role_names)):
                    cur.execute(
                        "INSERT INTO app_user_roles (user_id, role_name) VALUES (%s, %s);",
                        (user_id, role_name),
                    )

    def assign_user_roles(self, user_id: str, role_names: list[str]) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM app_users WHERE user_id = %s AND is_active = TRUE FOR UPDATE;",
                    (user_id,),
                )
                if cur.fetchone() is None:
                    return False
                cur.execute("DELETE FROM app_user_roles WHERE user_id = %s;", (user_id,))
                for role_name in sorted(set(role_names)):
                    cur.execute(
                        "INSERT INTO app_user_roles (user_id, role_name) VALUES (%s, %s);",
                        (user_id, role_name),
                    )
                cur.execute(
                    "UPDATE app_sessions SET revoked_at = NOW() WHERE user_id = %s AND revoked_at IS NULL;",
                    (user_id,),
                )
        return True

    def set_user_active(self, user_id: str, is_active: bool) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE app_users SET is_active = %s WHERE user_id = %s;",
                    (is_active, user_id),
                )
                if cur.rowcount == 0:
                    return False
                if not is_active:
                    cur.execute(
                        "UPDATE app_sessions SET revoked_at = NOW() WHERE user_id = %s AND revoked_at IS NULL;",
                        (user_id,),
                    )
        return True

    def list_roles(self) -> list[RolePolicy]:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT role_name, max_rows, can_execute, policy_json FROM app_roles ORDER BY role_name;"
                )
                roles = []
                for role_name, max_rows, can_execute, policy_json in cur.fetchall():
                    policy = policy_json if isinstance(policy_json, dict) else json.loads(policy_json or "{}")
                    roles.append(
                        RolePolicy(
                            role_name=role_name,
                            max_rows=int(max_rows),
                            can_execute=bool(can_execute),
                            allowed_connections=set(policy.get("allowed_connections") or []),
                            allowed_schemas=set(policy.get("allowed_schemas") or []),
                            allowed_tables=set(policy.get("allowed_tables") or []),
                            denied_schemas=set(policy.get("denied_schemas") or []),
                            denied_tables=set(policy.get("denied_tables") or []),
                            denied_columns=set(policy.get("denied_columns") or []),
                        )
                    )
                return roles

    def save_role(self, role: RolePolicy, description: str = "") -> None:
        policy_json = json.dumps(
            {
                "allowed_connections": sorted(role.allowed_connections),
                "allowed_schemas": sorted(role.allowed_schemas),
                "allowed_tables": sorted(role.allowed_tables),
                "denied_schemas": sorted(role.denied_schemas),
                "denied_tables": sorted(role.denied_tables),
                "denied_columns": sorted(role.denied_columns),
            }
        )
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_roles (role_name, description, max_rows, can_execute, policy_json)
                    VALUES (%s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (role_name) DO UPDATE SET
                        description = CASE
                            WHEN EXCLUDED.description = '' THEN app_roles.description
                            ELSE EXCLUDED.description
                        END,
                        max_rows = EXCLUDED.max_rows,
                        can_execute = EXCLUDED.can_execute,
                        policy_json = EXCLUDED.policy_json;
                    """,
                    (role.role_name, description, role.max_rows, role.can_execute, policy_json),
                )
                cur.execute(
                    """
                    UPDATE app_sessions SET revoked_at = NOW()
                    WHERE revoked_at IS NULL
                      AND user_id IN (
                          SELECT user_id FROM app_user_roles WHERE role_name = %s
                      );
                    """,
                    (role.role_name,),
                )

    def delete_role(self, role_name: str) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM app_roles r
                    WHERE r.role_name = %s
                      AND NOT EXISTS (
                          SELECT 1 FROM app_user_roles ur WHERE ur.role_name = r.role_name
                      );
                    """,
                    (role_name,),
                )
                return cur.rowcount == 1


class PostgresAuthRepository:
    """Persistent OIDC login state and revocable app sessions for the API process."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresAuthRepository requires a non-empty DSN.")
        self._dsn = dsn

    def create_session(
        self, *, session_id: str, user_id: str, expires_at: datetime
    ) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_sessions (session_id, user_id, expires_at)
                    VALUES (%s, %s, %s);
                    """,
                    (session_id, user_id, expires_at),
                )

    def is_session_active(self, session_id: str, user_id: str) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1
                    FROM app_sessions s
                    JOIN app_users u ON u.user_id = s.user_id
                    WHERE s.session_id = %s AND s.user_id = %s
                      AND s.revoked_at IS NULL AND s.expires_at > NOW()
                      AND u.is_active = TRUE;
                    """,
                    (session_id, user_id),
                )
                return cur.fetchone() is not None

    def get_session_expires_at(self, session_id: str, user_id: str) -> datetime | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT expires_at
                    FROM app_sessions
                    WHERE session_id = %s AND user_id = %s
                      AND revoked_at IS NULL AND expires_at > NOW();
                    """,
                    (session_id, user_id),
                )
                row = cur.fetchone()
                return row[0] if row else None

    def revoke_session(self, session_id: str, user_id: str) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE app_sessions SET revoked_at = NOW()
                    WHERE session_id = %s AND user_id = %s AND revoked_at IS NULL;
                    """,
                    (session_id, user_id),
                )
                return cur.rowcount == 1

    def create_oidc_state(
        self,
        *,
        state_hash: str,
        nonce: str,
        code_verifier: str,
        expires_at: datetime,
    ) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO oidc_login_states (state_hash, nonce, code_verifier, expires_at)
                    VALUES (%s, %s, %s, %s);
                    """,
                    (state_hash, nonce, code_verifier, expires_at),
                )

    def consume_oidc_state(self, state_hash: str) -> tuple[str, str] | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM oidc_login_states
                    WHERE state_hash = %s AND expires_at > NOW()
                    RETURNING nonce, code_verifier;
                    """,
                    (state_hash,),
                )
                row = cur.fetchone()
                return (row[0], row[1]) if row else None

    def create_login_exchange(
        self,
        *,
        exchange_hash: str,
        user_id: str,
        session_id: str,
        mfa_verified: bool,
        expires_at: datetime,
    ) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO oidc_login_exchanges
                        (exchange_hash, user_id, session_id, mfa_verified, expires_at)
                    VALUES (%s, %s, %s, %s, %s);
                    """,
                    (exchange_hash, user_id, session_id, mfa_verified, expires_at),
                )

    def consume_login_exchange(
        self, exchange_hash: str
    ) -> tuple[str, str, bool] | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM oidc_login_exchanges
                    WHERE exchange_hash = %s AND expires_at > NOW()
                    RETURNING user_id, session_id::text, mfa_verified;
                    """,
                    (exchange_hash,),
                )
                row = cur.fetchone()
                return (row[0], row[1], bool(row[2])) if row else None


class PostgresAuditLogger:
    """PostgreSQL-backed immutable audit logger writing to nl2sql_app.audit_events."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresAuditLogger requires a non-empty DSN.")
        self._dsn = dsn

    def log(
        self,
        event_type: AuditEventType,
        *,
        user_id: str | None = None,
        session_id: str | None = None,
        connection_id: str | None = None,
        query_version_id: str | None = None,
        approval_id: str | None = None,
        outcome: str = "OK",
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        redacted = _redact(details or {})
        now = datetime.now(timezone.utc)
        qv_uuid = uuid.UUID(query_version_id) if query_version_id else None
        app_uuid = uuid.UUID(approval_id) if approval_id else None

        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_events
                        (event_type, user_id, session_id, connection_id, query_version_id, approval_id, outcome, details_json, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s);
                    """,
                    (
                        event_type.value,
                        user_id,
                        session_id,
                        connection_id,
                        str(qv_uuid) if qv_uuid else None,
                        str(app_uuid) if app_uuid else None,
                        outcome,
                        json.dumps(redacted, default=str),
                        now,
                    ),
                )
            conn.commit()
        return AuditEvent(
            event_type=event_type,
            user_id=user_id,
            session_id=session_id,
            connection_id=connection_id,
            query_version_id=query_version_id,
            approval_id=approval_id,
            outcome=outcome,
            details=redacted,
            timestamp=now,
        )

    def list_events(
        self,
        *,
        user_id: str | None = None,
        event_type: AuditEventType | None = None,
        limit: int = 200,
    ) -> list[AuditEvent]:
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = %s")
            params.append(user_id)
        if event_type is not None:
            clauses.append("event_type = %s")
            params.append(event_type.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        sql = f"""
        SELECT event_type, user_id, session_id, connection_id,
               query_version_id::text, approval_id::text, outcome, details_json, created_at
        FROM audit_events
        {where}
        ORDER BY created_at DESC, event_id DESC
        LIMIT %s;
        """
        events: list[AuditEvent] = []
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                for etype, uid, sid, cid, qvid, aid, outcome, details, ts in cur.fetchall():
                    events.append(
                        AuditEvent(
                            event_type=AuditEventType(etype),
                            user_id=uid,
                            session_id=sid,
                            connection_id=cid,
                            query_version_id=qvid,
                            approval_id=aid,
                            outcome=outcome,
                            details=details if isinstance(details, dict) else json.loads(details or "{}"),
                            timestamp=ts,
                        )
                    )
        return events


class PostgresApprovalStore:
    """Transactional PostgreSQL store for query_versions and atomic single-use approvals."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresApprovalStore requires a non-empty DSN.")
        self._dsn = dsn

    def save_query_version(self, qv: QueryVersion, *, question: str = "", explanation: dict[str, Any] | None = None) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO query_versions (
                        query_version_id, user_id, session_id, connection_id,
                        metadata_version, dialect, question, sql_text,
                        parameters_json, sql_sha256, max_rows, explanation_json, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s);
                    """,
                    (
                        qv.query_version_id,
                        qv.user_id,
                        qv.session_id,
                        qv.connection_id,
                        qv.metadata_version,
                        qv.dialect.value,
                        question,
                        qv.sql,
                        json.dumps([p.model_dump() for p in qv.parameters], default=str),
                        qv.sql_sha256,
                        qv.max_rows,
                        json.dumps(explanation or {}, default=str),
                        qv.created_at,
                    ),
                )
            conn.commit()

    def get_query_version(self, query_version_id: str) -> QueryVersion | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT query_version_id::text, user_id, session_id, connection_id,
                           metadata_version, dialect, sql_text, parameters_json,
                           sql_sha256, max_rows, created_at
                    FROM query_versions
                    WHERE query_version_id = %s;
                    """,
                    (query_version_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                raw_params = row[7] if isinstance(row[7], list) else json.loads(row[7] or "[]")
                return QueryVersion(
                    query_version_id=row[0],
                    user_id=row[1],
                    session_id=row[2],
                    connection_id=row[3],
                    metadata_version=row[4],
                    dialect=Dialect(row[5]),
                    sql=row[6],
                    parameters=[SQLParameter.model_validate(p) for p in raw_params],
                    sql_sha256=row[8],
                    max_rows=int(row[9]),
                    created_at=row[10],
                )

    def save_approval(self, rec: ApprovalRecord) -> None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO approvals (
                        approval_id, query_version_id, sql_sha256, approved_by,
                        session_id, connection_id, metadata_version, state,
                        created_at, expires_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        rec.approval_id,
                        rec.query_version_id,
                        rec.sql_sha256,
                        rec.approved_by,
                        rec.session_id,
                        rec.connection_id,
                        rec.metadata_version,
                        rec.state.value,
                        rec.created_at,
                        rec.expires_at,
                    ),
                )
            conn.commit()

    def invalidate_for_version(self, query_version_id: str, reason: str) -> list[ApprovalRecord]:
        invalidated: list[ApprovalRecord] = []
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE approvals
                    SET state = 'INVALIDATED', invalidation_reason = %s
                    WHERE query_version_id = %s AND state = 'ACTIVE'
                    RETURNING approval_id::text, query_version_id::text, sql_sha256, approved_by,
                              session_id, connection_id, metadata_version, state, created_at, expires_at, used_at, invalidation_reason;
                    """,
                    (reason, query_version_id),
                )
                for r in cur.fetchall():
                    invalidated.append(
                        ApprovalRecord(
                            approval_id=r[0],
                            query_version_id=r[1],
                            sql_sha256=r[2],
                            approved_by=r[3],
                            session_id=r[4],
                            connection_id=r[5],
                            metadata_version=r[6],
                            state=ApprovalState(r[7]),
                            created_at=r[8],
                            expires_at=r[9],
                            used_at=r[10],
                            invalidation_reason=r[11],
                        )
                    )
            conn.commit()
        return invalidated

    def consume_atomic(
        self,
        *,
        approval_id: str,
        sql_sha256: str,
        user_id: str,
        session_id: str,
        connection_id: str,
        metadata_version: str,
        now: datetime,
    ) -> ApprovalRecord:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE approvals
                    SET state = 'CONSUMED', used_at = %s
                    WHERE approval_id = %s
                      AND state = 'ACTIVE'
                      AND expires_at > %s
                      AND sql_sha256 = %s
                      AND approved_by = %s
                      AND session_id = %s
                      AND connection_id = %s
                      AND metadata_version = %s
                    RETURNING approval_id::text, query_version_id::text, sql_sha256, approved_by,
                              session_id, connection_id, metadata_version, state, created_at, expires_at, used_at;
                    """,
                    (now, approval_id, now, sql_sha256, user_id, session_id, connection_id, metadata_version),
                )
                row = cur.fetchone()
                if row is not None:
                    conn.commit()
                    return ApprovalRecord(
                        approval_id=row[0],
                        query_version_id=row[1],
                        sql_sha256=row[2],
                        approved_by=row[3],
                        session_id=row[4],
                        connection_id=row[5],
                        metadata_version=row[6],
                        state=ApprovalState(row[7]),
                        created_at=row[8],
                        expires_at=row[9],
                        used_at=row[10],
                    )

                # Diagnose exact failure reason without leaking sensitive state
                cur.execute(
                    """
                    SELECT state, expires_at, approved_by, session_id, connection_id, metadata_version, sql_sha256
                    FROM approvals WHERE approval_id = %s;
                    """,
                    (approval_id,),
                )
                existing = cur.fetchone()
            conn.commit()

        if existing is None:
            raise ApprovalError(f"Unknown approval_id: {approval_id}")
        st, exp, app_by, sess, conn_id, meta_ver, stored_hash = existing
        if st == ApprovalState.CONSUMED.value:
            raise ApprovalError("Approval has already been consumed (replay blocked).")
        if st != ApprovalState.ACTIVE.value:
            raise ApprovalError(f"Approval is no longer active (state={st}).")
        if now >= exp:
            raise ApprovalError("Approval has expired; request a fresh approval.")
        if app_by != user_id or sess != session_id:
            raise ApprovalError("Authenticated user or session does not match approval binding.")
        if conn_id != connection_id or meta_ver != metadata_version:
            raise ApprovalError("Connection or metadata version changed; approval invalidated.")
        if stored_hash != sql_sha256:
            raise ApprovalError("SQL or parameters differ from approved hash; approval invalidated.")
        raise ApprovalError("Approval verification failed.")


class PostgresQueryRepository:
    """User-scoped query history and immutable saved-query versions."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("PostgresQueryRepository requires a non-empty DSN.")
        self._dsn = dsn

    def record_history(
        self,
        *,
        user_id: str,
        session_id: str,
        connection_id: str,
        metadata_version: str,
        question: str,
        status: str,
        query_version_id: str | None = None,
        sql_text: str | None = None,
        parameters: list[dict[str, Any]] | None = None,
        explanation: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> str:
        history_id = str(uuid.uuid4())
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO query_history (
                        history_id, user_id, session_id, connection_id, metadata_version,
                        question, status, query_version_id, sql_text, parameters_json,
                        explanation_json, error_message
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s);
                    """,
                    (
                        history_id, user_id, session_id, connection_id, metadata_version,
                        question, status, query_version_id, sql_text,
                        json.dumps(parameters or [], default=str),
                        json.dumps(explanation or {}, default=str),
                        error_message,
                    ),
                )
        return history_id

    def list_history(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT history_id::text, session_id, connection_id, metadata_version,
                           question, status, query_version_id::text, sql_text, parameters_json,
                           explanation_json, error_message, created_at
                    FROM query_history
                    WHERE user_id = %s
                    ORDER BY created_at DESC
                    LIMIT %s;
                    """,
                    (user_id, limit),
                )
                rows = cur.fetchall()
        names = (
            "history_id", "session_id", "connection_id", "metadata_version", "question",
            "status", "query_version_id", "sql", "parameters", "explanation",
            "error_message", "created_at",
        )
        return [dict(zip(names, row)) for row in rows]

    def delete_history_item(self, user_id: str, history_id: str) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM query_history WHERE history_id = %s AND user_id = %s;",
                    (history_id, user_id),
                )
                return cur.rowcount == 1

    def list_saved_queries(self, user_id: str) -> list[dict[str, Any]]:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.saved_query_id::text, s.name, s.created_at, s.updated_at,
                           v.version_number, q.query_version_id::text, q.question, q.sql_text,
                           q.connection_id, q.metadata_version, q.parameters_json, q.explanation_json
                    FROM saved_queries s
                    LEFT JOIN LATERAL (
                        SELECT version_number, query_version_id
                        FROM saved_query_versions
                        WHERE saved_query_id = s.saved_query_id
                        ORDER BY version_number DESC
                        LIMIT 1
                    ) v ON TRUE
                    LEFT JOIN query_versions q ON q.query_version_id = v.query_version_id
                    WHERE s.user_id = %s AND s.deleted_at IS NULL
                    ORDER BY s.updated_at DESC;
                    """,
                    (user_id,),
                )
                rows = cur.fetchall()
        keys = (
            "saved_query_id", "name", "created_at", "updated_at", "latest_version",
            "query_version_id", "question", "sql", "connection_id", "metadata_version",
            "parameters", "explanation",
        )
        return [dict(zip(keys, row)) for row in rows]

    def create_saved_query(self, user_id: str, name: str, query_version_id: str) -> str:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("Saved query name cannot be empty.")
        saved_query_id = str(uuid.uuid4())
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM query_versions WHERE query_version_id = %s AND user_id = %s;",
                    (query_version_id, user_id),
                )
                if cur.fetchone() is None:
                    raise PermissionError("Query version is unavailable to this user.")
                cur.execute(
                    """
                    INSERT INTO saved_queries (saved_query_id, user_id, name)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (user_id, name) WHERE deleted_at IS NULL DO NOTHING
                    RETURNING saved_query_id;
                    """,
                    (saved_query_id, user_id, normalized_name),
                )
                if cur.fetchone() is None:
                    raise ValueError("A saved query with this name already exists.")
                cur.execute(
                    """
                    INSERT INTO saved_query_versions
                        (saved_query_id, version_number, query_version_id, saved_by)
                    VALUES (%s, 1, %s, %s);
                    """,
                    (saved_query_id, query_version_id, user_id),
                )
        return saved_query_id

    def append_saved_query_version(
        self, user_id: str, saved_query_id: str, query_version_id: str
    ) -> int | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1 FROM saved_queries
                    WHERE saved_query_id = %s AND user_id = %s AND deleted_at IS NULL
                    FOR UPDATE;
                    """,
                    (saved_query_id, user_id),
                )
                if cur.fetchone() is None:
                    return None
                cur.execute(
                    "SELECT 1 FROM query_versions WHERE query_version_id = %s AND user_id = %s;",
                    (query_version_id, user_id),
                )
                if cur.fetchone() is None:
                    raise PermissionError("Query version is unavailable to this user.")
                cur.execute(
                    """
                    SELECT 1 FROM saved_query_versions
                    WHERE saved_query_id = %s AND query_version_id = %s;
                    """,
                    (saved_query_id, query_version_id),
                )
                if cur.fetchone() is not None:
                    raise ValueError("This query version is already saved.")
                cur.execute(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 FROM saved_query_versions WHERE saved_query_id = %s;",
                    (saved_query_id,),
                )
                version = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO saved_query_versions
                        (saved_query_id, version_number, query_version_id, saved_by)
                    VALUES (%s, %s, %s, %s);
                    """,
                    (saved_query_id, version, query_version_id, user_id),
                )
                cur.execute(
                    "UPDATE saved_queries SET updated_at = NOW() WHERE saved_query_id = %s;",
                    (saved_query_id,),
                )
        return version

    def get_saved_query_versions(self, user_id: str, saved_query_id: str) -> list[dict[str, Any]] | None:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT v.version_number, q.query_version_id::text, q.question, q.sql_text,
                           q.parameters_json, q.explanation_json, v.saved_by, v.created_at,
                           q.connection_id, q.metadata_version, q.dialect, q.max_rows
                    FROM saved_queries s
                    JOIN saved_query_versions v ON v.saved_query_id = s.saved_query_id
                    JOIN query_versions q ON q.query_version_id = v.query_version_id
                    WHERE s.saved_query_id = %s AND s.user_id = %s AND s.deleted_at IS NULL
                    ORDER BY v.version_number DESC;
                    """,
                    (saved_query_id, user_id),
                )
                rows = cur.fetchall()
        if not rows:
            return None
        keys = (
            "version_number", "query_version_id", "question", "sql", "parameters",
            "explanation", "saved_by", "created_at", "connection_id", "metadata_version",
            "dialect", "max_rows",
        )
        return [dict(zip(keys, row)) for row in rows]

    def rename_saved_query(self, user_id: str, saved_query_id: str, name: str) -> bool:
        normalized_name = name.strip()
        if not normalized_name:
            raise ValueError("Saved query name cannot be empty.")
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1 FROM saved_queries
                    WHERE user_id = %s AND name = %s AND saved_query_id <> %s
                      AND deleted_at IS NULL;
                    """,
                    (user_id, normalized_name, saved_query_id),
                )
                if cur.fetchone() is not None:
                    raise ValueError("A saved query with this name already exists.")
                cur.execute(
                    """
                    UPDATE saved_queries SET name = %s, updated_at = NOW()
                    WHERE saved_query_id = %s AND user_id = %s AND deleted_at IS NULL;
                    """,
                    (normalized_name, saved_query_id, user_id),
                )
                return cur.rowcount == 1

    def delete_saved_query(self, user_id: str, saved_query_id: str) -> bool:
        with _connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE saved_queries SET deleted_at = NOW(), updated_at = NOW()
                    WHERE saved_query_id = %s AND user_id = %s AND deleted_at IS NULL;
                    """,
                    (saved_query_id, user_id),
                )
                return cur.rowcount == 1
