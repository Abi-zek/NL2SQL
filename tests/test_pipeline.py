"""End-to-end tests for NL2SQLPipeline using mock/HTTP-transport model-agnostic providers."""

import json
import httpx

from nl2sql.config import ModelProfileName, NL2SQLSettings
from nl2sql.contracts.pipeline import (
    AmbiguityType,
    ClarificationAnswer,
    ClarificationQuestion,
    NL2SQLRequest,
    PipelineStatus,
)
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.providers.openai_compatible import OpenAICompatibleLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.sample_context import (
    make_sample_catalog,
    make_sample_few_shots,
    make_sample_linking_result,
)


def _make_retriever() -> SemanticContextRetriever:
    return SemanticContextRetriever(HashEmbeddingProvider(), InMemoryVectorStore())


def test_pipeline_happy_path_returns_verified_sql_and_explanation() -> None:
    valid_payload = json.dumps(
        {
            "sql": (
                "SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue "
                "FROM public.fact_sales AS s "
                "JOIN public.dim_geography AS g ON s.region_id = g.region_id "
                "WHERE g.region_name = :region_name "
                "GROUP BY g.region_name"
            ),
            "parameters": [{"name": "region_name", "value": "EMEA", "data_type": "text"}],
            "referenced_tables": ["public.fact_sales", "public.dim_geography"],
            "referenced_columns": ["public.dim_geography.region_name", "public.fact_sales.net_sales_amount"],
            "explanation": {
                "summary": "Calculates total net sales revenue for the EMEA region.",
                "tables_used": ["public.fact_sales", "public.dim_geography"],
                "join_logic": ["fact_sales.region_id = dim_geography.region_id"],
                "filters_applied": ["region_name = :region_name"],
                "assumptions": [],
            },
        }
    )
    llm = MockLLMProvider(responses=[valid_payload])
    pipeline = NL2SQLPipeline(llm_provider=llm, retriever=_make_retriever())

    resp = pipeline.run(
        NL2SQLRequest(
            question="What is total revenue in EMEA?",
            catalog=make_sample_catalog(),
            linking_result=make_sample_linking_result(),
            few_shot_examples=make_sample_few_shots(),
        )
    )

    assert resp.status == PipelineStatus.SQL_READY
    assert resp.generated_sql is not None
    assert resp.generated_sql.is_verified_read_only is True
    assert resp.generated_sql.correction_attempts == 0
    assert resp.generated_sql.parameters[0].name == "region_name"


def test_pipeline_syncs_explanation_tables_with_verified_sql() -> None:
    payload = json.dumps(
        {
            "sql": "SELECT SUM(net_sales_amount) AS total FROM public.fact_sales",
            "parameters": [],
            "referenced_tables": ["public.fact_sales"],
            "referenced_columns": ["public.fact_sales.net_sales_amount"],
            "explanation": {
                "summary": "Calculates total net sales.",
                "tables_used": [],
                "join_logic": [],
                "filters_applied": [],
                "assumptions": [],
            },
        }
    )
    pipeline = NL2SQLPipeline(
        llm_provider=MockLLMProvider(responses=[payload]),
        retriever=_make_retriever(),
    )
    resp = pipeline.run(
        NL2SQLRequest(
            question="Total revenue?",
            catalog=make_sample_catalog(),
            linking_result=make_sample_linking_result(),
        )
    )
    assert resp.status == PipelineStatus.SQL_READY
    assert resp.generated_sql is not None
    assert resp.generated_sql.explanation.tables_used == ["public.fact_sales"]


def test_pipeline_self_corrects_hallucinated_column_via_sqlglot() -> None:
    hallucinated_payload = json.dumps(
        {
            "sql": "SELECT SUM(revenue_usd) FROM public.fact_sales",
            "parameters": [],
            "referenced_tables": ["public.fact_sales"],
            "referenced_columns": ["public.fact_sales.revenue_usd"],
            "explanation": {"summary": "Sum revenue."},
        }
    )
    repaired_payload = json.dumps(
        {
            "sql": "SELECT SUM(net_sales_amount) AS total_revenue FROM public.fact_sales",
            "parameters": [],
            "referenced_tables": ["public.fact_sales"],
            "referenced_columns": ["public.fact_sales.net_sales_amount"],
            "explanation": {"summary": "Sums net_sales_amount across fact_sales."},
        }
    )
    llm = MockLLMProvider(responses=[hallucinated_payload, repaired_payload])
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=_make_retriever(),
        settings=NL2SQLSettings(max_correction_retries=2),
    )

    resp = pipeline.run(
        NL2SQLRequest(
            question="What is total revenue?",
            catalog=make_sample_catalog(),
            linking_result=make_sample_linking_result(),
        )
    )

    assert resp.status == PipelineStatus.SQL_READY
    assert resp.generated_sql is not None
    assert resp.generated_sql.correction_attempts == 1
    assert "net_sales_amount" in resp.generated_sql.sql
    # Correction prompt must contain the exact UNKNOWN_COLUMN diagnostic.
    assert "UNKNOWN_COLUMN" in llm.calls[1][-1].content


