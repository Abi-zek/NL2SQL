"""Live integration tests for real local embeddings (e5-small-v2) and local SLM (Ollama).

Separated from mocked CI tests via `@pytest.mark.live`.
Run with: `pytest -m live -v`
"""

from __future__ import annotations

import numpy as np
import pytest

from nl2sql.config import EmbeddingBackend, EmbeddingPrefixMode, ModelProfileName, NL2SQLSettings
from nl2sql.contracts.pipeline import ChunkType, NL2SQLRequest, PipelineStatus
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.pipeline.sql_verifier import SQLGlotVerifier
from nl2sql.prompts.builder import PromptBuilder
from nl2sql.providers.base import ChatMessage
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.providers.local_embedding import SentenceTransformerEmbeddingProvider
from nl2sql.providers.openai_compatible import OpenAICompatibleLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.sample_context import (
    make_sample_catalog,
    make_sample_few_shots,
    make_sample_linking_result,
)


pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def e5_embedder() -> SentenceTransformerEmbeddingProvider:
    return SentenceTransformerEmbeddingProvider(
        model_id="intfloat/e5-small-v2",
        prefix_mode=EmbeddingPrefixMode.E5,
        device="cpu",
        batch_size=16,
        cache_dir=".models/hf_cache",
        expected_dimensions=384,
    )


def test_live_e5_embeddings_dimensions_normalization_and_similarity(
    e5_embedder: SentenceTransformerEmbeddingProvider,
) -> None:
    docs = [
        "Table public.fact_sales: net_sales_amount stores total customer revenue by region.",
        "Table public.dim_geography: region_name contains EMEA, APAC, and AMER.",
        "Recipe instructions for baking chocolate sourdough bread at 220C.",
    ]
    doc_vecs = e5_embedder.embed_documents(docs)
    query_vec = e5_embedder.embed_query("Total revenue by geographic region")

    assert len(doc_vecs) == 3
    assert len(query_vec) == 384
    assert all(len(v) == 384 for v in doc_vecs)

    # Check unit normalization
    for vec in [*doc_vecs, query_vec]:
        assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-4

    # Check E5 prefix helper explicitly
    assert e5_embedder._apply_prefix("hello", is_query=True) == "query: hello"
    assert e5_embedder._apply_prefix("hello", is_query=False) == "passage: hello"

    # Cosine similarity: related schema chunks must outrank unrelated baking text
    sim_sales = float(np.dot(query_vec, doc_vecs[0]))
    sim_geo = float(np.dot(query_vec, doc_vecs[1]))
    sim_unrelated = float(np.dot(query_vec, doc_vecs[2]))
    assert sim_sales > sim_unrelated
    assert sim_geo > sim_unrelated


def test_live_semantic_retrieval_with_real_e5_embeddings(
    e5_embedder: SentenceTransformerEmbeddingProvider,
) -> None:
    store = InMemoryVectorStore(dimensions=e5_embedder.dimensions)
    retriever = SemanticContextRetriever(e5_embedder, store, default_top_k=4)

    catalog = make_sample_catalog(metadata_version="v1.0")
    linking = make_sample_linking_result()
    ctx = retriever.retrieve(
        "What is the total revenue in EMEA?",
        catalog,
        linking,
        few_shot_examples=make_sample_few_shots(),
        top_k=4,
    )

    chunk_ids = {hit.chunk.chunk_id for hit in ctx.chunks}
    assert "table:public.fact_sales" in chunk_ids
    assert "table:public.dim_geography" in chunk_ids
    assert any(hit.chunk.chunk_type == ChunkType.BUSINESS_METRIC for hit in ctx.chunks)


