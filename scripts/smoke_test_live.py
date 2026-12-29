"""Component / Integration Smoke Test using real local embeddings + real local SLM.

NOTE: This is a component/integration smoke test using existing hand-crafted test
fixtures (`tests/fixtures/sample_context.py`). It does NOT execute SQL against a
database and is NOT a real-database execution accuracy benchmark.
"""

from __future__ import annotations

import argparse
import sys

from nl2sql.config import EmbeddingBackend, ModelProfileName, NL2SQLSettings
from nl2sql.contracts.pipeline import NL2SQLRequest, PipelineStatus
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.sample_context import (
    make_sample_catalog,
    make_sample_few_shots,
    make_sample_linking_result,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run live NL2SQL component/integration smoke test."
    )
    parser.add_argument(
        "--question",
        default="What is the total revenue in EMEA?",
        help="Natural language question to run through the pipeline.",
    )
    parser.add_argument(
        "--profile",
        default=None,
        choices=[p.value for p in ModelProfileName],
        help="Override active LLM profile.",
    )
    parser.add_argument(
        "--model-id",
        default=None,
        help="Override runtime LLM identifier (e.g. phi4-mini:3.8b-q4_K_M or llama3.2:3b).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Override OpenAI-compatible LLM endpoint (e.g. http://localhost:11434/v1).",
    )
    args = parser.parse_args()

    settings = NL2SQLSettings()
    if args.profile:
        settings.model_profile = ModelProfileName(args.profile)
    if args.model_id:
        settings.llm_model_id = args.model_id
    if args.base_url:
        settings.llm_base_url = args.base_url
    settings.embedding_backend = EmbeddingBackend.LOCAL

    print("=" * 72)
    print("NL2SQL LIVE COMPONENT / INTEGRATION SMOKE TEST")
    print("(Uses hand-crafted fixtures only; NO database execution is performed.)")
    print("=" * 72)
    print(f"LLM Profile      : {settings.model_profile.value}")
    print(f"LLM Model ID     : {settings.resolved_runtime_model_id()}")
    print(f"LLM Endpoint     : {settings.llm_base_url}")
    print(f"Embedding Model  : {settings.embedding_model_id} (device={settings.embedding_device})")
    print(f"Question         : {args.question}")
    print("-" * 72)

    embedder = create_embedding_provider(settings)
    llm = create_llm_provider(settings)
    store = InMemoryVectorStore(dimensions=embedder.dimensions)
    retriever = SemanticContextRetriever(
        embedder,
        store,
        default_top_k=settings.retrieval_top_k,
    )
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=retriever,
        settings=settings,
    )

    request = NL2SQLRequest(
        question=args.question,
        catalog=make_sample_catalog(),
        linking_result=make_sample_linking_result(),
        few_shot_examples=make_sample_few_shots(),
    )

    response = pipeline.run(request)

    print("\n[1] Retrieved Semantic Context:")
    if response.retrieved_context:
        for hit in response.retrieved_context.chunks:
            first_line = hit.chunk.text.splitlines()[0]
            print(f"  - ({hit.score:.4f}) [{hit.chunk.chunk_type.value}] {hit.chunk.chunk_id} :: {first_line}")

    print(f"\n[2] Pipeline Status: {response.status.value}")

    if response.status == PipelineStatus.NEEDS_CLARIFICATION:
        print("\n[3] Clarification Questions:")
        for q in response.clarification_questions:
            print(f"  - ({q.question_id}) {q.prompt} | options={q.options}")
        return 0

    if response.status == PipelineStatus.FAILED:
        print(f"\n[3] Failure: {response.error_message}")
        for issue in response.validation_issues:
            print(f"  - [{issue.code}] {issue.message}")
        return 1

    assert response.generated_sql is not None
    gen = response.generated_sql
    print("\n[3] Generated PostgreSQL SQL:")
    print(gen.sql)
    print(f"\nParameters: {[p.model_dump() for p in gen.parameters]}")
    print(
        f"SQLGlot Verification: passed={not response.validation_issues}, "
        f"read_only={gen.is_verified_read_only}, "
        f"correction_attempts={gen.correction_attempts}"
    )
    print(f"Verified Tables : {gen.referenced_tables}")
    print(f"Verified Columns: {gen.referenced_columns}")

    print("\n[4] Explanation:")
    print(f"  Summary        : {gen.explanation.summary}")
    print(f"  Join Logic     : {gen.explanation.join_logic}")
    print(f"  Filters Applied: {gen.explanation.filters_applied}")
    print(f"  Assumptions    : {gen.explanation.assumptions}")

    if response.trace:
        print("\n[5] Trace:")
        print(
            f"  model={response.trace.model_id}, latency_ms={response.trace.latency_ms}, "
            f"retrieval_ms={response.trace.retrieval_ms}, "
            f"tokens(in={response.trace.prompt_tokens}, out={response.trace.completion_tokens})"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
