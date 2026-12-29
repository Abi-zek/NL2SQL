"""PostgreSQL persistence and end-to-end workflow tests against nl2sql_app (and optional live Java /api/execute)."""

from __future__ import annotations

import json
import os
import uuid
from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from nl2sql.config import NL2SQLSettings
from nl2sql.contracts.upstream import Dialect
from nl2sql.db import PostgresApprovalStore, PostgresAuditLogger, PostgresRBACRepository
from nl2sql.linking import HybridSchemaLinker
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from nl2sql.security import RolePolicy
from tests.fixtures.banking_context import make_banking_catalog

pytestmark = pytest.mark.live


def _app_db_dsn() -> str:
    return (
        os.getenv("NL2SQL_APP_DB_DSN")
        or NL2SQLSettings().app_db_dsn
        or "postgresql://postgres@localhost:5432/nl2sql_app"
    )


def _setup_e2e_app(dsn: str, *, use_remote_java: bool) -> tuple[TestClient, str, str]:
    cfg = NL2SQLSettings()
    meta_url = os.getenv("NL2SQL_METADATA_SERVICE_URL", cfg.metadata_service_url)
    internal_token = os.getenv("NL2SQL_METADATA_SERVICE_TOKEN", cfg.metadata_service_token)
    signing_secret = (
        os.getenv("NL2SQL_APPROVAL_SIGNING_SECRET")
        or cfg.approval_signing_secret
        or "integ-test-signing-secret-32-chars!!"
    )
    jwt_secret = cfg.jwt_secret or "e2e-jwt-secret-override-32-bytes!!"

    rbac_repo = PostgresRBACRepository(dsn)
    test_user = f"e2e_user_{uuid.uuid4().hex[:8]}"
    conn_id = "conn-bankcorp"
    rbac_repo.ensure_connection(
        connection_id=conn_id,
        display_name="Bankcorp PostgreSQL",
        dialect=Dialect.POSTGRESQL,
        jdbc_url="jdbc:postgresql://localhost:5432/bankcorp",
    )
    rbac_repo.ensure_user_and_role(
        user_id=test_user,
        username=test_user,
        role=RolePolicy(
            role_name="e2e_analyst",
            allowed_connections={conn_id},
            allowed_tables={"public.accounts", "public.branches"},
            denied_columns={"public.customers.email"},
            can_execute=True,
            max_rows=50,
        ),
    )

    llm_payload = json.dumps(
        {
            "sql": "SELECT a.account_type, COUNT(*) AS cnt FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type ORDER BY cnt DESC LIMIT 5",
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
    retriever = SemanticContextRetriever(embedder, InMemoryVectorStore(dimensions=128), default_top_k=4)
    pipeline = NL2SQLPipeline(llm_provider=MockLLMProvider(responses=[llm_payload]), retriever=retriever)

    settings = NL2SQLSettings(
        require_persistence=True,
        app_db_dsn=dsn,
        metadata_service_url=meta_url,
        metadata_service_token=internal_token,
        approval_signing_secret=signing_secret,
        jwt_secret=jwt_secret,
        max_execution_rows=50,
    )

    def local_stub_executor(envelope):
        return {
            "executionId": "pg-e2e-stub",
            "columns": ["account_type", "cnt"],
            "rows": [{"account_type": "Savings", "cnt": 40427}],
            "rowCount": 1,
            "truncated": False,
            "executionMs": 10,
        }

    app = create_app(
        settings=settings,
        pipeline=pipeline,
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(metadata_version="snap-2").model_copy(
            update={"connection_id": cid}
        ),
        executor_fn=None if use_remote_java else local_stub_executor,
    )
    return TestClient(app), test_user, conn_id


def test_postgres_persistence_rbac_approvals_and_audit() -> None:
    """Verifies durable PostgreSQL persistence in nl2sql_app (auth, query_versions, atomic approvals, audit)."""
    dsn = _app_db_dsn()
    client, test_user, conn_id = _setup_e2e_app(dsn, use_remote_java=False)

    # 1. Default seeded analyst_1 also authenticates against PostgreSQL
    seeded_login = client.post("/api/v1/auth/login", json={"user_id": "analyst_1"})
    assert seeded_login.status_code == 200
    assert "analyst" in seeded_login.json()["roles"]

    # 2. Unregistered user is rejected by PostgreSQL RBAC
    unknown_login = client.post("/api/v1/auth/login", json={"user_id": f"missing_{uuid.uuid4().hex[:6]}"})
    assert unknown_login.status_code == 403

    # 3. Full workflow for test_user
    login = client.post("/api/v1/auth/login", json={"user_id": test_user})
    assert login.status_code == 200
    assert login.json()["roles"] == ["e2e_analyst"]
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    sub = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": conn_id},
        headers=headers,
    )
    assert sub.status_code == 200
    sub_data = sub.json()
    assert sub_data["status"] == "sql_ready"
    qv_id = sub_data["query_version_id"]
    assert PostgresApprovalStore(dsn).get_query_version(qv_id) is not None

    app_resp = client.post(f"/api/v1/queries/{qv_id}/approve", headers=headers)
    assert app_resp.status_code == 200
    approval = app_resp.json()

    exec_resp = client.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": approval["approval_id"],
            "token": approval["token"],
            "connection_id": conn_id,
            "metadata_version": "snap-2",
        },
        headers=headers,
    )
    assert exec_resp.status_code == 200, exec_resp.text
    assert exec_resp.json()["row_count"] >= 1

    # Replay blocked at DB level
    replay = client.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": approval["approval_id"],
            "token": approval["token"],
            "connection_id": conn_id,
            "metadata_version": "snap-2",
        },
        headers=headers,
    )
    assert replay.status_code == 403

    persisted_events = PostgresAuditLogger(dsn).list_events(user_id=test_user)
    event_types = {e.event_type.value for e in persisted_events}
    assert {"AUTH", "QUERY_SUBMIT", "VALIDATE", "PREVIEW", "APPROVE", "EXECUTE", "DENY"}.issubset(event_types)


@pytest.mark.skipif(
    os.getenv("NL2SQL_RUN_JAVA_E2E", "0") != "1",
    reason="Set NL2SQL_RUN_JAVA_E2E=1 when metadata-service is started with matching signing secret.",
)
def test_live_java_execute_e2e() -> None:
    dsn = _app_db_dsn()
    client, test_user, conn_id = _setup_e2e_app(dsn, use_remote_java=True)
    login = client.post("/api/v1/auth/login", json={"user_id": test_user})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    sub = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": conn_id},
        headers=headers,
    ).json()
    qv_id = sub["query_version_id"]
    approval = client.post(f"/api/v1/queries/{qv_id}/approve", headers=headers).json()
    exec_resp = client.post(
        f"/api/v1/queries/{qv_id}/execute",
        json={
            "approval_id": approval["approval_id"],
            "token": approval["token"],
            "connection_id": conn_id,
            "metadata_version": "snap-2",
        },
        headers=headers,
    )
    assert exec_resp.status_code == 200, exec_resp.text
    assert exec_resp.json()["row_count"] == 5
