"""End-to-end FastAPI orchestrator tests covering auth, RBAC, validation, approval, replay, and execution."""

from __future__ import annotations

import json
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from nl2sql.config import NL2SQLSettings
from nl2sql.linking import HybridSchemaLinker
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from nl2sql.validation import ExecutionPolicyValidator
from tests.fixtures.banking_context import make_banking_catalog


def _make_client() -> tuple[TestClient, list[str]]:
    executed_sqls: list[str] = []
    llm_payload = json.dumps(
        {
            "sql": "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
            "parameters": [{"name": "status", "value": "Active", "data_type": "text"}],
            "referenced_tables": ["public.accounts"],
            "referenced_columns": ["public.accounts.account_type", "public.accounts.status"],
            "explanation": {
                "summary": "Count active accounts by type.",
                "tables_used": ["public.accounts"],
                "join_logic": [],
                "filters_applied": ["a.status = :status"],
                "assumptions": [],
            },
        }
    )
    embedder = HashEmbeddingProvider(dimensions=128)
    store = InMemoryVectorStore(dimensions=128)
    retriever = SemanticContextRetriever(embedder, store, default_top_k=4)
    pipeline = NL2SQLPipeline(llm_provider=MockLLMProvider(responses=[llm_payload, llm_payload]), retriever=retriever)

    def fake_executor(envelope):
        executed_sqls.append(envelope.sql)
        return {
            "executionId": "exec-1",
            "columns": ["account_type", "cnt"],
            "rows": [{"account_type": "Savings", "cnt": 120}],
            "rowCount": 1,
            "truncated": False,
            "executionMs": 12,
        }

    app = create_app(
        settings=NL2SQLSettings(app_db_dsn="", environment="development", require_persistence=False),
        pipeline=pipeline,
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(),
        executor_fn=fake_executor,
        development_users={
            "alice": {"roles": ["analyst"], "mfa_verified": False},
            "bob": {"roles": ["analyst"], "mfa_verified": False},
            "admin_no_mfa": {"roles": ["admin"], "mfa_verified": False},
            "admin_mfa": {"roles": ["admin"], "mfa_verified": True},
        },
    )
    return TestClient(app), executed_sqls


def test_backend_end_to_end_submit_approve_execute_and_block_replay() -> None:
    client, executed_sqls = _make_client()

    # 1. Login
    login_resp = client.post("/api/v1/auth/login", json={"user_id": "alice", "roles": ["analyst"]})
    assert login_resp.status_code == 200
    bearer = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # 2. Submit NL question -> SQL preview + SHA-256 hash
    sub = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": "conn-pg-banking"},
        headers=bearer,
    )
    assert sub.status_code == 200
    sub_data = sub.json()
    assert sub_data["status"] == "sql_ready"
    qv_id = sub_data["query_version_id"]
    assert sub_data["sql_sha256"]
    history = client.get("/api/v1/queries/history", headers=bearer)
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["query_version_id"] == qv_id

    bob_token = client.post("/api/v1/auth/login", json={"user_id": "bob"}).json()["access_token"]
    bob_history = client.get("/api/v1/queries/history", headers={"Authorization": f"Bearer {bob_token}"})
    assert bob_history.status_code == 200
    assert bob_history.json() == []
    assert client.delete(
        f"/api/v1/queries/history/{history.json()[0]['history_id']}",
        headers={"Authorization": f"Bearer {bob_token}"},
    ).status_code == 404
    assert client.delete(
        f"/api/v1/queries/history/{history.json()[0]['history_id']}", headers=bearer
    ).status_code == 204

    # 3. Approve
    app_resp = client.post(f"/api/v1/queries/{qv_id}/approve", headers=bearer)
    assert app_resp.status_code == 200
    approval = app_resp.json()

    # 4. Execute once -> succeeds
    exec_resp = client.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": approval["approval_id"],
            "token": approval["token"],
            "connection_id": "conn-pg-banking",
            "metadata_version": "banking-v1.0",
        },
        headers=bearer,
    )
    assert exec_resp.status_code == 200
    assert exec_resp.json()["row_count"] == 1
    assert len(executed_sqls) == 1

    # 5. Replay same approval -> 403 Forbidden
    replay = client.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": approval["approval_id"],
            "token": approval["token"],
            "connection_id": "conn-pg-banking",
            "metadata_version": "banking-v1.0",
        },
        headers=bearer,
    )
    assert replay.status_code == 403

    # 6. Audit trail captured lifecycle events
    audit_resp = client.get("/api/v1/audit/events", headers=bearer)
    assert audit_resp.status_code == 200
    event_types = {e["event_type"] for e in audit_resp.json()}
    assert {"AUTH", "QUERY_SUBMIT", "VALIDATE", "PREVIEW", "APPROVE", "EXECUTE", "DENY"}.issubset(event_types)

    client.post("/api/v1/auth/logout", headers=bearer)
    new_login = client.post("/api/v1/auth/login", json={"user_id": "alice"})
    new_bearer = {"Authorization": f"Bearer {new_login.json()['access_token']}"}
    reused = client.post(
        f"/api/v1/queries/{qv_id}/reuse",
        json={"question": "Count Active accounts by account_type"},
        headers=new_bearer,
    )
    assert reused.status_code == 200
    assert reused.json()["query_version_id"] != qv_id
    assert reused.json()["sql"] == sub_data["sql"]
    assert client.post(
        f"/api/v1/queries/{reused.json()['query_version_id']}/approve", headers=new_bearer
    ).status_code == 200


