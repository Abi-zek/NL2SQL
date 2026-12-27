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
    ValidationSeverity,
)
from nl2sql.pipeline.generator import NL2SQLPipeline
from nl2sql.providers.mock import HashEmbeddingProvider, MockLLMProvider
from nl2sql.providers.base import ChatMessage, LLMRateLimitError
from nl2sql.providers.openai_compatible import OpenAICompatibleLLMProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.banking_context import make_banking_catalog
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

def test_pipeline_retries_and_repairs_join_aggregation_fanout() -> None:
    fanout_sql = (
        "SELECT c.customer_id, c.name, "
        "SUM(l.loan_amount) AS total_loan_amount, "
        "SUM(lp.amount_paid) AS total_amount_paid "
        "FROM public.customers c "
        "JOIN public.loans l ON l.customer_id = c.customer_id "
        "JOIN public.loan_payments lp ON lp.loan_id = l.loan_id "
        "GROUP BY c.customer_id, c.name"
    )
    repaired_sql = (
        "WITH customer_loans AS ("
        "SELECT customer_id, SUM(loan_amount) AS total_loan_amount "
        "FROM public.loans GROUP BY customer_id"
        "), customer_payments AS ("
        "SELECT l.customer_id, SUM(lp.amount_paid) AS total_amount_paid "
        "FROM public.loans l "
        "JOIN public.loan_payments lp ON lp.loan_id = l.loan_id "
        "GROUP BY l.customer_id"
        ") "
        "SELECT c.customer_id, c.name, "
        "COALESCE(cl.total_loan_amount, 0) AS total_loan_amount, "
        "COALESCE(cp.total_amount_paid, 0) AS total_amount_paid "
        "FROM public.customers c "
        "LEFT JOIN customer_loans cl ON cl.customer_id = c.customer_id "
        "LEFT JOIN customer_payments cp ON cp.customer_id = c.customer_id"
    )

    def payload(sql: str) -> str:
        return json.dumps({
            "sql": sql,
            "parameters": [],
            "referenced_tables": [
                "public.customers",
                "public.loans",
                "public.loan_payments",
            ],
            "referenced_columns": [],
            "explanation": {"summary": "Customer loan and payment totals."},
        })

    llm = MockLLMProvider(
        responses=[payload(fanout_sql), payload(repaired_sql)]
    )
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=_make_retriever(),
        settings=NL2SQLSettings(max_correction_retries=2),
    )

    response = pipeline.run(
        NL2SQLRequest(
            question="Show each customer's loan amount and total amount paid.",
            catalog=make_banking_catalog(),
            linking_result=make_sample_linking_result(),
        )
    )

    assert response.status == PipelineStatus.SQL_READY
    assert response.generated_sql is not None
    assert response.generated_sql.correction_attempts == 1
    assert "customer_loans AS" in response.generated_sql.sql
    assert not any(
        issue.code == "JOIN_AGGREGATION_FANOUT"
        for issue in response.validation_issues
    )
    assert "JOIN_AGGREGATION_FANOUT" in llm.calls[1][-1].content


def test_pipeline_keeps_sql_ready_when_fanout_warning_survives_retries() -> None:
    fanout_sql = (
        "SELECT c.customer_id, c.name, "
        "SUM(l.loan_amount) AS total_loan_amount, "
        "SUM(lp.amount_paid) AS total_amount_paid "
        "FROM public.customers c "
        "JOIN public.loans l ON l.customer_id = c.customer_id "
        "JOIN public.loan_payments lp ON lp.loan_id = l.loan_id "
        "GROUP BY c.customer_id, c.name"
    )
    payload = json.dumps({
        "sql": fanout_sql,
        "parameters": [],
        "referenced_tables": [
            "public.customers",
            "public.loans",
            "public.loan_payments",
        ],
        "referenced_columns": [],
        "explanation": {"summary": "Customer loan and payment totals."},
    })

    llm = MockLLMProvider(responses=[payload, payload, payload])
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=_make_retriever(),
        settings=NL2SQLSettings(max_correction_retries=2),
    )

    response = pipeline.run(
        NL2SQLRequest(
            question="Show each customer's loan amount and total amount paid.",
            catalog=make_banking_catalog(),
            linking_result=make_sample_linking_result(),
        )
    )

    assert response.status == PipelineStatus.SQL_READY
    assert response.generated_sql is not None
    assert response.generated_sql.correction_attempts == 2

    fanout_warnings = [
        issue for issue in response.validation_issues
        if issue.code == "JOIN_AGGREGATION_FANOUT"
    ]
    assert len(fanout_warnings) == 1
    assert fanout_warnings[0].severity == ValidationSeverity.WARNING

