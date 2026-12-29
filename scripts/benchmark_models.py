"""Live multi-model NL2SQL benchmark over the 10-table banking contract suite.

NOTE: Evaluates semantic retrieval (`intfloat/e5-small-v2`), ambiguity detection,
PostgreSQL SQL generation, SQLGlot syntax/schema-grounding verification,
self-correction, and latency across locally available SLMs (without executing SQL
against a live database).
"""

from __future__ import annotations

import argparse
import sys

from nl2sql.config import EmbeddingBackend, ModelProfileName, NL2SQLSettings
from nl2sql.contracts.pipeline import PipelineStatus
from nl2sql.evaluation.metrics import RetrievalCase, evaluate_retrieval
from nl2sql.evaluation.runner import BenchmarkRunner
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.factory import create_embedding_provider, create_llm_provider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.banking_context import make_banking_eval_suite


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark local SLMs on the 10-table banking suite.")
    parser.add_argument(
        "--models",
        nargs="+",
        default=[
            "phi-4-mini-instruct=phi4-mini:3.8b-q4_K_M",
            "llama-3.2-3b-instruct=llama3.2:3b",
        ],
        help="Model entries formatted as `<profile>=<runtime_model_id>`.",
    )
    parser.add_argument(
        "--base-url",
        default="http://localhost:11434/v1",
        help="OpenAI-compatible LLM endpoint URL.",
    )
    args = parser.parse_args()

    base_settings = NL2SQLSettings(
        embedding_backend=EmbeddingBackend.LOCAL,
        llm_base_url=args.base_url,
    )
    embedder = create_embedding_provider(base_settings)
    cases = make_banking_eval_suite()

    pipelines: dict[str, tuple[str, NL2SQLPipeline]] = {}
    for spec in args.models:
        if "=" not in spec:
            raise ValueError(f"Expected `<profile>=<model_id>`, got '{spec}'.")
        profile_str, model_id = spec.split("=", 1)
        settings = NL2SQLSettings(
            model_profile=ModelProfileName(profile_str),
            llm_base_url=args.base_url,
            llm_model_id=model_id,
            llm_api_key="ollama",
            llm_context_length=4096,
            embedding_backend=EmbeddingBackend.LOCAL,
        )
        store = InMemoryVectorStore(dimensions=embedder.dimensions)
        retriever = SemanticContextRetriever(
            embedder,
            store,
            default_top_k=settings.retrieval_top_k,
        )
        pipeline = NL2SQLPipeline(
            llm_provider=create_llm_provider(settings),
            retriever=retriever,
            settings=settings,
        )
        pipelines[profile_str] = (model_id, pipeline)

    runner = BenchmarkRunner()
    ret_store = InMemoryVectorStore(dimensions=embedder.dimensions)
    ret_eval = SemanticContextRetriever(embedder, ret_store, default_top_k=base_settings.retrieval_top_k)
    retrieval_cases = [
        RetrievalCase(
            case_id=c.case_id,
            question=c.request.question,
            catalog=c.request.catalog,
            linking_result=c.request.linking_result,
            expected_table_ids=c.expected_tables,
        )
        for c in cases
        if c.expected_status == PipelineStatus.SQL_READY and c.expected_tables
    ]
    ret_summary = evaluate_retrieval(ret_eval, retrieval_cases, top_k=3)

    summaries = runner.compare_models(pipelines, cases)

    print("=" * 80)
    print("RETRIEVAL EVALUATION (intfloat/e5-small-v2, TABLE_SCHEMA @ K=3)")
    print("=" * 80)
    print(
        f"Cases={ret_summary.total_cases}, Precision@3={ret_summary.precision_at_k:.2%}, "
        f"Recall@3={ret_summary.recall_at_k:.2%}, MRR={ret_summary.mrr:.4f}, "
        f"AvgLatency={ret_summary.avg_latency_ms:.2f}ms\n"
    )

    print("=" * 80)
    print("LIVE NL2SQL BANKING BENCHMARK REPORT (10-table schema, no DB execution)")
    print("=" * 80)
    print(runner.format_markdown_report(summaries))
    print()

    for summary in summaries:
        print(f"--- Per-Case Details: {summary.model_profile} ({summary.model_id}) ---")
        for res in summary.results:
            status_icon = "PASS" if (res.status_match and res.schema_grounded) else "FAIL"
            print(
                f"  [{status_icon}] {res.case_id}: status={res.actual_status.value} "
                f"(expected={res.expected_status.value}), table_recall={res.table_recall:.2f}, "
                f"corrections={res.correction_attempts}, latency={res.latency_ms:.0f}ms"
            )
            if res.generated_sql:
                print(f"         SQL: {res.generated_sql}")
            if res.error_message:
                print(f"         ERR: {res.error_message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