def test_login_uses_server_assigned_roles_and_logout_revokes_session() -> None:
    client, _ = _make_client()
    login = client.post(
        "/api/v1/auth/login",
        json={"user_id": "alice", "roles": ["admin"], "mfa_verified": True},
    )
    assert login.status_code == 200
    assert login.json()["roles"] == ["analyst"]
    assert login.json()["expires_at"]
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200

    logged_out = client.post("/api/v1/auth/logout", headers=headers)
    assert logged_out.status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_oidc_login_is_explicitly_unavailable_when_not_configured() -> None:
    client, _ = _make_client()
    response = client.get("/api/v1/auth/oidc/start")
    assert response.status_code == 503


def test_oidc_state_is_single_use_and_nonce_is_checked(monkeypatch) -> None:
    import backend.main as backend_main

    issuer = "https://identity.example"
    discovery = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
        "jwks_uri": f"{issuer}/jwks",
    }

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    monkeypatch.setattr(backend_main.httpx, "get", lambda *args, **kwargs: FakeResponse(discovery))
    token_calls = []
    monkeypatch.setattr(
        backend_main.httpx,
        "post",
        lambda *args, **kwargs: (
            token_calls.append(kwargs) or FakeResponse({"id_token": "signed-id-token"})
        ),
    )
    monkeypatch.setattr(
        backend_main.jwt,
        "PyJWKClient",
        lambda *args, **kwargs: SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key="test-key")
        ),
    )
    monkeypatch.setattr(
        backend_main.jwt,
        "decode",
        lambda *args, **kwargs: {"sub": "user-1", "nonce": "incorrect-nonce"},
    )

    app = create_app(
        settings=NL2SQLSettings(
            app_db_dsn="",
            environment="development",
            require_persistence=False,
            oidc_issuer_url=issuer,
            oidc_client_id="client-id",
            oidc_client_secret="client-secret",
        ),
        development_users={"alice": {"roles": ["analyst"], "mfa_verified": False}},
    )
    client = TestClient(app)
    start = client.get("/api/v1/auth/oidc/start")
    assert start.status_code == 200
    authorization_url = start.json()["authorization_url"]
    from urllib.parse import parse_qs, urlparse

    state = parse_qs(urlparse(authorization_url).query)["state"][0]
    callback = client.get(
        "/api/v1/auth/oidc/callback",
        params={"code": "authorization-code", "state": state},
        follow_redirects=False,
    )
    assert callback.status_code == 401
    assert len(token_calls) == 1

    replay = client.get(
        "/api/v1/auth/oidc/callback",
        params={"code": "authorization-code", "state": state},
        follow_redirects=False,
    )
    assert replay.status_code == 400
    assert len(token_calls) == 1


