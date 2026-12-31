"""Layer 1 NL->SQL query cache with exact normalized and semantic vector lookup.

Design invariants:
- Caches validated, parameterized SQL artifacts (never QueryVersion IDs, approvals,
  HMAC tokens, sessions, or user IDs).
- Scopes every lookup by connection_id, metadata_version, dialect, clarifications,
  few-shot examples, RBAC scope digest, model_id, and prompt_version.
- Semantic matches MUST exceed a strict cosine similarity threshold (>= 0.95 by default)
  AND pass `parameters_match_question()` so stale filter values are never reused.
- Callers must still run independent ExecutionPolicyValidator + fresh approval
  registration on every cache hit.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import json
import logging
import re
import threading
from typing import Any, Callable

import numpy as np
from pydantic import BaseModel, Field
import sqlglot
from sqlglot.errors import ParseError

from nl2sql.contracts.pipeline import (
    ClarificationAnswer,
    FewShotExample,
    SQLExplanation,
    SQLParameter,
)
from nl2sql.contracts.upstream import Dialect
from nl2sql.providers.base import EmbeddingProvider
from nl2sql.security.rbac import RBACPolicyEngine, UserContext

logger = logging.getLogger(__name__)

_SQLGLOT_DIALECT: dict[Dialect, str] = {
    Dialect.POSTGRESQL: "postgres",
    Dialect.REDSHIFT: "redshift",
    Dialect.TSQL: "tsql",
    Dialect.DATABRICKS: "databricks",
}

_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_PUNCT_RE = re.compile(r"[\s.?!,;]+$")
_WRAPPING_QUOTES_RE = re.compile(r"""^["']+|["']+$""")
_NUMERIC_TOKEN_RE = re.compile(r"(?<!\w)\d+(?:,\d{3})*(?:\.\d+)?(?!\w)")
_FILTER_QUALIFIER_WORDS = frozenset({
    "active", "inactive", "closed", "open", "pending", "approved", "rejected",
    "resolved", "blocked", "defaulted", "paid", "unpaid", "overdue", "late",
    "fraud", "fraudulent", "deposit", "deposits", "withdrawal", "withdrawals",
    "savings", "checking", "current", "credit", "debit", "frozen", "suspended",
    "completed", "failed", "cancelled", "canceled", "expired", "disputed",
})


class CacheHitType(str, Enum):
    EXACT = "exact"
    SEMANTIC = "semantic"


class QueryCacheEntry(BaseModel):
    """Cached validated SQL generation artifact."""

    cache_key: str
    scope_hash: str
    connection_id: str
    metadata_version: str
    dialect: str
    question_raw: str
    question_norm: str
    sql: str
    canonical_sql: str = ""
    parameters: list[SQLParameter] = Field(default_factory=list)
    explanation: SQLExplanation | None = None
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: list[str] = Field(default_factory=list)
    hit_count: int = 0
    invalidated: bool = False
    invalidation_reason: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc) + timedelta(seconds=86400)
    )


class CacheLookupResult(BaseModel):
    """Match returned by QueryCacheService.lookup()."""

    entry: QueryCacheEntry
    hit_type: CacheHitType
    similarity: float = 1.0


def normalize_question(question: str) -> str:
    """Normalize a natural-language question for exact cache matching."""
    cleaned = _WHITESPACE_RE.sub(" ", (question or "").strip())
    cleaned = _WRAPPING_QUOTES_RE.sub("", cleaned).strip().lower()
    cleaned = _TRAILING_PUNCT_RE.sub("", cleaned).strip()
    return _WRAPPING_QUOTES_RE.sub("", cleaned).strip()


def _extract_filter_tokens(question_norm: str) -> set[str]:
    """Extract numeric literals and common status/type qualifiers from a normalized question."""
    tokens = {m.replace(",", "") for m in _NUMERIC_TOKEN_RE.findall(question_norm)}
    for word in re.findall(r"[a-z]+", question_norm):
        if word in _FILTER_QUALIFIER_WORDS:
            tokens.add(word)
    return tokens


