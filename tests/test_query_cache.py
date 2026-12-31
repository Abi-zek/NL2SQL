"""Unit and FastAPI integration tests for Layer 1 NL->SQL query cache."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Sequence

from fastapi.testclient import TestClient

from backend.main import create_app
from nl2sql.cache import (
    CacheHitType,
    InMemoryQueryCacheStore,
    QueryCacheService,
    normalize_question,
    parameters_match_question,
)
from nl2sql.config import NL2SQLSettings
from nl2sql.contracts.pipeline import ClarificationAnswer, SQLExplanation, SQLParameter
from nl2sql.contracts.upstream import Dialect
from nl2sql.linking import HybridSchemaLinker
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.base import EmbeddingProvider
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from nl2sql.security import RBACPolicyEngine, RolePolicy, UserContext
from tests.fixtures.banking_context import make_banking_catalog


class _FixedEmbeddingProvider(EmbeddingProvider):
    """Deterministic embedding provider for testing strict cosine threshold behavior."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors
        self._dims = 3

    @property
    def model_id(self) -> str:
        return "fixed-test-embedder"

    @property
    def dimensions(self) -> int:
        return self._dims

    def embed_query(self, text: str) -> list[float]:
        norm = normalize_question(text)
        return self._vectors.get(norm, [0.0, 0.0, 1.0])

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


def _sample_user(user_id: str = "alice", roles: list[str] | None = None) -> UserContext:
    return UserContext(user_id=user_id, session_id=f"sess-{user_id}", roles=roles or ["analyst"])


def test_normalize_question_collapses_case_whitespace_and_trailing_punct() -> None:
    assert normalize_question("  Count   ACTIVE accounts by type?! ") == "count active accounts by type"
    assert normalize_question("count active accounts by type.") == "count active accounts by type"
    assert normalize_question('  "Show all loans."  ') == "show all loans"
    assert normalize_question("'Show all loans?'") == "show all loans"


def test_semantic_lookup_blocks_unmatched_filters_on_unparameterized_entry() -> None:
    embedder = _FixedEmbeddingProvider(
        {
            "show all loans": [1.0, 0.0, 0.0],
            "show all closed loans": [0.995, 0.1, 0.0],
            "show all loans above 5000": [0.995, 0.1, 0.0],
            "list every loan": [0.995, 0.1, 0.0],
        }
    )
    store = InMemoryQueryCacheStore()
    cache = QueryCacheService(
        store=store,
        embedder_provider=lambda: embedder,
        semantic_enabled=True,
        semantic_threshold=0.93,
    )
    user = _sample_user()
    cache.store(
        question='"Show all loans."',
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        sql="SELECT * FROM public.loans LIMIT 100",
        parameters=[],
        explanation=SQLExplanation(summary="List all loans", tables_used=["public.loans"]),
        referenced_tables=["public.loans"],
        referenced_columns=[],
        user=user,
    )

    # Genuine paraphrase without added filters -> SEMANTIC HIT
    hit = cache.lookup(
        question="List every loan",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        user=user,
    )
    assert hit is not None
    assert hit.hit_type == CacheHitType.SEMANTIC

    # Added status filter not present in cached question -> MISS
    assert (
        cache.lookup(
            question="Show all closed loans",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=user,
        )
        is None
    )

    # Added numeric filter not present in cached question -> MISS
    assert (
        cache.lookup(
            question="Show all loans above 5000",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=user,
        )
        is None
    )


def test_parameters_match_question_blocks_stale_filter_values() -> None:
    params = [SQLParameter(name="status", value="Active", data_type="text")]
    assert parameters_match_question(params, "Show me all active accounts") is True
    assert parameters_match_question(params, "Show me all closed accounts") is False

    num_params = [SQLParameter(name="min_balance", value=5000, data_type="numeric")]
    assert parameters_match_question(num_params, "accounts with balance > 5000") is True
    assert parameters_match_question(num_params, "accounts with balance > 1000") is False