def test_backend_blocks_unauthenticated_and_pii_queries() -> None:
    # Unauthenticated submit rejected
    client, _ = _make_client()
    assert client.post(
        "/api/v1/queries/submit",
        json={"question": "Show accounts", "connection_id": "conn-pg-banking"},
    ).status_code == 401

    # PII column blocked by independent RBAC validator
    pii_payload = json.dumps(
        {
            "sql": "SELECT c.email FROM public.customers c LIMIT 5",
            "parameters": [],
            "referenced_tables": ["public.customers"],
            "referenced_columns": ["public.customers.email"],
            "explanation": {
                "summary": "Select customer email.",
                "tables_used": ["public.customers"],
                "join_logic": [],
                "filters_applied": [],
                "assumptions": [],
            },
        }
    )
    embedder = HashEmbeddingProvider(dimensions=128)
    retriever = SemanticContextRetriever(embedder, InMemoryVectorStore(dimensions=128), default_top_k=4)
    pii_app = create_app(
        settings=NL2SQLSettings(app_db_dsn="", environment="development", require_persistence=False),
        pipeline=NL2SQLPipeline(
            llm_provider=MockLLMProvider(responses=[pii_payload, pii_payload, pii_payload]),
            retriever=retriever,
        ),
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(),
        development_users={"alice": {"roles": ["analyst"], "mfa_verified": False}},
    )
    pii_client = TestClient(pii_app)
    token = pii_client.post("/api/v1/auth/login", json={"user_id": "alice", "roles": ["analyst"]}).json()["access_token"]
    sub = pii_client.post(
        "/api/v1/queries/submit",
        json={"question": "Show customer email", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert sub.status_code == 200
    assert sub.json()["status"] in {"validation_blocked", "failed"}
    assert sub.json()["query_version_id"] is None


def test_production_mode_refuses_silent_memory_fallback() -> None:
    with pytest.raises(RuntimeError, match="NL2SQL_APP_DB_DSN"):
        create_app(settings=NL2SQLSettings(require_persistence=True, app_db_dsn=""))


def test_production_mode_requires_tls_oidc_configuration() -> None:
    with pytest.raises(RuntimeError, match="complete OIDC"):
        create_app(
            settings=NL2SQLSettings(
                environment="production",
                app_db_dsn="postgresql://nl2sql_app:secret@localhost/nl2sql_app",
                require_persistence=True,
                jwt_secret="a-secure-jwt-signing-secret",
                approval_signing_secret="a-secure-approval-secret",
            )
        )


def test_user_isolation_and_rbac_catalog_filtering_and_system_schema_block() -> None:
    client, _ = _make_client()
    alice_tok = client.post("/api/v1/auth/login", json={"user_id": "alice", "roles": ["analyst"]}).json()["access_token"]
    bob_tok = client.post("/api/v1/auth/login", json={"user_id": "bob", "roles": ["analyst"]}).json()["access_token"]
    alice_h = {"Authorization": f"Bearer {alice_tok}"}
    bob_h = {"Authorization": f"Bearer {bob_tok}"}

    # RBAC strips denied PII columns from /api/v1/catalog/tables
    cat = client.get("/api/v1/catalog/tables?connection_id=conn-pg-banking", headers=alice_h)
    assert cat.status_code == 200
    cust_tbl = next(t for t in cat.json()["tables"] if t["table_name"] == "customers")
    assert "email" not in cust_tbl["columns"]
    assert "phone" not in cust_tbl["columns"]

    # Alice submits a query
    sub = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": "conn-pg-banking"},
        headers=alice_h,
    ).json()
    qv_id = sub["query_version_id"]

    # Bob cannot approve or reject Alice's query version
    assert client.post(f"/api/v1/queries/{qv_id}/approve", headers=bob_h).status_code == 403
    assert client.post(f"/api/v1/queries/{qv_id}/reject", headers=bob_h).status_code == 403

    # System schema access blocked explicitly by ExecutionPolicyValidator
    val = ExecutionPolicyValidator().validate(
        "SELECT tablename FROM pg_catalog.pg_tables LIMIT 5",
        make_banking_catalog(),
    )
    assert val.is_allowed is False
    assert any(i.code == "SYSTEM_SCHEMA_ACCESS" for i in val.issues)


def test_backend_logs_fail_on_java_403_and_does_not_restore_consumed_approval() -> None:
    from fastapi import HTTPException
    from nl2sql.security import AuditLogger

    audit = AuditLogger()
    llm_payload = json.dumps(
        {
            "sql": "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
            "parameters": [{"name": "status", "value": "Active", "data_type": "text"}],
            "referenced_tables": ["public.accounts"],
            "referenced_columns": ["public.accounts.account_type", "public.accounts.status"],
            "explanation": {
                "summary": "Count active accounts.",
                "tables_used": ["public.accounts"],
                "join_logic": [],
                "filters_applied": ["a.status = :status"],
                "assumptions": [],
            },
        }
    )
    embedder = HashEmbeddingProvider(dimensions=128)
    retriever = SemanticContextRetriever(embedder, InMemoryVectorStore(dimensions=128), default_top_k=4)

    def failing_java_exec(_envelope):
        raise HTTPException(status_code=403, detail='{"error":"Invalid internal service token."}')

    app = create_app(
        settings=NL2SQLSettings(app_db_dsn="", environment="development", require_persistence=False),
        pipeline=NL2SQLPipeline(llm_provider=MockLLMProvider(responses=[llm_payload]), retriever=retriever),
        schema_linker=HybridSchemaLinker(),
        audit_logger=audit,
        catalog_provider=lambda cid: make_banking_catalog(),
        executor_fn=failing_java_exec,
        development_users={"alice": {"roles": ["analyst"], "mfa_verified": False}},
    )
    c = TestClient(app)
    hdr = {"Authorization": f"Bearer {c.post('/api/v1/auth/login', json={'user_id': 'alice', 'roles': ['analyst']}).json()['access_token']}"}
    qv_id = c.post("/api/v1/queries/submit", json={"question": "Count Active accounts", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True}, headers=hdr).json()["query_version_id"]
    app_data = c.post(f"/api/v1/queries/{qv_id}/approve", headers=hdr).json()

    # First execute fails with 403 from Java
    res1 = c.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": app_data["approval_id"],
            "token": app_data["token"],
            "connection_id": "conn-pg-banking",
            "metadata_version": "banking-v1.0",
        },
        headers=hdr,
    )
    assert res1.status_code == 403
    event_types = [e.event_type.value for e in audit.list_events(user_id="alice")]
    assert "FAIL" in event_types
    assert "EXECUTE" not in event_types

    # Second attempt still blocked as replay (consumed approval is NOT restored)
    res2 = c.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": app_data["approval_id"],
            "token": app_data["token"],
            "connection_id": "conn-pg-banking",
            "metadata_version": "banking-v1.0",
        },
        headers=hdr,
    )
    assert res2.status_code == 403


