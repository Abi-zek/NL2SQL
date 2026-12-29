"""Security, RBAC, independent execution validation, cryptographic approval, and audit tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import pytest

from nl2sql.approval import ApprovalError, ApprovalService, ApprovalState
from nl2sql.contracts.pipeline import SQLParameter
from nl2sql.contracts.upstream import Dialect
from nl2sql.security import AuditEventType, AuditLogger, RBACPolicyEngine, RolePolicy, UserContext
from nl2sql.validation import ExecutionPolicyValidator
from tests.fixtures.banking_context import make_banking_catalog


def _build_rbac() -> RBACPolicyEngine:
    engine = RBACPolicyEngine()
    engine.register_policy(
        RolePolicy(
            role_name="analyst",
            allowed_connections={"conn-pg-banking"},
            allowed_tables={"public.accounts", "public.branches", "public.customers"},
            denied_tables={"public.employees"},
            denied_columns={"public.customers.phone", "public.customers.email"},
            can_execute=True,
            max_rows=500,
        )
    )
    return engine


def test_execution_validator_enforces_rbac_functions_complexity_and_limits() -> None:
    catalog = make_banking_catalog()
    validator = ExecutionPolicyValidator(rbac_engine=_build_rbac(), max_joins=2, max_rows=1000)
    user = UserContext(user_id="u-1", session_id="s-1", roles=["analyst"])

    # Allowed query within RBAC and limits
    ok = validator.validate(
        "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :st GROUP BY a.account_type LIMIT 50",
        catalog,
        [SQLParameter(name="st", value="Active")],
        user=user,
    )
    assert ok.is_allowed is True
    assert ok.effective_max_rows == 500

    # Denied column (PII)
    pii = validator.validate(
        "SELECT c.email FROM public.customers c LIMIT 10",
        catalog,
        user=user,
    )
    assert pii.is_allowed is False
    assert any(i.code == "RBAC_OBJECT_DENIED" for i in pii.issues)

    # Denied table
    emp = validator.validate(
        "SELECT e.salary FROM public.employees e LIMIT 10",
        catalog,
        user=user,
    )
    assert emp.is_allowed is False
    assert any(i.code == "RBAC_OBJECT_DENIED" for i in emp.issues)

    # Forbidden function
    fn = validator.validate(
        "SELECT pg_sleep(5) FROM public.accounts LIMIT 1",
        catalog,
        user=user,
    )
    assert fn.is_allowed is False
    assert any(i.code == "FORBIDDEN_FUNCTION" for i in fn.issues)

    # Exceeds role max_rows (500)
    lim = validator.validate(
        "SELECT a.account_id FROM public.accounts a LIMIT 5000",
        catalog,
        user=user,
    )
    assert lim.is_allowed is False
    assert any(i.code == "LIMIT_EXCEEDED" for i in lim.issues)



def test_unqualified_pii_columns_are_denied_by_rbac() -> None:
    catalog = make_banking_catalog()
    validator = ExecutionPolicyValidator(rbac_engine=_build_rbac())
    user = UserContext(user_id="u-pii", session_id="s-pii", roles=["analyst"])

    cases = [
        ("SELECT c.email FROM public.customers c LIMIT 10", "email"),
        ("SELECT email FROM public.customers LIMIT 10", "email"),
        ("SELECT c.phone FROM public.customers c LIMIT 10", "phone"),
        ("SELECT phone FROM public.customers LIMIT 10", "phone"),
    ]

    for sql, column in cases:
        result = validator.validate(sql, catalog, user=user)

        assert result.is_allowed is False, sql
        assert f"public.customers.{column}" in result.referenced_columns
        assert any(
            issue.code == "RBAC_OBJECT_DENIED"
            for issue in result.issues
        ), sql

    safe = validator.validate(
        "SELECT customer_id FROM public.customers LIMIT 10",
        catalog,
        user=user,
    )
    assert safe.is_allowed is True

def test_validator_uses_refreshed_rbac_policies() -> None:
    catalog = make_banking_catalog()
    engine = _build_rbac()
    validator = ExecutionPolicyValidator(rbac_engine=engine, max_rows=1000)
    user = UserContext(user_id="u-refresh", session_id="s-refresh", roles=["analyst"])

    sql = "SELECT a.account_id FROM public.accounts a LIMIT 10"
    initial = validator.validate(sql, catalog, user=user)
    assert initial.is_allowed is True

    refreshed = RBACPolicyEngine()
    refreshed.register_policy(
        RolePolicy(
            role_name="analyst",
            allowed_connections={"conn-pg-banking"},
            allowed_tables={"public.branches"},
            can_execute=True,
            max_rows=100,
        )
    )

    engine.replace_policies_from(refreshed)

    denied = validator.validate(sql, catalog, user=user)
    assert denied.is_allowed is False
    assert any(issue.code == "RBAC_OBJECT_DENIED" for issue in denied.issues)
    assert validator._rbac is engine


def test_rbac_enforces_allowed_and_denied_schemas_for_catalog_and_sql() -> None:
    catalog = make_banking_catalog()
    engine = RBACPolicyEngine(
        {
            "analyst": RolePolicy(
                role_name="analyst",
                allowed_connections={"*"},
                allowed_schemas={"public", "reporting"},
                denied_schemas={"restricted"},
                allowed_tables={"*"},
            )
        }
    )
    user = UserContext(user_id="u-schema", session_id="s-schema", roles=["analyst"])

    permitted = engine.check_sql_objects(user, ["public.accounts"], ["public.accounts.balance"])
    denied = engine.check_sql_objects(user, ["restricted.payroll"], [])
    assert permitted.allowed is True
    assert denied.allowed is False
    assert "restricted.payroll" in denied.denied_objects

    filtered = engine.filter_catalog(user, catalog)
    assert all(table.schema_name == "public" for table in filtered.tables)


def test_approval_service_enforces_hash_binding_single_use_and_expiry() -> None:
    audit = AuditLogger()
    svc = ApprovalService(signing_secret="test-signing-secret-32-chars-min!!", ttl_seconds=120, audit_logger=audit)
    user = UserContext(user_id="alice", session_id="sess-1", roles=["analyst"])
    other_user = UserContext(user_id="bob", session_id="sess-2", roles=["analyst"])

    sql = "SELECT a.account_id FROM public.accounts a WHERE a.status = :status LIMIT 10"
    params = [SQLParameter(name="status", value="Active")]

    qv = svc.register_query_version(
        user=user,
        connection_id="conn-pg-banking",
        metadata_version="banking-v1.0",
        dialect=Dialect.POSTGRESQL,
        sql=sql,
        parameters=params,
        max_rows=500,
    )

    # Different user cannot approve
    with pytest.raises(ApprovalError):
        svc.approve(qv.query_version_id, user=other_user)

    t0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    record, token = svc.approve(qv.query_version_id, user=user, now=t0)
    assert record.state == ApprovalState.ACTIVE

    # Tampered parameter invalidates approval
    with pytest.raises(ApprovalError):
        svc.verify_and_consume(
            approval_id=record.approval_id,
            token=token,
            user=user,
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
            parameters_override=[SQLParameter(name="status", value="Closed")],
            now=t0 + timedelta(seconds=10),
        )

    # Fresh approval for valid execution succeeds once and blocks replay
    record2, token2 = svc.approve(qv.query_version_id, user=user, now=t0)
    envelope = svc.verify_and_consume(
        approval_id=record2.approval_id,
        token=token2,
        user=user,
        connection_id="conn-pg-banking",
        metadata_version="banking-v1.0",
        now=t0 + timedelta(seconds=15),
    )
    assert envelope.sql_sha256 == qv.sql_sha256

    with pytest.raises(ApprovalError, match="replay"):
        svc.verify_and_consume(
            approval_id=record2.approval_id,
            token=token2,
            user=user,
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
            now=t0 + timedelta(seconds=20),
        )

    # Expired approval is rejected
    record3, token3 = svc.approve(qv.query_version_id, user=user, now=t0)
    with pytest.raises(ApprovalError, match="expired"):
        svc.verify_and_consume(
            approval_id=record3.approval_id,
            token=token3,
            user=user,
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
            now=t0 + timedelta(seconds=300),
        )


def test_audit_logger_redacts_secrets() -> None:
    audit = AuditLogger()
    ev = audit.log(
        AuditEventType.AUTH,
        user_id="alice",
        details={"password": "super-secret-value", "nested": {"api_key": "tok-123"}, "role": "analyst"},
    )
    assert ev.details["password"] == "***REDACTED***"
    assert ev.details["nested"]["api_key"] == "***REDACTED***"
    assert ev.details["role"] == "analyst"


def test_approval_service_blocks_concurrent_replay_wrong_session_connection_and_altered_sql() -> None:
    from concurrent.futures import ThreadPoolExecutor

    svc = ApprovalService(signing_secret="test-signing-secret-32-chars-min!!", ttl_seconds=120)
    user = UserContext(user_id="alice", session_id="sess-1", roles=["analyst"])
    wrong_session = UserContext(user_id="alice", session_id="sess-other", roles=["analyst"])
    sql = "SELECT a.account_id FROM public.accounts a WHERE a.status = :status LIMIT 10"
    params = [SQLParameter(name="status", value="Active")]

    qv = svc.register_query_version(
        user=user,
        connection_id="conn-pg-banking",
        metadata_version="banking-v1.0",
        dialect=Dialect.POSTGRESQL,
        sql=sql,
        parameters=params,
    )
    rec, tok = svc.approve(qv.query_version_id, user=user)

    # Wrong session rejected
    with pytest.raises(ApprovalError, match="session"):
        svc.verify_and_consume(
            approval_id=rec.approval_id,
            token=tok,
            user=wrong_session,
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
        )

    # Wrong connection rejected & invalidates approval
    with pytest.raises(ApprovalError, match="Connection"):
        svc.verify_and_consume(
            approval_id=rec.approval_id,
            token=tok,
            user=user,
            connection_id="conn-other",
            metadata_version="banking-v1.0",
        )

    # Altered SQL rejected
    rec2, tok2 = svc.approve(qv.query_version_id, user=user)
    with pytest.raises(ApprovalError, match="hash"):
        svc.verify_and_consume(
            approval_id=rec2.approval_id,
            token=tok2,
            user=user,
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
            sql_override="SELECT a.account_id FROM public.accounts a LIMIT 999",
        )

    # Concurrent execution: exactly 1 succeeds, all others fail
    rec3, tok3 = svc.approve(qv.query_version_id, user=user)

    def attempt(_: int) -> str:
        try:
            svc.verify_and_consume(
                approval_id=rec3.approval_id,
                token=tok3,
                user=user,
                connection_id="conn-pg-banking",
                metadata_version="banking-v1.0",
            )
            return "OK"
        except ApprovalError:
            return "BLOCKED"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(attempt, range(6)))
    assert outcomes.count("OK") == 1
    assert outcomes.count("BLOCKED") == 5
