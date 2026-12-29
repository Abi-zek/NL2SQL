"""High-level semantic context retriever combining vector search and schema linking."""

from __future__ import annotations

from nl2sql.contracts.pipeline import (
    ChunkType,
    FewShotExample,
    RetrievedChunk,
    RetrievedContext,
    SemanticChunk,
)
from nl2sql.contracts.upstream import MetadataCatalog, SchemaLinkingResult
from nl2sql.providers.base import EmbeddingProvider
from nl2sql.retrieval.chunker import build_semantic_chunks
from nl2sql.retrieval.store import VectorStore


class SemanticContextRetriever:
    """Indexes versioned metadata/KG/examples and retrieves relevant prompt context."""

    def __init__(
        self,
        embedding_provider: EmbeddingProvider,
        vector_store: VectorStore,
        *,
        default_top_k: int = 6,
        max_unlinked_tables: int = 0,
    ) -> None:
        self._embedder = embedding_provider
        self._store = vector_store
        self._default_top_k = default_top_k
        self._max_unlinked_tables = max_unlinked_tables

    def invalidate_version(self, connection_id: str, metadata_version: str) -> int:
        """Delete cached embeddings for a stale connection_id and metadata_version."""
        return self._store.delete_version(connection_id, metadata_version)

    def index_context(
        self,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult | None = None,
        few_shot_examples: list[FewShotExample] | None = None,
        *,
        force: bool = False,
    ) -> int:
        """Build and upsert semantic chunks for the catalog's metadata_version."""
        if not catalog.connection_id.strip() or not catalog.metadata_version.strip():
            raise ValueError("MetadataCatalog requires non-empty connection_id and metadata_version.")
        if not force and self._store.has_version(catalog.connection_id, catalog.metadata_version):
            return 0

        kg_context = linking_result.kg_context if linking_result is not None else None
        chunks = build_semantic_chunks(catalog, kg_context, few_shot_examples)
        if not chunks:
            return 0
        embeddings = self._embedder.embed_documents([c.text for c in chunks])
        return self._store.upsert(chunks, embeddings)

    def retrieve(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        few_shot_examples: list[FewShotExample] | None = None,
        *,
        top_k: int | None = None,
    ) -> RetrievedContext:
        """Retrieve relevant schema, business metrics, join paths, and examples."""
        self.index_context(catalog, linking_result, few_shot_examples)

        enriched_query_parts = [question]
        if linking_result.entities:
            enriched_query_parts.append(
                " ".join(e.normalized_value or e.text for e in linking_result.entities)
            )
        query_vec = self._embedder.embed_query(" ".join(enriched_query_parts))

        limit = top_k or self._default_top_k
        raw_hits = self._store.search(
            query_vec,
            connection_id=catalog.connection_id,
            metadata_version=catalog.metadata_version,
            top_k=limit,
        )

        # When Person 1 already linked verified tables, cap unrelated TABLE_SCHEMA hits
        # so small SLMs don't hallucinate joins or columns from distractor tables.
        valid_table_keys = {t.qualified_name.lower() for t in catalog.tables}
        linked_table_ids: set[str] = set()
        for c in linking_result.linked_candidates:
            qname = f"{c.schema_name.lower()}.{c.table_name.lower()}"
            if qname in valid_table_keys:
                linked_table_ids.add(f"table:{qname}")
        if linking_result.kg_context is not None:
            for jp in linking_result.kg_context.verified_join_paths:
                for tname in (jp.from_table, jp.to_table):
                    norm = tname.lower() if "." in tname else f"public.{tname.lower()}"
                    if norm in valid_table_keys:
                        linked_table_ids.add(f"table:{norm}")
            for metric in linking_result.kg_context.metrics:
                for tname in metric.related_tables:
                    norm = tname.lower() if "." in tname else f"public.{tname.lower()}"
                    if norm in valid_table_keys:
                        linked_table_ids.add(f"table:{norm}")
        hits: list[RetrievedChunk] = []
        unlinked_tables_kept = 0
        for hit in raw_hits:
            if (
                linked_table_ids
                and hit.chunk.chunk_type == ChunkType.TABLE_SCHEMA
                and hit.chunk.chunk_id not in linked_table_ids
            ):
                if unlinked_tables_kept >= self._max_unlinked_tables:
                    continue
                unlinked_tables_kept += 1
            hits.append(hit)

        # Guarantee linked tables and per-query KG context from Person 1 are preserved.
        hit_ids = {h.chunk.chunk_id for h in hits}
        linked_table_chunks = self._linked_table_fallbacks(catalog, linking_result, hit_ids)
        kg_chunks = self._kg_context_fallbacks(catalog, linking_result, hit_ids)
        merged = hits + linked_table_chunks + kg_chunks

        return RetrievedContext(
            connection_id=catalog.connection_id,
            metadata_version=catalog.metadata_version,
            chunks=merged,
            total_candidates_scanned=len(merged),
        )

    @staticmethod
    def _linked_table_fallbacks(
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        existing_chunk_ids: set[str],
    ) -> list[RetrievedChunk]:
        all_table_chunks: dict[str, SemanticChunk] = {
            c.chunk_id: c
            for c in build_semantic_chunks(catalog)
            if c.chunk_type == ChunkType.TABLE_SCHEMA
        }
        fallbacks: list[RetrievedChunk] = []
        for cand in linking_result.linked_candidates:
            cid = f"table:{cand.schema_name.lower()}.{cand.table_name.lower()}"
            if cid in existing_chunk_ids:
                continue
            chunk = all_table_chunks.get(cid)
            if chunk is not None:
                existing_chunk_ids.add(cid)
                fallbacks.append(RetrievedChunk(chunk=chunk, score=cand.confidence))
        return fallbacks

    @staticmethod
    def _kg_context_fallbacks(
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        existing_chunk_ids: set[str],
    ) -> list[RetrievedChunk]:
        if linking_result.kg_context is None:
            return []
        kg_only_catalog = catalog.model_copy(update={"tables": [], "foreign_keys": []})
        kg_chunks = build_semantic_chunks(kg_only_catalog, linking_result.kg_context, None)
        fallbacks: list[RetrievedChunk] = []
        for chunk in kg_chunks:
            if chunk.chunk_id in existing_chunk_ids:
                continue
            existing_chunk_ids.add(chunk.chunk_id)
            fallbacks.append(RetrievedChunk(chunk=chunk, score=1.0))
        return fallbacks