def test_activity_tracking_records_allowed_events_and_filters_audit() -> None:
    client, _ = _make_client()

    # Unauthenticated request rejected
    unauth = client.post("/api/v1/activity/track", json={"event_type": "EXPORT_CSV"})
    assert unauth.status_code == 401

    login_resp = client.post("/api/v1/auth/login", json={"user_id": "alice", "roles": ["analyst"]})
    assert login_resp.status_code == 200
    bearer = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # Forged privileged audit event type rejected
    forged = client.post("/api/v1/activity/track", json={"event_type": "APPROVE"}, headers=bearer)
    assert forged.status_code == 422

    # Valid export & visualization activity events recorded
    for payload in (
        {
            "event_type": "EXPORT_CSV",
            "connection_id": "conn-pg-banking",
            "execution_id": "exec-1",
            "row_count": 25,
            "format": "csv",
            "details": {"api_key": "should-be-redacted"},
        },
        {
            "event_type": "EXPORT_EXCEL",
            "connection_id": "conn-pg-banking",
            "execution_id": "exec-1",
            "row_count": 25,
            "format": "xlsx",
        },
        {
            "event_type": "VISUALIZE",
            "connection_id": "conn-pg-banking",
            "execution_id": "exec-1",
            "row_count": 25,
            "format": "bar",
            "details": {"x_axis": "account_type", "y_axis": "cnt"},
        },
    ):
        resp = client.post("/api/v1/activity/track", json=payload, headers=bearer)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "RECORDED"
        assert data["event_type"] == payload["event_type"]

    # Filter audit events by event_type
    csv_events = client.get("/api/v1/audit/events?event_type=EXPORT_CSV", headers=bearer)
    assert csv_events.status_code == 200
    items = csv_events.json()
    assert len(items) == 1
    assert items[0]["event_type"] == "EXPORT_CSV"
    assert items[0]["details"]["execution_id"] == "exec-1"
    assert items[0]["details"]["row_count"] == 25
    assert items[0]["details"]["format"] == "csv"
    assert items[0]["details"]["api_key"] == "***REDACTED***"


