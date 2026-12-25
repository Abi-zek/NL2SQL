"""End-to-end FastAPI orchestrator tests covering auth, RBAC, validation, approval, replay, and execution."""

from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from nl2sql.config import NL2SQLSettings
from nl2sql.linking import HybridSchemaLinker
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.base import LLMRateLimitError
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


def test_backend_rejects_empty_clarification_and_relinks_with_valid_clarification() -> None:
    client, _ = _make_client()
    hdr = {
        "Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'user_id': 'alice', 'roles': ['analyst']}).json()['access_token']}"
    }

    initial = client.post(
        "/api/v1/queries/submit",
        json={
            "question": "Show total bookings by account type",
            "connection_id": "conn-pg-banking",
        },
        headers=hdr,
    )

    assert initial.status_code == 200
    initial_data = initial.json()
    assert initial_data["status"] == "needs_clarification"

    session_id = initial_data["clarification_session_id"]
    assert session_id

    question_id = initial_data["clarification_questions"][0]["question_id"]
    assert question_id

    bad = client.post(
        "/api/v1/queries/submit",
        json={
            "question": "Show total bookings by account type",
            "connection_id": "conn-pg-banking",
            "clarification_session_id": session_id,
            "clarifications": [
                {"question_id": question_id, "free_text": "   "}
            ],
        },
        headers=hdr,
    )

    assert bad.status_code == 422
    assert "must not be empty" in bad.json()["detail"]

    ok = client.post(
        "/api/v1/queries/submit",
        json={
            "question": "Show total bookings by account type",
            "connection_id": "conn-pg-banking",
            "clarification_session_id": session_id,
            "clarifications": [
                {"question_id": question_id, "free_text": "Active accounts"}
            ],
        },
        headers=hdr,
    )

    assert ok.status_code == 200
    assert ok.json()["status"] == "sql_ready"


def test_backend_caches_pipeline_and_local_embedder_prefers_local_cache(monkeypatch, tmp_path) -> None:
    import backend.main as backend_mod
    from nl2sql.providers.local_embedding import SentenceTransformerEmbeddingProvider

    llm_calls = 0
    emb_calls = 0
    llm_payload = json.dumps(
        {
            "sql": "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
            "parameters": [{"name": "status", "value": "Active", "data_type": "text"}],
            "referenced_tables": ["public.accounts"],
            "referenced_columns": ["public.accounts.account_type", "public.accounts.status"],
            "explanation": {"summary": "Count active accounts by type."},
        }
    )

    def fake_create_llm(_cfg):
        nonlocal llm_calls
        llm_calls += 1
        return MockLLMProvider(responses=[llm_payload, llm_payload])

    def fake_create_emb(_cfg):
        nonlocal emb_calls
        emb_calls += 1
        return HashEmbeddingProvider(dimensions=128)

    monkeypatch.setattr(backend_mod, "create_llm_provider", fake_create_llm)
    monkeypatch.setattr(backend_mod, "create_embedding_provider", fake_create_emb)

    app = create_app(
        settings=NL2SQLSettings(app_db_dsn="", environment="development", require_persistence=False),
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(),
    )
    c = TestClient(app)
    hdr = {"Authorization": f"Bearer {c.post('/api/v1/auth/login', json={'user_id': 'alice', 'roles': ['analyst']}).json()['access_token']}"}
    r1 = c.post("/api/v1/queries/submit", json={"question": "Count Active accounts", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True}, headers=hdr)
    r2 = c.post("/api/v1/queries/submit", json={"question": "Count Active accounts", "connection_id": "conn-pg-banking", "skip_ambiguity_check": True}, headers=hdr)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert emb_calls == 1
    assert llm_calls == 1

    # Verify _load_model checks local_files_only=True first when cache_dir exists
    seen_flags: list[bool] = []

    class DummyST:
        def __init__(self, model_id, device="cpu", cache_folder=None, local_files_only=False):
            seen_flags.append(local_files_only)

    SentenceTransformerEmbeddingProvider._load_model(
        DummyST,
        model_id="intfloat/e5-small-v2",
        device="cpu",
        cache_dir=str(tmp_path),
        local_files_only=False,
    )
    assert seen_flags == [True]

def test_backend_returns_503_when_llm_provider_is_rate_limited(monkeypatch) -> None:
    def rate_limited_run(self, request):
        raise LLMRateLimitError(
            "Rate limit exceeded",
            retry_after="30",
        )

    monkeypatch.setattr(NL2SQLPipeline, "run", rate_limited_run)

    client, _ = _make_client()

    login = client.post(
        "/api/v1/auth/login",
        json={"user_id": "alice", "roles": ["analyst"]},
    )
    assert login.status_code == 200

    headers = {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }

    response = client.post(
        "/api/v1/queries/submit",
        json={
            "question": "Count Active accounts",
            "connection_id": "conn-pg-banking",
            "skip_ambiguity_check": True,
        },
        headers=headers,
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "LLM provider is rate limited. Please retry later."
    )
    assert response.headers["Retry-After"] == "30"