def test_cache_exact_hit_and_scope_isolation() -> None:
    store = InMemoryQueryCacheStore()
    cache = QueryCacheService(store=store, semantic_enabled=False, ttl_seconds=3600)
    rbac = RBACPolicyEngine()
    rbac.register_policy(RolePolicy(role_name="analyst", allowed_connections={"*"}, allowed_tables={"*"}))
    rbac.register_policy(
        RolePolicy(
            role_name="restricted",
            allowed_connections={"*"},
            allowed_tables={"public.accounts"},
            denied_columns={"public.accounts.balance"},
        )
    )
    analyst = _sample_user("alice", ["analyst"])
    bob = _sample_user("bob", ["analyst"])
    restricted = _sample_user("carol", ["restricted"])

    cache.store(
        question="Count Active accounts by type",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        sql="SELECT a.account_type, COUNT(*) FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
        parameters=[SQLParameter(name="status", value="Active", data_type="text")],
        explanation=SQLExplanation(summary="Count active accounts", tables_used=["public.accounts"]),
        referenced_tables=["public.accounts"],
        referenced_columns=["public.accounts.account_type", "public.accounts.status"],
        user=analyst,
        rbac_engine=rbac,
    )

    # Different user with same RBAC scope & normalized question -> EXACT HIT
    hit = cache.lookup(
        question="  count active   accounts by type? ",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        user=bob,
        rbac_engine=rbac,
    )
    assert hit is not None
    assert hit.hit_type == CacheHitType.EXACT
    assert hit.similarity == 1.0
    assert hit.entry.hit_count == 1

    # Different metadata_version -> MISS
    assert (
        cache.lookup(
            question="Count Active accounts by type",
            connection_id="conn-pg-banking",
            metadata_version="v2",
            dialect=Dialect.POSTGRESQL,
            user=bob,
            rbac_engine=rbac,
        )
        is None
    )

    # Different RBAC scope -> MISS
    assert (
        cache.lookup(
            question="Count Active accounts by type",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=restricted,
            rbac_engine=rbac,
        )
        is None
    )

    # Different clarifications -> MISS
    assert (
        cache.lookup(
            question="Count Active accounts by type",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=bob,
            rbac_engine=rbac,
            clarifications=[ClarificationAnswer(question_id="q1", free_text="Only savings")],
        )
        is None
    )


def test_cache_ttl_expiration() -> None:
    store = InMemoryQueryCacheStore()
    cache = QueryCacheService(store=store, semantic_enabled=False, ttl_seconds=60)
    user = _sample_user()
    entry = cache.store(
        question="Count accounts",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        sql="SELECT COUNT(*) FROM public.accounts LIMIT 1",
        parameters=[],
        explanation=None,
        referenced_tables=["public.accounts"],
        referenced_columns=[],
        user=user,
    )
    assert entry is not None
    future = datetime.now(timezone.utc) + timedelta(seconds=120)
    assert store.get_exact(entry.cache_key, now=future) is None


def test_semantic_lookup_strict_threshold_and_param_guard() -> None:
    embedder = _FixedEmbeddingProvider(
        {
            "count active accounts by account type": [1.0, 0.0, 0.0],
            # Very similar (~0.995), same filter value -> should HIT
            "show count of active accounts grouped by account type": [0.995, 0.1, 0.0],
            # Very similar (~0.995), DIFFERENT filter value ("closed" != "active") -> must MISS
            "count closed accounts by account type": [0.995, 0.1, 0.0],
            # Below 0.95 threshold (~0.80) -> must MISS
            "list total balances": [0.8, 0.6, 0.0],
        }
    )
    store = InMemoryQueryCacheStore()
    cache = QueryCacheService(
        store=store,
        embedder_provider=lambda: embedder,
        semantic_enabled=True,
        semantic_threshold=0.95,
    )
    user = _sample_user()
    cache.store(
        question="Count active accounts by account type",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        sql="SELECT a.account_type, COUNT(*) FROM public.accounts a WHERE a.status = :status GROUP BY a.account_type LIMIT 20",
        parameters=[SQLParameter(name="status", value="Active", data_type="text")],
        explanation=SQLExplanation(summary="Count active accounts", tables_used=["public.accounts"]),
        referenced_tables=["public.accounts"],
        referenced_columns=["public.accounts.account_type", "public.accounts.status"],
        user=user,
    )

    hit = cache.lookup(
        question="Show count of active accounts grouped by account type?",
        connection_id="conn-pg-banking",
        metadata_version="v1",
        dialect=Dialect.POSTGRESQL,
        user=user,
    )
    assert hit is not None
    assert hit.hit_type == CacheHitType.SEMANTIC
    assert hit.similarity >= 0.95

    # Must reject because 'Active' is not in the new question ('closed')
    assert (
        cache.lookup(
            question="Count closed accounts by account type",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=user,
        )
        is None
    )

    # Below threshold
    assert (
        cache.lookup(
            question="List total balances",
            connection_id="conn-pg-banking",
            metadata_version="v1",
            dialect=Dialect.POSTGRESQL,
            user=user,
        )
        is None
    )