def test_pipeline_clarification_flow_and_openai_compatible_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "google/gemma-3-4b-it",
                "choices": [
                    {
                        "message": {
                            "content": (
                                "```json\n"
                                '{"sql": "SELECT SUM(net_sales_amount) AS total FROM public.fact_sales", '
                                '"parameters": [], '
                                '"referenced_tables": ["public.fact_sales"], '
                                '"referenced_columns": ["public.fact_sales.net_sales_amount"], '
                                '"explanation": {"summary": "Total net sales."}}\n'
                                "```"
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatibleLLMProvider(
        base_url="http://localhost:8000/v1",
        model_id="google/gemma-3-4b-it",
        profile_name=ModelProfileName.GEMMA_3_4B.value,
        client=client,
    )
    pipeline = NL2SQLPipeline(llm_provider=llm, retriever=_make_retriever())
    ambiguous_linking = make_sample_linking_result().model_copy(
        update={"unresolved_terms": ["bookings"]}
    )

    first = pipeline.run(
        NL2SQLRequest(
            question="Show total bookings",
            catalog=make_sample_catalog(),
            linking_result=ambiguous_linking,
        )
    )
    assert first.status == PipelineStatus.NEEDS_CLARIFICATION
    assert len(first.clarification_questions) == 1

    second = pipeline.run(
        NL2SQLRequest(
            question="Show total bookings",
            catalog=make_sample_catalog(),
            linking_result=ambiguous_linking,
            clarifications=[
                ClarificationAnswer(
                    question_id=first.clarification_questions[0].question_id,
                    free_text="Bookings means net_sales_amount",
                )
            ],
            clarification_questions=first.clarification_questions,
        )
    )
    assert second.status == PipelineStatus.SQL_READY
    assert second.trace is not None
    assert second.trace.model_profile == "gemma-3-4b-it"
    assert second.trace.prompt_tokens == 120


def test_pipeline_rejects_invalid_empty_clarification_and_preserves_constraints_on_correction() -> None:
    bad_pipeline = NL2SQLPipeline(llm_provider=MockLLMProvider(responses=[]), retriever=_make_retriever())
    bad_resp = bad_pipeline.run(
        NL2SQLRequest(
            question="Show total bookings",
            catalog=make_sample_catalog(),
            linking_result=make_sample_linking_result(),
            clarifications=[ClarificationAnswer(question_id="clarify_unresolved_0", free_text="   ")],
            clarification_questions=[
                ClarificationQuestion(
                    question_id="clarify_unresolved_0",
                    issue_id="issue_unresolved_bookings",
                    term="bookings",
                    ambiguity_type=AmbiguityType.UNRESOLVED_ENTITY,
                    prompt="What does 'bookings' refer to?",
                )
            ],
        )
    )
    assert bad_resp.status == PipelineStatus.FAILED
    assert "must not be empty" in (bad_resp.error_message or "")

    hallucinated_payload = json.dumps(
        {
            "sql": "SELECT g.region_name, SUM(s.bad_col) AS total FROM public.fact_sales s JOIN public.dim_geography g ON s.region_id = g.region_id GROUP BY g.region_name ORDER BY total DESC LIMIT 5",
            "parameters": [],
            "referenced_tables": ["public.fact_sales", "public.dim_geography"],
            "referenced_columns": ["public.dim_geography.region_name", "public.fact_sales.bad_col"],
            "explanation": {"summary": "Invalid column."},
        }
    )
    repaired_payload = json.dumps(
        {
            "sql": "SELECT g.region_name, SUM(s.net_sales_amount) AS total FROM public.fact_sales s JOIN public.dim_geography g ON s.region_id = g.region_id GROUP BY g.region_name ORDER BY total DESC LIMIT 5",
            "parameters": [],
            "referenced_tables": ["public.fact_sales", "public.dim_geography"],
            "referenced_columns": ["public.dim_geography.region_name", "public.fact_sales.net_sales_amount"],
            "explanation": {"summary": "Top 5 regions by net sales."},
        }
    )
    llm = MockLLMProvider(responses=[hallucinated_payload, repaired_payload])
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=_make_retriever(),
        settings=NL2SQLSettings(max_correction_retries=2),
    )
    clar_linking = make_sample_linking_result().model_copy(update={"unresolved_terms": ["bookings"]})
    resp = pipeline.run(
        NL2SQLRequest(
            question="Top 5 regions by bookings",
            catalog=make_sample_catalog(),
            linking_result=clar_linking,
            clarifications=[ClarificationAnswer(question_id="clarify_unresolved_0", free_text="net_sales_amount")],
            clarification_questions=[
                ClarificationQuestion(
                    question_id="clarify_unresolved_0",
                    issue_id="issue_unresolved_bookings",
                    term="bookings",
                    ambiguity_type=AmbiguityType.UNRESOLVED_ENTITY,
                    prompt="What does 'bookings' refer to?",
                )
            ],
        )
    )
    assert resp.status == PipelineStatus.SQL_READY
    correction_user_msg = llm.calls[1][-1].content
    assert "User Question: Top 5 regions by bookings" in correction_user_msg
    assert "STRUCTURED NLU ENTITIES & CONSTRAINTS" in correction_user_msg
    assert "USER CLARIFICATIONS" in correction_user_msg
    assert "net_sales_amount" in correction_user_msg
