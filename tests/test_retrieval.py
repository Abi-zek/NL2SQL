"""Tests for chunking, InMemoryVectorStore, SemanticContextRetriever, and OpenAI-compatible clients."""

import json
import httpx

from nl2sql.config import EmbeddingPrefixMode
from nl2sql.contracts.pipeline import ChunkType
from nl2sql.providers.mock import HashEmbeddingProvider
from nl2sql.providers.openai_compatible import OpenAICompatibleEmbeddingProvider
from nl2sql.retrieval.chunker import build_semantic_chunks
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.sample_context import (
    make_sample_catalog,
    make_sample_few_shots,
    make_sample_linking_result,
)


def test_build_semantic_chunks_includes_tables_kg_and_examples() -> None:
    catalog = make_sample_catalog(metadata_version="v2")
    linking = make_sample_linking_result()
    examples = make_sample_few_shots()

    chunks = build_semantic_chunks(catalog, linking.kg_context, examples)
    types = {c.chunk_type for c in chunks}
    assert ChunkType.TABLE_SCHEMA in types
    assert ChunkType.BUSINESS_METRIC in types
    assert ChunkType.GLOSSARY in types
    assert ChunkType.JOIN_PATH in types
    assert ChunkType.FEW_SHOT_EXAMPLE in types
    assert all(c.metadata_version == "v2" for c in chunks)


def test_retriever_scopes_by_metadata_version_and_includes_linked_tables() -> None:
    embedder = HashEmbeddingProvider(dimensions=128)
    store = InMemoryVectorStore()
    retriever = SemanticContextRetriever(embedder, store, default_top_k=3)

    catalog_v1 = make_sample_catalog(metadata_version="v1")
    catalog_v2 = make_sample_catalog(metadata_version="v2")
    linking = make_sample_linking_result()

    retriever.index_context(catalog_v1, linking, make_sample_few_shots())
    ctx = retriever.retrieve(
        "Show revenue for EMEA region",
        catalog_v2,
        linking,
        few_shot_examples=make_sample_few_shots(),
        top_k=3,
    )

    assert ctx.metadata_version == "v2"
    assert all(hit.chunk.metadata_version == "v2" for hit in ctx.chunks)
    chunk_ids = {hit.chunk.chunk_id for hit in ctx.chunks}
    # Both linked tables must appear (either from vector top-k or linked fallback).
    assert "table:public.fact_sales" in chunk_ids
    assert "table:public.dim_geography" in chunk_ids


def test_openai_compatible_embedding_provider_applies_nomic_and_e5_prefixes() -> None:
    captured_inputs: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_inputs.append(body["input"])
        data = [{"index": idx, "embedding": [1.0, 0.0, 0.0]} for idx in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    nomic = OpenAICompatibleEmbeddingProvider(
        base_url="http://mock/v1",
        model_id="nomic-embed-text-v1.5",
        dimensions=3,
        prefix_mode=EmbeddingPrefixMode.NOMIC,
        client=client,
    )
    nomic.embed_documents(["Table sales"])
    nomic.embed_query("Total revenue")

    e5 = OpenAICompatibleEmbeddingProvider(
        base_url="http://mock/v1",
        model_id="intfloat/e5-base-v2",
        dimensions=3,
        prefix_mode=EmbeddingPrefixMode.E5,
        client=client,
    )
    e5.embed_documents(["Table sales"])
    e5.embed_query("Total revenue")

    assert captured_inputs[0] == ["search_document: Table sales"]
    assert captured_inputs[1] == ["search_query: Total revenue"]
    assert captured_inputs[2] == ["passage: Table sales"]
    assert captured_inputs[3] == ["query: Total revenue"]


def test_vector_store_handles_duplicates_empty_results_and_dimension_mismatch() -> None:
    import pytest
    from nl2sql.contracts.pipeline import SemanticChunk

    store = InMemoryVectorStore(dimensions=3)
    c1 = SemanticChunk(
        chunk_id="dup-1",
        chunk_type=ChunkType.GLOSSARY,
        connection_id="c1",
        metadata_version="v1",
        text="Revenue first",
    )
    c1_updated = c1.model_copy(update={"text": "Revenue updated"})

    # Duplicate chunk_id overwrites cleanly rather than duplicating entries.
    store.upsert([c1, c1_updated], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    hits = store.search([0.0, 1.0, 0.0], connection_id="c1", metadata_version="v1", top_k=5)
    assert len(hits) == 1
    assert hits[0].chunk.text == "Revenue updated"

    # Empty retrieval for non-existent version returns empty list cleanly.
    empty = store.search([0.0, 1.0, 0.0], connection_id="c1", metadata_version="v999", top_k=5)
    assert empty == []

    # Dimension mismatch on upsert and search must raise clear ValueError.
    with pytest.raises(ValueError, match="dimension mismatch"):
        store.upsert([c1], [[1.0, 0.0]])
    with pytest.raises(ValueError, match="dimension mismatch"):
        store.search([1.0, 0.0], connection_id="c1", metadata_version="v1", top_k=5)


def test_retriever_merges_per_query_kg_context_even_when_catalog_cached() -> None:
    from nl2sql.contracts.upstream import JoinPath, KnowledgeGraphContext
    from tests.fixtures.banking_context import make_banking_catalog, make_banking_eval_suite

    embedder = HashEmbeddingProvider(dimensions=128)
    store = InMemoryVectorStore(dimensions=128)
    retriever = SemanticContextRetriever(embedder, store, default_top_k=3)

    catalog = make_banking_catalog()
    suite = make_banking_eval_suite()
    # First query caches the catalog under banking-v1.0
    retriever.retrieve(suite[0].request.question, catalog, suite[0].request.linking_result)

    # Second query brings a new JoinPath in linking_result.kg_context
    linking_with_join = suite[1].request.linking_result.model_copy(
        update={
            "kg_context": KnowledgeGraphContext(
                verified_join_paths=[
                    JoinPath(
                        from_table="public.customers",
                        to_table="public.accounts",
                        join_conditions=["public.customers.customer_id = public.accounts.customer_id"],
                    )
                ]
            )
        }
    )
    ctx = retriever.retrieve("Top customers by balance", catalog, linking_with_join, top_k=3)
    assert any(hit.chunk.chunk_type == ChunkType.JOIN_PATH for hit in ctx.chunks)


def test_retriever_handles_invalid_upstream_refs_and_cache_invalidation() -> None:
    import pytest
    from nl2sql.contracts.upstream import LinkedCandidate

    embedder = HashEmbeddingProvider(dimensions=128)
    store = InMemoryVectorStore(dimensions=128)
    retriever = SemanticContextRetriever(embedder, store, default_top_k=3)
    catalog = make_sample_catalog(metadata_version="v1.0")
    linking = make_sample_linking_result().model_copy(
        update={
            "linked_candidates": [
                LinkedCandidate(
                    entity_text="ghost",
                    object_type="table",
                    table_name="nonexistent_table",
                    confidence=0.99,
                )
            ]
        }
    )

    ctx = retriever.retrieve("Show revenue", catalog, linking, top_k=3)
    assert all("nonexistent_table" not in h.chunk.chunk_id for h in ctx.chunks)

    removed = retriever.invalidate_version(catalog.connection_id, "v1.0")
    assert removed > 0
    assert not store.has_version(catalog.connection_id, "v1.0")

    bad_catalog = catalog.model_copy(update={"metadata_version": "  "})
    with pytest.raises(ValueError, match="metadata_version"):
        retriever.index_context(bad_catalog)