def test_flag_incorrect_sql_and_admin_feedback_review_workflow() -> None:
    client, _ = _make_client()
    alice_tok = client.post("/api/v1/auth/login", json={"user_id": "alice", "roles": ["analyst"]}).json()["access_token"]
    bob_tok = client.post("/api/v1/auth/login", json={"user_id": "bob", "roles": ["analyst"]}).json()["access_token"]
    admin_login = client.post(
        "/api/v1/auth/login",
        json={"user_id": "admin_mfa"},
    )
    assert admin_login.status_code == 200
    admin_tok = admin_login.json()["access_token"]
    alice_h = {"Authorization": f"Bearer {alice_tok}"}
    bob_h = {"Authorization": f"Bearer {bob_tok}"}
    admin_h = {"Authorization": f"Bearer {admin_tok}"}

    sub = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True},
        headers=alice_h,
    ).json()
    qv_id = sub["query_version_id"]

    # Non-owner analyst cannot flag Alice's query
    assert (
        client.post(
            f"/api/v1/queries/{qv_id}/flag",
            json={"category": "WRONG_FILTERS", "comment": "Not mine"},
            headers=bob_h,
        ).status_code
        == 403
    )

    # Owner flags query
    flag_resp = client.post(
        f"/api/v1/queries/{qv_id}/flag",
        json={
            "category": "WRONG_FILTERS",
            "comment": "Should exclude closed branches",
            "expected_behavior": "Filter out closed branches",
            "question": "Count Active accounts",
        },
        headers=alice_h,
    )
    assert flag_resp.status_code == 200
    fb = flag_resp.json()
    assert fb["status"] == "OPEN"
    assert fb["reported_by"] == "alice"
    assert fb["sql_text"]
    fb_id = fb["feedback_id"]

    # Analyst cannot access admin feedback dashboard APIs
    assert client.get("/api/v1/admin/feedback", headers=alice_h).status_code == 403
    assert client.get("/api/v1/admin/feedback/summary", headers=alice_h).status_code == 403
    assert (
        client.patch(
            f"/api/v1/admin/feedback/{fb_id}",
            json={"status": "RESOLVED", "admin_notes": "nope"},
            headers=alice_h,
        ).status_code
        == 403
    )

    # Admin lists, checks summary, filters, and reviews feedback
    listed = client.get("/api/v1/admin/feedback?status_filter=OPEN", headers=admin_h)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    summary = client.get("/api/v1/admin/feedback/summary", headers=admin_h).json()
    assert summary["OPEN"] == 1
    assert summary["TOTAL"] == 1

    updated = client.patch(
        f"/api/v1/admin/feedback/{fb_id}",
        json={"status": "RESOLVED", "admin_notes": "Updated semantic definition for active accounts."},
        headers=admin_h,
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "RESOLVED"
    assert updated.json()["reviewed_by"] == "admin_mfa"

    audit_types = {e["event_type"] for e in client.get("/api/v1/audit/events", headers=admin_h).json()}
    assert {"FLAG_SQL", "FEEDBACK_REVIEW"}.issubset(audit_types)


def test_execution_status_and_cancellation() -> None:
    import threading
    from backend.main import create_app

    started = threading.Event()
    release = threading.Event()
    llm_payload = json.dumps(
        {
            "sql": "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
            "parameters": [{"name": "status", "value": "Active", "data_type": "text"}],
            "referenced_tables": ["public.accounts"],
            "referenced_columns": ["public.accounts.account_type", "public.accounts.status"],
            "explanation": {
                "summary": "Count active accounts.",
                "tables_used": ["public.accounts"],
                "join_logic": [],
                "filters_applied": ["a.status = :status"],
                "assumptions": [],
            },
        }
    )
    embedder = HashEmbeddingProvider(dimensions=128)
    retriever = SemanticContextRetriever(embedder, InMemoryVectorStore(dimensions=128), default_top_k=4)

    def slow_executor(envelope):
        started.set()
        release.wait(timeout=5)
        return {
            "executionId": envelope.execution_id,
            "columns": ["account_type", "cnt"],
            "rows": [{"account_type": "Savings", "cnt": 1}],
            "rowCount": 1,
            "truncated": False,
            "executionMs": 100,
        }

    app = create_app(
        settings=NL2SQLSettings(app_db_dsn="", environment="development", require_persistence=False),
        pipeline=NL2SQLPipeline(llm_provider=MockLLMProvider(responses=[llm_payload]), retriever=retriever),
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(),
        executor_fn=slow_executor,
    )
    client = TestClient(app)
    alice_h = {"Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'user_id': 'alice', 'roles': ['analyst']}).json()['access_token']}"}
    bob_h = {"Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'user_id': 'bob', 'roles': ['analyst']}).json()['access_token']}"}
    qv_id = client.post("/api/v1/queries/submit", json={"question": "Count Active accounts", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True}, headers=alice_h).json()["query_version_id"]
    ap = client.post(f"/api/v1/queries/{qv_id}/approve", headers=alice_h).json()

    exec_id = "exec-cancel-test-1"
    exec_outcome: dict[str, int] = {}

    def run_exec():
        r = client.post(
            f"/api/v1/queries/{qv_id}/execute",
            json={
                "approval_id": ap["approval_id"],
                "token": ap["token"],
                "connection_id": "conn-pg-banking",
                "metadata_version": "banking-v1.0",
                "execution_id": exec_id,
            },
            headers=alice_h,
        )
        exec_outcome["status"] = r.status_code

    t = threading.Thread(target=run_exec)
    t.start()
    assert started.wait(timeout=3)

    # Status visible to owner, forbidden to another analyst
    assert client.get(f"/api/v1/executions/{exec_id}/status", headers=alice_h).json()["status"] == "RUNNING"
    assert client.get(f"/api/v1/executions/{exec_id}/status", headers=bob_h).status_code == 403
    assert client.post(f"/api/v1/executions/{exec_id}/cancel", headers=bob_h).status_code == 403

    # Owner cancels execution
    cancel_resp = client.post(f"/api/v1/executions/{exec_id}/cancel", headers=alice_h)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"

    release.set()
    t.join(timeout=5)
    assert exec_outcome["status"] == 409

    audit_types = {e["event_type"] for e in client.get("/api/v1/audit/events", headers=alice_h).json()}
    assert "CANCEL" in audit_types
    assert "EXECUTE" not in audit_types

def test_global_audit_access_requires_admin_and_mfa() -> None:
    client, _ = _make_client()

    alice = client.post("/api/v1/auth/login", json={"user_id": "alice"})
    bob = client.post("/api/v1/auth/login", json={"user_id": "bob"})
    admin_without_mfa = client.post(
        "/api/v1/auth/login", json={"user_id": "admin_no_mfa"}
    )
    admin_with_mfa = client.post(
        "/api/v1/auth/login", json={"user_id": "admin_mfa"}
    )

    assert all(
        response.status_code == 200
        for response in [alice, bob, admin_without_mfa, admin_with_mfa]
    )

    def headers(response):
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    # Analysts can access only their own audit events.
    alice_audit = client.get(
        "/api/v1/audit/events", headers=headers(alice)
    )
    assert alice_audit.status_code == 200
    assert all(event["user_id"] == "alice" for event in alice_audit.json())

    # Admin without MFA cannot access global audit events.
    denied = client.get(
        "/api/v1/audit/events", headers=headers(admin_without_mfa)
    )
    assert denied.status_code == 403

    # Admin with MFA can access global audit events.
    allowed = client.get(
        "/api/v1/audit/events", headers=headers(admin_with_mfa)
    )
    assert allowed.status_code == 200
    assert any(event["user_id"] == "bob" for event in allowed.json())