def question_adds_unmatched_filters(cached_question: str, new_question: str) -> bool:
    """Return True if new_question introduces numeric or status filters absent from cached_question."""
    cached_tokens = _extract_filter_tokens(normalize_question(cached_question))
    new_tokens = _extract_filter_tokens(normalize_question(new_question))
    return bool(new_tokens - cached_tokens)


def canonicalize_sql(sql: str, dialect: Dialect) -> str:
    """Normalize SQL via SQLGlot AST when possible, else collapse whitespace."""
    raw = (sql or "").strip()
    if not raw:
        return ""
    dialect_name = _SQLGLOT_DIALECT.get(dialect, "postgres")
    try:
        parsed = sqlglot.parse_one(raw, read=dialect_name)
        return parsed.sql(dialect=dialect_name, normalize=True)
    except (ParseError, Exception):
        return _WHITESPACE_RE.sub(" ", raw).lower()


def _hash_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_rbac_scope_hash(user: UserContext, rbac_engine: RBACPolicyEngine | None = None) -> str:
    """Compute a deterministic digest of the user's effective RBAC role scope."""
    sorted_roles = sorted({r.lower() for r in user.roles})
    policy_snapshot: list[dict[str, Any]] = []
    if rbac_engine is not None:
        for role_name in sorted_roles:
            policy = rbac_engine._policies.get(role_name)
            if policy is not None:
                policy_snapshot.append(
                    {
                        "role": role_name,
                        "allowed_connections": sorted(policy.allowed_connections),
                        "allowed_schemas": sorted(policy.allowed_schemas),
                        "allowed_tables": sorted(policy.allowed_tables),
                        "denied_schemas": sorted(policy.denied_schemas),
                        "denied_tables": sorted(policy.denied_tables),
                        "denied_columns": sorted(policy.denied_columns),
                        "can_execute": policy.can_execute,
                    }
                )
    return _hash_json({"roles": sorted_roles, "policies": policy_snapshot})


def compute_scope_hash(
    *,
    connection_id: str,
    metadata_version: str,
    dialect: Dialect,
    rbac_scope_hash: str,
    clarifications: list[ClarificationAnswer] | None = None,
    few_shot_examples: list[FewShotExample] | None = None,
    skip_ambiguity_check: bool = False,
    model_id: str = "",
    prompt_version: str = "v1",
) -> str:
    """Hash all non-question context that must match for safe cache reuse."""
    clar_payload = sorted(
        [
            {
                "question_id": c.question_id,
                "selected_option": c.selected_option or "",
                "free_text": c.free_text or "",
            }
            for c in (clarifications or [])
        ],
        key=lambda item: (item["question_id"], item["selected_option"], item["free_text"]),
    )
    few_shot_payload = sorted(
        [
            {
                "example_id": ex.example_id,
                "question": ex.question,
                "sql": ex.sql,
                "dialect": ex.dialect.value,
            }
            for ex in (few_shot_examples or [])
        ],
        key=lambda item: item["example_id"],
    )
    return _hash_json(
        {
            "connection_id": connection_id,
            "metadata_version": metadata_version,
            "dialect": dialect.value,
            "rbac_scope_hash": rbac_scope_hash,
            "clarifications": clar_payload,
            "few_shot_examples": few_shot_payload,
            "skip_ambiguity_check": bool(skip_ambiguity_check),
            "model_id": model_id,
            "prompt_version": prompt_version,
        }
    )


def compute_cache_key(*, scope_hash: str, question_norm: str) -> str:
    """Compute exact cache key binding scope_hash and normalized question."""
    return _hash_json({"scope_hash": scope_hash, "question_norm": question_norm})


def parameters_match_question(parameters: list[SQLParameter], question: str) -> bool:
    """Guard for semantic cache hits: ensure every cached literal value appears in the new question.

    This prevents returning a cached query with `WHERE status = 'Active'` when a user asks a
    semantically similar question like "Show closed accounts".
    """
    if not parameters:
        return True
    q_lower = normalize_question(question)
    for param in parameters:
        val = param.value
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            token = str(val)
            if not re.search(rf"(?<!\w){re.escape(token)}(?!\w)", q_lower):
                return False
            continue
        text = str(val).strip().lower()
        if not text:
            continue
        # Handle SQL LIKE wildcards (e.g. '%savings%') by checking the core literal token.
        core = text.strip("%").strip()
        if not core:
            return False
        if core not in q_lower:
            return False
    return True


