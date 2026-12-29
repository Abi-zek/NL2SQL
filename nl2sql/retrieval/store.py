"""Vector store abstractions with InMemory (PoC/offline) and pgvector backends."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
import numpy as np

from nl2sql.contracts.pipeline import ChunkType, RetrievedChunk, SemanticChunk


class VectorStore(ABC):
    """Abstract vector store scoped by connection_id and metadata_version."""

    @abstractmethod
    def has_version(self, connection_id: str, metadata_version: str) -> bool:
        """Return True if chunks already exist for the given connection and version."""

    @abstractmethod
    def upsert(self, chunks: list[SemanticChunk], embeddings: list[list[float]]) -> int:
        """Insert or update semantic chunks and their embedding vectors."""

    @abstractmethod
    def search(
        self,
        query_embedding: list[float],
        *,
        connection_id: str,
        metadata_version: str,
        top_k: int = 6,
        chunk_types: set[ChunkType] | None = None,
    ) -> list[RetrievedChunk]:
        """Return top-k matching chunks ordered by descending cosine similarity."""

    @abstractmethod
    def delete_version(self, connection_id: str, metadata_version: str) -> int:
        """Delete all chunks for a connection_id and metadata_version."""


class InMemoryVectorStore(VectorStore):
    """Cosine-similarity vector store backed by NumPy arrays for zero-DB PoC & tests."""

    def __init__(self, *, dimensions: int | None = None) -> None:
        # Key: (connection_id, metadata_version) -> {chunk_id: (SemanticChunk, normalized ndarray)}
        self._records: dict[tuple[str, str], dict[str, tuple[SemanticChunk, np.ndarray]]] = {}
        self._dimensions = dimensions

    @staticmethod
    def _normalize(vec: list[float]) -> np.ndarray:
        arr = np.asarray(vec, dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 0.0 else arr

    def _validate_dimension(self, vec: list[float], context: str) -> None:
        dim = len(vec)
        if dim == 0:
            raise ValueError(f"Empty embedding vector provided during {context}.")
        if self._dimensions is None:
            self._dimensions = dim
            return
        if dim != self._dimensions:
            raise ValueError(
                f"Embedding dimension mismatch during {context}: "
                f"expected {self._dimensions}, got {dim}."
            )

    def has_version(self, connection_id: str, metadata_version: str) -> bool:
        bucket = self._records.get((connection_id, metadata_version))
        return bool(bucket)

    def upsert(self, chunks: list[SemanticChunk], embeddings: list[list[float]]) -> int:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have identical lengths.")
        if not chunks:
            return 0
        for chunk, vec in zip(chunks, embeddings, strict=True):
            self._validate_dimension(vec, f"upsert('{chunk.chunk_id}')")

        count = 0
        for chunk, vec in zip(chunks, embeddings, strict=True):
            key = (chunk.connection_id, chunk.metadata_version)
            bucket = self._records.setdefault(key, {})
            bucket[chunk.chunk_id] = (chunk, self._normalize(vec))
            count += 1
        return count

    def search(
        self,
        query_embedding: list[float],
        *,
        connection_id: str,
        metadata_version: str,
        top_k: int = 6,
        chunk_types: set[ChunkType] | None = None,
    ) -> list[RetrievedChunk]:
        if top_k <= 0:
            return []
        self._validate_dimension(query_embedding, "search")
        bucket = self._records.get((connection_id, metadata_version), {})
        if not bucket:
            return []

        q = self._normalize(query_embedding)
        scored: list[RetrievedChunk] = []
        for chunk, vec in bucket.values():
            if chunk_types is not None and chunk.chunk_type not in chunk_types:
                continue
            if vec.shape != q.shape:
                raise ValueError(
                    f"Embedding dimension mismatch during search: "
                    f"query has {q.shape[0]}, stored chunk '{chunk.chunk_id}' has {vec.shape[0]}."
                )
            score = float(np.dot(q, vec))
            scored.append(RetrievedChunk(chunk=chunk, score=round(score, 6)))

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:top_k]

    def delete_version(self, connection_id: str, metadata_version: str) -> int:
        removed = self._records.pop((connection_id, metadata_version), {})
        return len(removed)


class PgVectorStore(VectorStore):
    """PostgreSQL + pgvector adapter (requires optional `psycopg` and `pgvector` extras)."""

    def __init__(
        self,
        dsn: str,
        *,
        dimensions: int = 768,
        table_name: str = "nl2sql_semantic_chunks",
    ) -> None:
        if not dsn.strip():
            raise ValueError("PgVectorStore requires a non-empty PostgreSQL DSN.")
        if not table_name.replace("_", "").isalnum():
            raise ValueError(f"Invalid table name: {table_name}")
        self._dsn = dsn
        self._dimensions = dimensions
        self._table_name = table_name

    def _connect(self):
        try:
            import psycopg
            from pgvector.psycopg import register_vector
        except ImportError as exc:
            raise RuntimeError(
                "PgVectorStore requires optional dependencies. Install with `pip install .[pgvector]`."
            ) from exc
        conn = psycopg.connect(self._dsn)
        register_vector(conn)
        return conn

    def ensure_schema(self) -> None:
        """Create pgvector extension and chunk storage table if they do not exist."""
        ddl_ext = "CREATE EXTENSION IF NOT EXISTS vector;"
        ddl_table = f"""
        CREATE TABLE IF NOT EXISTS {self._table_name} (
            connection_id TEXT NOT NULL,
            metadata_version TEXT NOT NULL,
            chunk_id TEXT NOT NULL,
            chunk_type TEXT NOT NULL,
            chunk_text TEXT NOT NULL,
            payload JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            embedding vector({self._dimensions}) NOT NULL,
            PRIMARY KEY (connection_id, metadata_version, chunk_id)
        );
        """
        ddl_idx = f"""
        CREATE INDEX IF NOT EXISTS idx_{self._table_name}_version
        ON {self._table_name} (connection_id, metadata_version, chunk_type);
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(ddl_ext)
                cur.execute(ddl_table)
                cur.execute(ddl_idx)
            conn.commit()

    def has_version(self, connection_id: str, metadata_version: str) -> bool:
        sql = f"""
        SELECT 1 FROM {self._table_name}
        WHERE connection_id = %s AND metadata_version = %s
        LIMIT 1;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (connection_id, metadata_version))
                return cur.fetchone() is not None

    def upsert(self, chunks: list[SemanticChunk], embeddings: list[list[float]]) -> int:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have identical lengths.")
        if not chunks:
            return 0
        sql = f"""
        INSERT INTO {self._table_name} (
            connection_id, metadata_version, chunk_id, chunk_type, chunk_text, payload, embedding
        )
        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
        ON CONFLICT (connection_id, metadata_version, chunk_id)
        DO UPDATE SET
            chunk_type = EXCLUDED.chunk_type,
            chunk_text = EXCLUDED.chunk_text,
            payload = EXCLUDED.payload,
            embedding = EXCLUDED.embedding;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                for chunk, vec in zip(chunks, embeddings, strict=True):
                    cur.execute(
                        sql,
                        (
                            chunk.connection_id,
                            chunk.metadata_version,
                            chunk.chunk_id,
                            chunk.chunk_type.value,
                            chunk.text,
                            json.dumps(chunk.payload),
                            vec,
                        ),
                    )
            conn.commit()
        return len(chunks)

    def search(
        self,
        query_embedding: list[float],
        *,
        connection_id: str,
        metadata_version: str,
        top_k: int = 6,
        chunk_types: set[ChunkType] | None = None,
    ) -> list[RetrievedChunk]:
        type_filter = ""
        params: list[object] = [query_embedding, connection_id, metadata_version]
        if chunk_types:
            type_filter = "AND chunk_type = ANY(%s)"
            params.append([ct.value for ct in chunk_types])
        params.extend([query_embedding, top_k])

        sql = f"""
        SELECT chunk_id, chunk_type, chunk_text, payload,
               1 - (embedding <=> %s::vector) AS similarity
        FROM {self._table_name}
        WHERE connection_id = %s AND metadata_version = %s
        {type_filter}
        ORDER BY embedding <=> %s::vector ASC
        LIMIT %s;
        """
        results: list[RetrievedChunk] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                for chunk_id, chunk_type, chunk_text, payload, similarity in cur.fetchall():
                    chunk = SemanticChunk(
                        chunk_id=chunk_id,
                        chunk_type=ChunkType(chunk_type),
                        connection_id=connection_id,
                        metadata_version=metadata_version,
                        text=chunk_text,
                        payload=payload if isinstance(payload, dict) else json.loads(payload),
                    )
                    results.append(RetrievedChunk(chunk=chunk, score=round(float(similarity), 6)))
        return results

    def delete_version(self, connection_id: str, metadata_version: str) -> int:
        sql = f"""
        DELETE FROM {self._table_name}
        WHERE connection_id = %s AND metadata_version = %s;
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, (connection_id, metadata_version))
                deleted = cur.rowcount or 0
            conn.commit()
        return deleted