def test_backend_submit_cache_hit_fresh_approval_and_flag_invalidation() -> None:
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
    # Only 2 LLM responses provided; 3 requests succeed because #2 is served from cache.
    mock_llm = MockLLMProvider(responses=[llm_payload, llm_payload])
    embedder = HashEmbeddingProvider(dimensions=128)
    retriever = SemanticContextRetriever(embedder, InMemoryVectorStore(dimensions=128), default_top_k=4)
    pipeline = NL2SQLPipeline(llm_provider=mock_llm, retriever=retriever)

    cache = QueryCacheService(
        store=InMemoryQueryCacheStore(),
        embedder_provider=lambda: embedder,
        enabled=True,
        semantic_enabled=True,
        semantic_threshold=0.95,
    )

    executed_sqls: list[str] = []

    def fake_executor(envelope):
        executed_sqls.append(envelope.sql)
        return {
            "executionId": "exec-cache-1",
            "columns": ["account_type", "cnt"],
            "rows": [{"account_type": "Savings", "cnt": 10}],
            "rowCount": 1,
            "truncated": False,
            "executionMs": 5,
        }

    app = create_app(
        settings=NL2SQLSettings(
            app_db_dsn="",
            environment="development",
            require_persistence=False,
            query_cache_enabled=True,
        ),
        pipeline=pipeline,
        query_cache=cache,
        schema_linker=HybridSchemaLinker(),
        catalog_provider=lambda cid: make_banking_catalog(),
        executor_fn=fake_executor,
        development_users={
            "alice": {"roles": ["analyst", "admin"], "mfa_verified": True},
            "bob": {"roles": ["analyst"], "mfa_verified": False},
        },
    )
    client = TestClient(app)
    alice_bearer = {"Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'user_id': 'alice'}).json()['access_token']}"}
    bob_bearer = {"Authorization": f"Bearer {client.post('/api/v1/auth/login', json={'user_id': 'bob'}).json()['access_token']}"}

    # 1st request: cache MISS (calls LLM #1)
    r1 = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": "conn-pg-banking"},
        headers=alice_bearer,
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "sql_ready"
    assert d1["cache_hit"] is False
    assert len(mock_llm.calls) == 1

    # 2nd request (same role via bob? bob has only analyst, alice has analyst+admin -> different role hash)
    # Ask with alice using slightly different casing/whitespace -> EXACT HIT (LLM NOT called)
    r2 = client.post(
        "/api/v1/queries/submit",
        json={"question": "  count active  accounts by account_type? ", "connection_id": "conn-pg-banking"},
        headers=alice_bearer,
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["status"] == "sql_ready"
    assert d2["cache_hit"] is True
    assert d2["cache_hit_type"] == "exact"
    assert d2["query_version_id"] != d1["query_version_id"]
    assert len(mock_llm.calls) == 1

    # Fresh approval & execution must still work on cached query_version_id
    appr = client.post(f"/api/v1/queries/{d2['query_version_id']}/approve", headers=alice_bearer)
    assert appr.status_code == 200
    ex = client.post(
        f"/api/v1/queries/{d2['query_version_id']}/execute",
        json={
            "approval_id": appr.json()["approval_id"],
            "token": appr.json()["token"],
            "connection_id": "conn-pg-banking",
            "metadata_version": "banking-v1.0",
        },
        headers=alice_bearer,
    )
    assert ex.status_code == 200
    assert len(executed_sqls) == 1

    # Audit log must record CACHE_HIT
    events = client.get("/api/v1/audit/events?event_type=CACHE_HIT", headers=alice_bearer)
    assert events.status_code == 200
    assert len(events.json()) == 1
    assert events.json()[0]["details"]["hit_type"] == "exact"

    # Bob has a different role set than Alice -> cache miss (calls LLM #2)
    r_bob = client.post(
        "/api/v1/queries/submit",
        json={"question": "Count Active accounts by account_type", "connection_id": "conn-pg-banking"},
        headers=bob_bearer,
    )
    assert r_bob.status_code == 200
    assert r_bob.json()["cache_hit"] is False
    assert len(mock_llm.calls) == 2

    # Flagging alice's query invalidates the cache entry
    flag = client.post(
        f"/api/v1/queries/{d2['query_version_id']}/flag",
        json={"category": "WRONG_RESULTS", "comment": "Bad filter"},
        headers=alice_bearer,
    )
    assert flag.status_code == 200
    assert (
        cache.lookup(
            question="Count Active accounts by account_type",
            connection_id="conn-pg-banking",
            metadata_version="banking-v1.0",
            dialect=Dialect.POSTGRESQL,
            user=_sample_user("alice", ["analyst", "admin"]),
            rbac_engine=None,
        )
        is None
    )