def _normalize_vec(vec: list[float]) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0.0 else arr


class InMemoryQueryCacheStore:
    """Thread-safe in-memory cache store with optional cosine semantic search."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, QueryCacheEntry] = {}
        self._embeddings: dict[str, np.ndarray] = {}

    def get_exact(self, cache_key: str, *, now: datetime | None = None) -> QueryCacheEntry | None:
        ts = now or datetime.now(timezone.utc)
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is None or entry.invalidated or entry.expires_at <= ts:
                return None
            updated = entry.model_copy(update={"hit_count": entry.hit_count + 1})
            self._entries[cache_key] = updated
            return updated

    def search_semantic(
        self,
        scope_hash: str,
        query_embedding: list[float],
        *,
        threshold: float = 0.95,
        now: datetime | None = None,
        limit: int = 5,
    ) -> list[tuple[QueryCacheEntry, float]]:
        ts = now or datetime.now(timezone.utc)
        q_vec = _normalize_vec(query_embedding)
        matches: list[tuple[QueryCacheEntry, float]] = []
        with self._lock:
            for key, entry in self._entries.items():
                if entry.scope_hash != scope_hash or entry.invalidated or entry.expires_at <= ts:
                    continue
                stored = self._embeddings.get(key)
                if stored is None or stored.shape != q_vec.shape:
                    continue
                sim = float(np.dot(q_vec, stored))
                if sim >= threshold:
                    matches.append((entry, round(sim, 6)))
        matches.sort(key=lambda pair: pair[1], reverse=True)
        return matches[:limit]

    def increment_hit(self, cache_key: str) -> None:
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is not None:
                self._entries[cache_key] = entry.model_copy(update={"hit_count": entry.hit_count + 1})

    def put(self, entry: QueryCacheEntry, *, embedding: list[float] | None = None) -> None:
        with self._lock:
            self._entries[entry.cache_key] = entry
            if embedding is not None:
                self._embeddings[entry.cache_key] = _normalize_vec(embedding)

    def invalidate_by_sql(
        self,
        connection_id: str,
        sql_text: str,
        canonical_sql: str,
        reason: str = "",
    ) -> int:
        raw_norm = _WHITESPACE_RE.sub(" ", (sql_text or "").strip())
        count = 0
        with self._lock:
            for key, entry in list(self._entries.items()):
                if entry.connection_id != connection_id or entry.invalidated:
                    continue
                entry_raw = _WHITESPACE_RE.sub(" ", entry.sql.strip())
                if entry_raw == raw_norm or (canonical_sql and entry.canonical_sql == canonical_sql):
                    self._entries[key] = entry.model_copy(
                        update={"invalidated": True, "invalidation_reason": reason or "Flagged by user"}
                    )
                    count += 1
        return count


class PostgresQueryCacheStore:
    """PostgreSQL (+ optional pgvector) store for `query_cache` in `nl2sql_app`."""

    def __init__(self, dsn: str, *, dimensions: int = 384) -> None:
        if not dsn.strip():
            raise ValueError("PostgresQueryCacheStore requires a non-empty DSN.")
        self._dsn = dsn
        self._dimensions = dimensions
        self._init_lock = threading.Lock()
        self._initialized = False
        self._vector_enabled = False

    def _connect(self, *, with_vector: bool = False):
        import psycopg

        conn = psycopg.connect(self._dsn)
        if with_vector and self._vector_enabled:
            try:
                from pgvector.psycopg import register_vector

                register_vector(conn)
            except Exception:
                pass
        return conn

    def _ensure_schema(self) -> None:
        if self._initialized:
            return
        with self._init_lock:
            if self._initialized:
                return
            has_vector = False
            with self._connect() as conn:
                with conn.cursor() as cur:
                    try:
                        cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                        conn.commit()
                        has_vector = True
                    except Exception as exc:
                        conn.rollback()
                        logger.warning(
                            "pgvector extension unavailable for query_cache; using exact-only mode: %s",
                            exc,
                        )

                    if has_vector:
                        cur.execute(
                            f"""
                            CREATE TABLE IF NOT EXISTS query_cache (
                                cache_key CHAR(64) PRIMARY KEY,
                                scope_hash CHAR(64) NOT NULL,
                                connection_id VARCHAR(128) NOT NULL,
                                metadata_version VARCHAR(128) NOT NULL,
                                dialect VARCHAR(32) NOT NULL,
                                question_raw TEXT NOT NULL,
                                question_norm TEXT NOT NULL,
                                sql_text TEXT NOT NULL,
                                canonical_sql TEXT NOT NULL DEFAULT '',
                                parameters_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                                explanation_json JSONB,
                                referenced_tables TEXT[] NOT NULL DEFAULT '{{}}',
                                referenced_columns TEXT[] NOT NULL DEFAULT '{{}}',
                                embedding vector({self._dimensions}),
                                hit_count INTEGER NOT NULL DEFAULT 0,
                                invalidated BOOLEAN NOT NULL DEFAULT FALSE,
                                invalidation_reason TEXT,
                                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                                expires_at TIMESTAMPTZ NOT NULL
                            );
                            """
                        )
                    else:
                        cur.execute(
                            """
                            CREATE TABLE IF NOT EXISTS query_cache (
                                cache_key CHAR(64) PRIMARY KEY,
                                scope_hash CHAR(64) NOT NULL,
                                connection_id VARCHAR(128) NOT NULL,
                                metadata_version VARCHAR(128) NOT NULL,
                                dialect VARCHAR(32) NOT NULL,
                                question_raw TEXT NOT NULL,
                                question_norm TEXT NOT NULL,
                                sql_text TEXT NOT NULL,
                                canonical_sql TEXT NOT NULL DEFAULT '',
                                parameters_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                                explanation_json JSONB,
                                referenced_tables TEXT[] NOT NULL DEFAULT '{}',
                                referenced_columns TEXT[] NOT NULL DEFAULT '{}',
                                hit_count INTEGER NOT NULL DEFAULT 0,
                                invalidated BOOLEAN NOT NULL DEFAULT FALSE,
                                invalidation_reason TEXT,
                                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                                expires_at TIMESTAMPTZ NOT NULL
                            );
                            """
                        )
                    cur.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_query_cache_scope_active
                            ON query_cache (scope_hash, expires_at DESC)
                            WHERE invalidated = FALSE;
                        """
                    )
                    cur.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_query_cache_conn_canonical
                            ON query_cache (connection_id, canonical_sql)
                            WHERE invalidated = FALSE;
                        """
                    )
                conn.commit()
            self._vector_enabled = has_vector
            self._initialized = True

    @staticmethod
    def _row_to_entry(row: tuple[Any, ...]) -> QueryCacheEntry:
        (
            cache_key,
            scope_hash,
            connection_id,
            metadata_version,
            dialect,
            question_raw,
            question_norm,
            sql_text,
            canonical_sql,
            parameters_json,
            explanation_json,
            referenced_tables,
            referenced_columns,
            hit_count,
            invalidated,
            invalidation_reason,
            created_at,
            expires_at,
        ) = row
        params_raw = parameters_json if isinstance(parameters_json, list) else json.loads(parameters_json or "[]")
        expl_raw = (
            explanation_json
            if isinstance(explanation_json, dict)
            else (json.loads(explanation_json) if explanation_json else None)
        )
        return QueryCacheEntry(
            cache_key=str(cache_key).strip(),
            scope_hash=str(scope_hash).strip(),
            connection_id=connection_id,
            metadata_version=metadata_version,
            dialect=dialect,
            question_raw=question_raw,
            question_norm=question_norm,
            sql=sql_text,
            canonical_sql=canonical_sql or "",
            parameters=[SQLParameter(**p) for p in params_raw],
            explanation=SQLExplanation(**expl_raw) if expl_raw else None,
            referenced_tables=list(referenced_tables or []),
            referenced_columns=list(referenced_columns or []),
            hit_count=int(hit_count or 0),
            invalidated=bool(invalidated),
            invalidation_reason=invalidation_reason,
            created_at=created_at,
            expires_at=expires_at,
        )

    def get_exact(self, cache_key: str, *, now: datetime | None = None) -> QueryCacheEntry | None:
        self._ensure_schema()
        ts = now or datetime.now(timezone.utc)
        sql = """
            UPDATE query_cache
            SET hit_count = hit_count + 1
            WHERE cache_key = %s
              AND invalidated = FALSE
              AND expires_at > %s
            RETURNING
                cache_key, scope_hash, connection_id, metadata_version, dialect,
                question_raw, question_norm, sql_text, canonical_sql,
                parameters_json, explanation_json, referenced_tables, referenced_columns,
                hit_count, invalidated, invalidation_reason, created_at, expires_at;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (cache_key, ts))
                row = cur.fetchone()
            conn.commit()
        return self._row_to_entry(row) if row is not None else None

    def search_semantic(
        self,
        scope_hash: str,
        query_embedding: list[float],
        *,
        threshold: float = 0.95,
        now: datetime | None = None,
        limit: int = 5,
    ) -> list[tuple[QueryCacheEntry, float]]:
        self._ensure_schema()
        if not self._vector_enabled:
            return []
        ts = now or datetime.now(timezone.utc)
        sql = """
            SELECT
                cache_key, scope_hash, connection_id, metadata_version, dialect,
                question_raw, question_norm, sql_text, canonical_sql,
                parameters_json, explanation_json, referenced_tables, referenced_columns,
                hit_count, invalidated, invalidation_reason, created_at, expires_at,
                1 - (embedding <=> %s::vector) AS similarity
            FROM query_cache
            WHERE scope_hash = %s
              AND invalidated = FALSE
              AND expires_at > %s
              AND embedding IS NOT NULL
              AND (1 - (embedding <=> %s::vector)) >= %s
            ORDER BY embedding <=> %s::vector ASC
            LIMIT %s;
        """
        params = (query_embedding, scope_hash, ts, query_embedding, threshold, query_embedding, limit)
        with self._connect(with_vector=True) as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
        return [(self._row_to_entry(row[:-1]), round(float(row[-1]), 6)) for row in rows]

    def increment_hit(self, cache_key: str) -> None:
        self._ensure_schema()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE query_cache SET hit_count = hit_count + 1 WHERE cache_key = %s;",
                    (cache_key,),
                )
            conn.commit()

    def put(self, entry: QueryCacheEntry, *, embedding: list[float] | None = None) -> None:
        self._ensure_schema()
        params_json = json.dumps([p.model_dump() for p in entry.parameters], default=str)
        expl_json = json.dumps(entry.explanation.model_dump(), default=str) if entry.explanation else None
        if self._vector_enabled:
            sql = """
                INSERT INTO query_cache (
                    cache_key, scope_hash, connection_id, metadata_version, dialect,
                    question_raw, question_norm, sql_text, canonical_sql,
                    parameters_json, explanation_json, referenced_tables, referenced_columns,
                    embedding, hit_count, invalidated, invalidation_reason, created_at, expires_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s,
                    %s, 0, FALSE, NULL, %s, %s
                )
                ON CONFLICT (cache_key) DO UPDATE SET
                    question_raw = EXCLUDED.question_raw,
                    sql_text = EXCLUDED.sql_text,
                    canonical_sql = EXCLUDED.canonical_sql,
                    parameters_json = EXCLUDED.parameters_json,
                    explanation_json = EXCLUDED.explanation_json,
                    referenced_tables = EXCLUDED.referenced_tables,
                    referenced_columns = EXCLUDED.referenced_columns,
                    embedding = EXCLUDED.embedding,
                    invalidated = FALSE,
                    invalidation_reason = NULL,
                    created_at = EXCLUDED.created_at,
                    expires_at = EXCLUDED.expires_at;
            """
            with self._connect(with_vector=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        sql,
                        (
                            entry.cache_key,
                            entry.scope_hash,
                            entry.connection_id,
                            entry.metadata_version,
                            entry.dialect,
                            entry.question_raw,
                            entry.question_norm,
                            entry.sql,
                            entry.canonical_sql,
                            params_json,
                            expl_json,
                            entry.referenced_tables,
                            entry.referenced_columns,
                            embedding,
                            entry.created_at,
                            entry.expires_at,
                        ),
                    )
                conn.commit()
        else:
            sql = """
                INSERT INTO query_cache (
                    cache_key, scope_hash, connection_id, metadata_version, dialect,
                    question_raw, question_norm, sql_text, canonical_sql,
                    parameters_json, explanation_json, referenced_tables, referenced_columns,
                    hit_count, invalidated, invalidation_reason, created_at, expires_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s,
                    0, FALSE, NULL, %s, %s
                )
                ON CONFLICT (cache_key) DO UPDATE SET
                    question_raw = EXCLUDED.question_raw,
                    sql_text = EXCLUDED.sql_text,
                    canonical_sql = EXCLUDED.canonical_sql,
                    parameters_json = EXCLUDED.parameters_json,
                    explanation_json = EXCLUDED.explanation_json,
                    referenced_tables = EXCLUDED.referenced_tables,
                    referenced_columns = EXCLUDED.referenced_columns,
                    invalidated = FALSE,
                    invalidation_reason = NULL,
                    created_at = EXCLUDED.created_at,
                    expires_at = EXCLUDED.expires_at;
            """
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        sql,
                        (
                            entry.cache_key,
                            entry.scope_hash,
                            entry.connection_id,
                            entry.metadata_version,
                            entry.dialect,
                            entry.question_raw,
                            entry.question_norm,
                            entry.sql,
                            entry.canonical_sql,
                            params_json,
                            expl_json,
                            entry.referenced_tables,
                            entry.referenced_columns,
                            entry.created_at,
                            entry.expires_at,
                        ),
                    )
                conn.commit()

    def invalidate_by_sql(
        self,
        connection_id: str,
        sql_text: str,
        canonical_sql: str,
        reason: str = "",
    ) -> int:
        self._ensure_schema()
        sql = """
            UPDATE query_cache
            SET invalidated = TRUE, invalidation_reason = %s
            WHERE connection_id = %s
              AND invalidated = FALSE
              AND (sql_text = %s OR (canonical_sql <> '' AND canonical_sql = %s));
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (reason or "Flagged by user", connection_id, sql_text, canonical_sql))
                count = cur.rowcount or 0
            conn.commit()
        return count


class QueryCacheService:
    """Orchestrates exact normalized + strict semantic Layer 1 NL->SQL caching."""

    def __init__(
        self,
        *,
        store: InMemoryQueryCacheStore | PostgresQueryCacheStore,
        embedder_provider: Callable[[], EmbeddingProvider] | None = None,
        enabled: bool = True,
        semantic_enabled: bool = True,
        semantic_threshold: float = 0.95,
        ttl_seconds: int = 86400,
        prompt_version: str = "v1",
    ) -> None:
        self._store = store
        self._embedder_provider = embedder_provider
        self._enabled = enabled
        self._semantic_enabled = semantic_enabled
        self._semantic_threshold = semantic_threshold
        self._ttl_seconds = max(60, ttl_seconds)
        self._prompt_version = prompt_version

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _embed_query(self, question_norm: str) -> list[float] | None:
        if not self._semantic_enabled or self._embedder_provider is None:
            return None
        try:
            embedder = self._embedder_provider()
            return embedder.embed_query(question_norm)
        except Exception as exc:
            logger.warning("Query cache embedding failed; skipping semantic lookup/index: %s", exc)
            return None

    def lookup(
        self,
        *,
        question: str,
        connection_id: str,
        metadata_version: str,
        dialect: Dialect,
        user: UserContext,
        rbac_engine: RBACPolicyEngine | None = None,
        clarifications: list[ClarificationAnswer] | None = None,
        few_shot_examples: list[FewShotExample] | None = None,
        skip_ambiguity_check: bool = False,
        model_id: str = "",
    ) -> CacheLookupResult | None:
        if not self._enabled:
            return None
        question_norm = normalize_question(question)
        if not question_norm:
            return None

        rbac_hash = compute_rbac_scope_hash(user, rbac_engine)
        scope_hash = compute_scope_hash(
            connection_id=connection_id,
            metadata_version=metadata_version,
            dialect=dialect,
            rbac_scope_hash=rbac_hash,
            clarifications=clarifications,
            few_shot_examples=few_shot_examples,
            skip_ambiguity_check=skip_ambiguity_check,
            model_id=model_id,
            prompt_version=self._prompt_version,
        )
        cache_key = compute_cache_key(scope_hash=scope_hash, question_norm=question_norm)

        # 1. Exact normalized match
        exact = self._store.get_exact(cache_key)
        if exact is not None:
            return CacheLookupResult(entry=exact, hit_type=CacheHitType.EXACT, similarity=1.0)

        # 2. Strict semantic match with parameter safety guard
        if self._semantic_enabled:
            q_vec = self._embed_query(question_norm)
            if q_vec is not None:
                candidates = self._store.search_semantic(
                    scope_hash,
                    q_vec,
                    threshold=self._semantic_threshold,
                )
                for candidate, similarity in candidates:
                    if not parameters_match_question(candidate.parameters, question):
                        continue
                    if question_adds_unmatched_filters(candidate.question_norm, question_norm):
                        continue
                    self._store.increment_hit(candidate.cache_key)
                    return CacheLookupResult(
                        entry=candidate,
                        hit_type=CacheHitType.SEMANTIC,
                        similarity=similarity,
                    )
        return None

    def store(
        self,
        *,
        question: str,
        connection_id: str,
        metadata_version: str,
        dialect: Dialect,
        sql: str,
        parameters: list[SQLParameter],
        explanation: SQLExplanation | None,
        referenced_tables: list[str],
        referenced_columns: list[str],
        user: UserContext,
        rbac_engine: RBACPolicyEngine | None = None,
        clarifications: list[ClarificationAnswer] | None = None,
        few_shot_examples: list[FewShotExample] | None = None,
        skip_ambiguity_check: bool = False,
        model_id: str = "",
    ) -> QueryCacheEntry | None:
        if not self._enabled:
            return None
        question_norm = normalize_question(question)
        if not question_norm:
            return None

        rbac_hash = compute_rbac_scope_hash(user, rbac_engine)
        scope_hash = compute_scope_hash(
            connection_id=connection_id,
            metadata_version=metadata_version,
            dialect=dialect,
            rbac_scope_hash=rbac_hash,
            clarifications=clarifications,
            few_shot_examples=few_shot_examples,
            skip_ambiguity_check=skip_ambiguity_check,
            model_id=model_id,
            prompt_version=self._prompt_version,
        )
        cache_key = compute_cache_key(scope_hash=scope_hash, question_norm=question_norm)
        now = datetime.now(timezone.utc)
        entry = QueryCacheEntry(
            cache_key=cache_key,
            scope_hash=scope_hash,
            connection_id=connection_id,
            metadata_version=metadata_version,
            dialect=dialect.value,
            question_raw=question.strip(),
            question_norm=question_norm,
            sql=sql.strip(),
            canonical_sql=canonicalize_sql(sql, dialect),
            parameters=list(parameters),
            explanation=explanation,
            referenced_tables=list(referenced_tables),
            referenced_columns=list(referenced_columns),
            created_at=now,
            expires_at=now + timedelta(seconds=self._ttl_seconds),
        )
        embedding = self._embed_query(question_norm)
        self._store.put(entry, embedding=embedding)
        return entry

    def invalidate_for_feedback(
        self,
        *,
        connection_id: str,
        sql_text: str,
        dialect: Dialect = Dialect.POSTGRESQL,
        reason: str = "",
    ) -> int:
        canonical = canonicalize_sql(sql_text, dialect)
        return self._store.invalidate_by_sql(
            connection_id=connection_id,
            sql_text=sql_text,
            canonical_sql=canonical,
            reason=reason,
        )
