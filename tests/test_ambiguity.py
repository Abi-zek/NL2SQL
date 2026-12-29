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