def test_live_llm_chat_structured_json_and_sql_generation() -> None:
    settings = NL2SQLSettings(
        model_profile=ModelProfileName.PHI_4_MINI,
        llm_base_url="http://localhost:11434/v1",
        llm_model_id="phi4-mini:3.8b-q4_K_M",
        llm_api_key="ollama",
        llm_context_length=4096,
        llm_temperature=0.0,
        llm_max_tokens=768,
        embedding_backend=EmbeddingBackend.LOCAL,
    )
    llm = create_llm_provider(settings)

    # 1. Direct chat completion test
    chat_resp = llm.generate(
        [ChatMessage(role="user", content="Reply with exactly the single word: READY")],
        max_tokens=16,
    )
    assert "READY" in chat_resp.content.upper()

    # 2. Structured JSON generation using PromptBuilder + existing Pydantic schema
    embedder = create_embedding_provider(settings)
    store = InMemoryVectorStore(dimensions=embedder.dimensions)
    retriever = SemanticContextRetriever(embedder, store, default_top_k=5)
    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    retrieved = retriever.retrieve(
        "What is total revenue in EMEA?",
        catalog,
        linking,
        few_shot_examples=make_sample_few_shots(),
    )
    raw_msgs = PromptBuilder().build_generation_messages(
        "What is total revenue in EMEA?",
        catalog,
        linking,
        retrieved,
        profile=settings.active_profile(),
    )
    from nl2sql.pipeline.generator import _LLMGeneratedPayload

    structured, _ = llm.generate_structured(
        [ChatMessage(**m) for m in raw_msgs],
        _LLMGeneratedPayload,
    )
    verification = SQLGlotVerifier().verify(structured.sql, catalog, structured.parameters)
    assert verification.is_read_only is True
    assert "fact_sales" in " ".join(verification.referenced_tables).lower()


def test_live_end_to_end_pipeline_and_model_switching(
    e5_embedder: SentenceTransformerEmbeddingProvider,
) -> None:
    # Run full pipeline with primary candidate: phi4-mini:3.8b-q4_K_M
    phi_settings = NL2SQLSettings(
        model_profile=ModelProfileName.PHI_4_MINI,
        llm_base_url="http://localhost:11434/v1",
        llm_model_id="phi4-mini:3.8b-q4_K_M",
        llm_api_key="ollama",
        llm_context_length=4096,
    )
    store = InMemoryVectorStore(dimensions=e5_embedder.dimensions)
    retriever = SemanticContextRetriever(e5_embedder, store, default_top_k=6)
    phi_pipeline = NL2SQLPipeline(
        llm_provider=create_llm_provider(phi_settings),
        retriever=retriever,
        settings=phi_settings,
    )
    req = NL2SQLRequest(
        question="What is the total revenue in EMEA?",
        catalog=make_sample_catalog(),
        linking_result=make_sample_linking_result(),
        few_shot_examples=make_sample_few_shots(),
    )
    phi_resp = phi_pipeline.run(req)
    assert phi_resp.status == PipelineStatus.SQL_READY
    assert phi_resp.generated_sql is not None
    assert phi_resp.generated_sql.is_verified_read_only is True
    assert phi_resp.generated_sql.explanation.summary.strip()

    # Verify model switching works seamlessly via settings to pre-installed llama3.2:3b
    llama_settings = NL2SQLSettings(
        model_profile=ModelProfileName.LLAMA_3_2_3B,
        llm_base_url="http://localhost:11434/v1",
        llm_model_id="llama3.2:3b",
        llm_api_key="ollama",
        llm_context_length=4096,
    )
    llama_pipeline = NL2SQLPipeline(
        llm_provider=create_llm_provider(llama_settings),
        retriever=retriever,
        settings=llama_settings,
    )
    llama_resp = llama_pipeline.run(req)
    assert llama_resp.status == PipelineStatus.SQL_READY
    assert llama_resp.trace is not None
    assert llama_resp.trace.model_id == "llama3.2:3b"


def test_live_llm_failure_handling_for_unreachable_endpoint() -> None:
    import httpx

    bad_llm = OpenAICompatibleLLMProvider(
        base_url="http://127.0.0.1:59999/v1",
        model_id="phi4-mini:3.8b-q4_K_M",
        timeout_seconds=2.0,
    )
    with pytest.raises(httpx.HTTPError):
        bad_llm.generate([ChatMessage(role="user", content="ping")])
