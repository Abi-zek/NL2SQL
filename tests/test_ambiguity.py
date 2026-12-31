"""Tests for deterministic and LLM-assisted ambiguity detection."""

import json

from nl2sql.contracts.pipeline import ClarificationAnswer, RetrievedContext
from nl2sql.contracts.upstream import IntentType, LinkedCandidate, SchemaLinkingResult
from nl2sql.pipeline.ambiguity import AmbiguityDetector
from nl2sql.providers.mock import MockLLMProvider
from tests.fixtures.sample_context import make_sample_catalog, make_sample_linking_result


def test_detects_unresolved_entities_and_skips_after_clarification() -> None:
    catalog = make_sample_catalog()
    linking = make_sample_linking_result().model_copy(
        update={"unresolved_terms": ["margin"]}
    )
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    detector = AmbiguityDetector()

    issues, questions = detector.detect("Show margin by region", catalog, linking, retrieved)
    assert len(issues) == 1
    assert issues[0].term == "margin"
    assert len(questions) == 1

    # Once user clarifies, pipeline should proceed without looping.
    answers = [
        ClarificationAnswer(
            question_id=questions[0].question_id,
            free_text="Use net_sales_amount",
        )
    ]
    issues_after, questions_after = detector.detect(
        "Show margin by region", catalog, linking, retrieved, clarifications=answers
    )
    assert issues_after == []
    assert questions_after == []


def test_detects_competing_close_candidates() -> None:
    catalog = make_sample_catalog()
    linking = SchemaLinkingResult(
        intent=IntentType.FILTERING,
        linked_candidates=[
            LinkedCandidate(
                entity_text="location",
                object_type="column",
                schema_name="public",
                table_name="dim_geography",
                column_name="region_name",
                confidence=0.81,
            ),
            LinkedCandidate(
                entity_text="location",
                object_type="column",
                schema_name="public",
                table_name="dim_geography",
                column_name="country_code",
                confidence=0.77,
            ),
        ],
        overall_confidence=0.85,
    )
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    detector = AmbiguityDetector()

    issues, questions = detector.detect("Sales by location", catalog, linking, retrieved)
    assert len(issues) == 1
    assert "public.dim_geography.region_name" in questions[0].options
    assert "public.dim_geography.country_code" in questions[0].options


def test_optional_llm_ambiguity_check_flags_missing_timeframe() -> None:
    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    mock_llm = MockLLMProvider(
        responses=[
            json.dumps(
                {
                    "is_ambiguous": True,
                    "issues": [
                        {
                            "term": "recent",
                            "ambiguity_type": "missing_timeframe",
                            "question": "Which date range should 'recent' cover?",
                            "options": ["Last 7 days", "Last 30 days", "Current quarter"],
                        }
                    ],
                }
            )
        ]
    )
    detector = AmbiguityDetector(llm_provider=mock_llm)

    issues, questions = detector.detect(
        "Show recent revenue by region",
        catalog,
        linking,
        retrieved,
        use_llm=True,
    )
    assert len(issues) == 1
    assert issues[0].term == "recent"
    assert questions[0].options == ["Last 7 days", "Last 30 days", "Current quarter"]


def test_skips_column_tie_when_covered_by_linked_table_column() -> None:
    catalog = make_sample_catalog()
    linking = SchemaLinkingResult(
        intent=IntentType.RETRIEVAL,
        linked_candidates=[
            LinkedCandidate(
                entity_text="loans",
                object_type="table",
                schema_name="public",
                table_name="loans",
                confidence=0.88,
            ),
            LinkedCandidate(
                entity_text="loan amount",
                object_type="column",
                schema_name="public",
                table_name="loans",
                column_name="loan_amount",
                confidence=0.99,
            ),
            LinkedCandidate(
                entity_text="amount",
                object_type="column",
                schema_name="public",
                table_name="card_transactions",
                column_name="amount",
                confidence=0.86,
            ),
            LinkedCandidate(
                entity_text="amount",
                object_type="column",
                schema_name="public",
                table_name="transactions",
                column_name="amount",
                confidence=0.86,
            ),
        ],
        overall_confidence=0.91,
    )
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    detector = AmbiguityDetector()

    issues, questions = detector.detect(
        "Show me customers who have taken loans and their loan amounts",
        catalog,
        linking,
        retrieved,
    )
    assert issues == []
    assert questions == []


def test_skips_shared_id_join_key_tie() -> None:
    catalog = make_sample_catalog()
    linking = SchemaLinkingResult(
        intent=IntentType.RETRIEVAL,
        linked_candidates=[
            LinkedCandidate(
                entity_text="loans",
                object_type="table",
                schema_name="public",
                table_name="loans",
                confidence=0.88,
            ),
            LinkedCandidate(
                entity_text="customers",
                object_type="table",
                schema_name="public",
                table_name="customers",
                confidence=0.88,
            ),
            LinkedCandidate(
                entity_text="customer id",
                object_type="column",
                schema_name="public",
                table_name="loans",
                column_name="customer_id",
                confidence=0.95,
            ),
            LinkedCandidate(
                entity_text="customer id",
                object_type="column",
                schema_name="public",
                table_name="customers",
                column_name="customer_id",
                confidence=0.95,
            ),
        ],
        overall_confidence=0.90,
    )
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    detector = AmbiguityDetector()

    issues, questions = detector.detect(
        "Show each loan with its customer ID",
        catalog,
        linking,
        retrieved,
    )
    assert issues == []
    assert questions == []
