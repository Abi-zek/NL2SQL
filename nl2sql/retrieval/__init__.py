"""Semantic indexing and vector retrieval for schema, glossary, and few-shot context."""

from nl2sql.retrieval.chunker import build_semantic_chunks
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore, PgVectorStore, VectorStore

__all__ = [
    "InMemoryVectorStore",
    "PgVectorStore",
    "SemanticContextRetriever",
    "VectorStore",
    "build_semantic_chunks",
]