def test_openai_compatible_provider_translates_http_429_to_rate_limit_error() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": "30"},
            json={"error": {"message": "Rate limit exceeded"}},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatibleLLMProvider(
        base_url="http://localhost:8000/v1",
        model_id="test-model",
        profile_name=ModelProfileName.GEMMA_3_4B.value,
        client=client,
    )

    try:
        try:
            llm.generate([ChatMessage(role="user", content="Test")])
        except LLMRateLimitError as exc:
            assert exc.retry_after == "30"
            assert "rate limit" in str(exc).lower()
        else:
            raise AssertionError("Expected LLMRateLimitError for HTTP 429")

        assert calls == 1
    finally:
        client.close()


def test_ollama_provider_passes_configured_context_length() -> None:
    captured_payload: dict = {}
    captured_path: str = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_path
        captured_path = request.url.path
        captured_payload.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "ibm/granite4.2:3b",
                "message": {
                    "role": "assistant",
                    "content": '{"status": "READY"}',
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 25,
                "eval_count": 12,
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatibleLLMProvider(
        base_url="http://localhost:11434/v1",
        model_id="ibm/granite4.2:3b",
        context_length=4096,
        max_tokens=2048,
        temperature=0.0,
        use_ollama_native_api=True,
        client=client,
    )

    try:
        response = llm.generate(
            [ChatMessage(role="user", content="Return READY")],
            json_mode=True,
        )

        assert response.content == '{"status": "READY"}'
        assert response.model_id == "ibm/granite4.2:3b"
        assert response.prompt_tokens == 25
        assert response.completion_tokens == 12

        assert captured_path == "/api/chat"
        assert captured_payload["model"] == "ibm/granite4.2:3b"
        assert captured_payload["stream"] is False
        assert captured_payload["think"] is False
        assert captured_payload["format"] == "json"

        assert captured_payload["options"]["num_ctx"] == 4096
        assert captured_payload["options"]["num_predict"] == 2048
        assert captured_payload["options"]["temperature"] == 0.0
    finally:
        client.close()

def test_hosted_provider_does_not_receive_ollama_options() -> None:
    captured_payload: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "hosted-model",
                "choices": [{"message": {"content": "OK"}}],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    llm = OpenAICompatibleLLMProvider(
        base_url="https://api.example.com/v1",
        model_id="hosted-model",
        context_length=4096,
        client=client,
    )

    try:
        llm.generate([ChatMessage(role="user", content="Reply OK")])
        assert "options" not in captured_payload
    finally:
        client.close()


def test_pipeline_upgrades_pk_counts_to_distinct_when_fanout_survives_retries() -> None:
    fanout_sql = (
        "SELECT b.branch_name, "
        "COUNT(DISTINCT a.customer_id) AS customer_count, "
        "COUNT(e.employee_id) AS employee_count, "
        "COUNT(a.account_id) AS account_count "
        "FROM public.branches b "
        "LEFT JOIN public.accounts a ON b.branch_id = a.branch_id "
        "LEFT JOIN public.employees e ON b.branch_id = e.branch_id "
        "GROUP BY b.branch_name "
        "ORDER BY customer_count DESC"
    )
    payload = json.dumps({
        "sql": fanout_sql,
        "parameters": [],
        "referenced_tables": ["public.branches", "public.accounts", "public.employees"],
        "referenced_columns": [],
        "explanation": {"summary": "Compare branches by customer, employee, and account counts."},
    })

    llm = MockLLMProvider(responses=[payload, payload, payload])
    pipeline = NL2SQLPipeline(
        llm_provider=llm,
        retriever=_make_retriever(),
        settings=NL2SQLSettings(max_correction_retries=2),
    )

    response = pipeline.run(
        NL2SQLRequest(
            question="Compare all bank branches based on the number of customers, employees, and accounts.",
            catalog=make_banking_catalog(),
            linking_result=make_sample_linking_result(),
        )
    )

    assert response.status == PipelineStatus.SQL_READY
    assert response.generated_sql is not None
    sql_low = response.generated_sql.sql.lower()
    assert "count(distinct e.employee_id)" in sql_low
    assert "count(distinct a.account_id)" in sql_low
    assert not any(i.code == "JOIN_AGGREGATION_FANOUT" for i in response.validation_issues)
    assert "pre-aggregating each 1:N child table" in llm.calls[1][0].content
