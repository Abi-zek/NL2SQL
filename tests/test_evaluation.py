"""Tests for NL2SQL evaluation metrics and multi-model BenchmarkRunner."""

import json

from nl2sql.contracts.pipeline import NL2SQLRequest, PipelineStatus
from nl2sql.evaluation.metrics import BenchmarkCase, normalize_sql
from nl2sql.evaluation.runner import BenchmarkRunner
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.sample_context import make_sample_catalog, make_sample_linking_result


def test_normalize_sql_canonicalizes_whitespace_and_case() -> None:
    a = "select g.region_name, sum(s.net_sales_amount) from public.fact_sales s join public.dim_geography g on s.region_id = g.region_id group by g.region_name"
    b = """
    SELECT g.region_name, SUM(s.net_sales_amount)
    FROM public.fact_sales AS s
    JOIN public.dim_geography AS g ON s.region_id = g.region_id
    GROUP BY g.region_name
    """
    assert normalize_sql(a) == normalize_sql(b)


def test_benchmark_runner_compares_multiple_candidate_models() -> None:
    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    ambiguous_linking = linking.model_copy(update={"unresolved_terms": ["ebitda"]})

    cases = [
        BenchmarkCase(
            case_id="case-sql-1",
            request=NL2SQLRequest(
                question="Show revenue by region",
                catalog=catalog,
                linking_result=linking,
            ),
            expected_status=PipelineStatus.SQL_READY,
            expected_sql=(
                "SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue "
                "FROM public.fact_sales s "
                "JOIN public.dim_geography g ON s.region_id = g.region_id "
                "GROUP BY g.region_name"
            ),
            expected_tables=["public.fact_sales", "public.dim_geography"],
        ),
        BenchmarkCase(
            case_id="case-clarify-1",
            request=NL2SQLRequest(
                question="Show EBITDA by region",
                catalog=catalog,
                linking_result=ambiguous_linking,
            ),
            expected_status=PipelineStatus.NEEDS_CLARIFICATION,
        ),
    ]

    good_json = json.dumps(
        {
            "sql": (
                "SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue "
                "FROM public.fact_sales s "
                "JOIN public.dim_geography g ON s.region_id = g.region_id "
                "GROUP BY g.region_name"
            ),
            "parameters": [],
            "referenced_tables": ["public.fact_sales", "public.dim_geography"],
            "referenced_columns": [],
            "explanation": {"summary": "Revenue by region"},
        }
    )
    weak_json = json.dumps(
        {
            "sql": "SELECT SUM(net_sales_amount) FROM public.fact_sales",
            "parameters": [],
            "referenced_tables": ["public.fact_sales"],
            "referenced_columns": [],
            "explanation": {"summary": "Total revenue only"},
        }
    )

    retriever_a = SemanticContextRetriever(HashEmbeddingProvider(), InMemoryVectorStore())
    retriever_b = SemanticContextRetriever(HashEmbeddingProvider(), InMemoryVectorStore())

    phi_pipeline = NL2SQLPipeline(
        llm_provider=MockLLMProvider(
            responses=[good_json],
            model_id="microsoft/Phi-4-mini-instruct",
            profile_name="phi-4-mini-instruct",
        ),
        retriever=retriever_a,
    )
    granite_pipeline = NL2SQLPipeline(
        llm_provider=MockLLMProvider(
            responses=[weak_json],
            model_id="ibm-granite/granite-3.3-2b-instruct",
            profile_name="granite-3.3-2b-instruct",
        ),
        retriever=retriever_b,
    )

    runner = BenchmarkRunner()
    summaries = runner.compare_models(
        {
            "phi-4-mini-instruct": ("microsoft/Phi-4-mini-instruct", phi_pipeline),
            "granite-3.3-2b-instruct": ("ibm-granite/granite-3.3-2b-instruct", granite_pipeline),
        },
        cases,
    )

    assert len(summaries) == 2
    phi_summary, granite_summary = summaries
    assert phi_summary.ast_match_rate == 1.0
    assert phi_summary.clarification_accuracy == 1.0
    assert granite_summary.ast_match_rate == 0.0
    assert granite_summary.avg_table_recall < phi_summary.avg_table_recall

    report = runner.format_markdown_report(summaries)
    assert "phi-4-mini-instruct" in report
    assert "granite-3.3-2b-instruct" in report


def test_evaluate_retrieval_computes_precision_recall_and_mrr() -> None:
    from nl2sql.evaluation.metrics import RetrievalCase, evaluate_retrieval

    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    retriever = SemanticContextRetriever(HashEmbeddingProvider(), InMemoryVectorStore())
    summary = evaluate_retrieval(
        retriever,
        [
            RetrievalCase(
                case_id="ret-1",
                question="Total net sales revenue by region",
                catalog=catalog,
                linking_result=linking,
                expected_table_ids=["public.fact_sales", "public.dim_geography"],
            )
        ],
        top_k=3,
    )
    assert summary.total_cases == 1
    assert 0.0 <= summary.precision_at_k <= 1.0
    assert summary.recall_at_k > 0.0
    assert summary.mrr > 0.0
