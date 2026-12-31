"""Layer 1 NL->SQL query caching (exact normalized + pgvector semantic lookup)."""

from nl2sql.cache.service import (
    CacheHitType,
    CacheLookupResult,
    InMemoryQueryCacheStore,
    PostgresQueryCacheStore,
    QueryCacheEntry,
    QueryCacheService,
    canonicalize_sql,
    compute_cache_key,
    compute_rbac_scope_hash,
    compute_scope_hash,
    normalize_question,
    parameters_match_question,
)

__all__ = [
    "CacheHitType",
    "CacheLookupResult",
    "InMemoryQueryCacheStore",
    "PostgresQueryCacheStore",
    "QueryCacheEntry",
    "QueryCacheService",
    "canonicalize_sql",
    "compute_cache_key",
    "compute_rbac_scope_hash",
    "compute_scope_hash",
    "normalize_question",
    "parameters_match_question",
]
