"""Tests for deterministic and LLM-assisted ambiguity detection."""

import json

from nl2sql.contracts.pipeline import (
    AmbiguityType,
    ClarificationAnswer,
    ClarificationQuestion,
    RetrievedContext,
)
from nl2sql.contracts.upstream import (
    ColumnMetadata,
    IntentType,
    LinkedCandidate,
    MetadataCatalog,
    SchemaLinkingResult,
    TableMetadata,
)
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
    effective_linking, resolved, _ = detector.apply_clarifications(
        catalog,
        linking,
        answers,
        questions,
    )
    issues_after, questions_after = detector.detect(
        "Show margin by region",
        catalog,
        effective_linking,
        retrieved,
        clarification_questions=questions,
        resolved_clarifications=resolved,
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


def test_cross_table_duplicate_column_resolved_by_owning_entity_without_clarification() -> None:
    from nl2sql.contracts.upstream import ColumnMetadata, MetadataCatalog, TableMetadata
    from nl2sql.linking import HybridSchemaLinker

    catalog = MetadataCatalog(
        connection_id="conn-city",
        database_name="bankcorp",
        metadata_version="v1.0",
        tables=[
            TableMetadata(
                table_name="customers",
                columns=[
                    ColumnMetadata(name="customer_id", data_type="integer", is_primary_key=True),
                    ColumnMetadata(name="city", data_type="text"),
                ],
            ),
            TableMetadata(
                table_name="branches",
                columns=[
                    ColumnMetadata(name="branch_id", data_type="integer", is_primary_key=True),
                    ColumnMetadata(name="city", data_type="text"),
                ],
            ),
            TableMetadata(
                table_name="transactions",
                columns=[
                    ColumnMetadata(name="transaction_id", data_type="integer", is_primary_key=True),
                    ColumnMetadata(name="city", data_type="text"),
                    ColumnMetadata(name="amount", data_type="numeric"),
                ],
            ),
        ],
    )
    linker = HybridSchemaLinker()
    detector = AmbiguityDetector()
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")

    # Clear context: customers.city must resolve automatically without clarification
    clear_q = "Show the total number of customers grouped by city"
    clear_link = linker.link(clear_q, catalog)
    issues, questions = detector.detect(clear_q, catalog, clear_link, retrieved)
    assert issues == []
    assert questions == []

    # Genuine ambiguity: no owning table mentioned for 'city'
    amb_q = "Show total amount by city"
    amb_link = linker.link(amb_q, catalog)
    amb_issues, amb_questions = detector.detect(amb_q, catalog, amb_link, retrieved)
    assert len(amb_issues) >= 1
    assert any(i.term == "city" for i in amb_issues)
    assert any(len(q.options) >= 2 for q in amb_questions)


def test_account_context_resolves_transactions_amount_over_card_transactions() -> None:
    from nl2sql.linking import HybridSchemaLinker
    from nl2sql.nlu import NLUExtractor
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    question = "Show the top 10 customers who have spent the highest total amount through their bank accounts."
    nlu_analysis = NLUExtractor().extract(question)
    linking = HybridSchemaLinker().link(question, catalog, nlu_analysis=nlu_analysis)
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version=catalog.metadata_version)

    issues, questions = AmbiguityDetector().detect(
        question,
        catalog,
        linking,
        retrieved,
        nlu_analysis=nlu_analysis,
    )
    assert issues == []
    assert questions == []
    amount_cols = [c for c in linking.linked_candidates if c.column_name == "amount"]
    assert amount_cols
    assert amount_cols[0].table_name == "transactions"
    if len(amount_cols) > 1:
        assert amount_cols[0].confidence - amount_cols[1].confidence > 0.12


def test_fk_equivalent_join_keys_never_trigger_column_clarification() -> None:
    from nl2sql.linking import HybridSchemaLinker
    from nl2sql.nlu import NLUExtractor
    from tests.fixtures.banking_context import make_banking_catalog

    catalog = make_banking_catalog()
    question = (
        "Show me the transaction history of customers, including their names, account id, "
        "transaction dates, transaction types, transaction amounts, and the branch where their "
        "accounts are maintained"
    )
    nlu_analysis = NLUExtractor().extract(question)
    linking = HybridSchemaLinker().link(question, catalog, nlu_analysis=nlu_analysis)
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version=catalog.metadata_version)

    issues, questions = AmbiguityDetector().detect(
        question,
        catalog,
        linking,
        retrieved,
        nlu_analysis=nlu_analysis,
    )
    assert issues == []
    assert questions == []



def test_possessive_pronoun_attribute_ownership_resolves_state_to_customers() -> None:
    from nl2sql.linking import HybridSchemaLinker
    from nl2sql.nlu import NLUExtractor

    question = (
        "Find customers who have accounts in every branch in their state, "
        "but do not have any account with a closed status."
    )
    catalog = MetadataCatalog(
        connection_id="ownership-regression",
        database_name="bankcorp",
        metadata_version="v1",
        tables=[
            TableMetadata(
                table_name="customers",
                columns=[
                    ColumnMetadata(name="customer_id", data_type="integer"),
                    ColumnMetadata(name="state", data_type="text"),
                ],
            ),
            TableMetadata(
                table_name="branches",
                columns=[
                    ColumnMetadata(name="branch_id", data_type="integer"),
                    ColumnMetadata(name="state", data_type="text"),
                ],
            ),
            TableMetadata(
                table_name="accounts",
                columns=[
                    ColumnMetadata(name="account_id", data_type="integer"),
                    ColumnMetadata(name="customer_id", data_type="integer"),
                    ColumnMetadata(name="branch_id", data_type="integer"),
                    ColumnMetadata(name="status", data_type="text"),
                ],
            ),
        ],
    )
    nlu = NLUExtractor().extract(question)
    linking = HybridSchemaLinker().link(question, catalog)
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version=catalog.metadata_version,
    )

    state_candidates = [
        candidate
        for candidate in linking.linked_candidates
        if candidate.entity_text.lower() == "state"
    ]
    assert {
        f"{candidate.schema_name}.{candidate.table_name}.{candidate.column_name}"
        for candidate in state_candidates
    } == {"public.customers.state", "public.branches.state"}

    assert [
        (hint.attribute, hint.owner)
        for hint in nlu.ownership_hints
    ] == [("state", "customers")]

    issues, questions = AmbiguityDetector().detect(
        question,
        catalog,
        linking,
        retrieved,
        nlu_analysis=nlu,
    )

    assert not any(issue.term == "state" for issue in issues)
    assert not any(question.term == "state" for question in questions)


def test_clarification_scoping_only_resolves_answered_term() -> None:
    catalog = make_sample_catalog()
    linking = make_sample_linking_result().model_copy(
        update={"unresolved_terms": ["margin", "churn_rate"]}
    )
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    detector = AmbiguityDetector()

    issues, questions = detector.detect("Show margin and churn_rate by region", catalog, linking, retrieved)
    assert len(questions) == 2

    # Answering only 'margin' must keep 'churn_rate' unresolved
    answers = [ClarificationAnswer(question_id=questions[0].question_id, free_text="Use net_sales_amount")]
    effective_linking, resolved, _ = detector.apply_clarifications(
        catalog,
        linking,
        answers,
        questions,
    )
    rem_issues, rem_questions = detector.detect(
        "Show margin and churn_rate by region",
        catalog,
        effective_linking,
        retrieved,
        clarification_questions=questions,
        resolved_clarifications=resolved,
    )
    assert [i.term for i in rem_issues] == ["churn_rate"]
    assert len(rem_questions) == 1


def test_prompt_builder_passes_nlu_entities_and_preserves_question() -> None:
    from nl2sql.nlu import NLUExtractor
    from nl2sql.prompts.builder import PromptBuilder

    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    retrieved = RetrievedContext(connection_id=catalog.connection_id, metadata_version="v1.0")
    question = "Show the total revenue grouped by region ordered by revenue descending"
    nlu = NLUExtractor().extract(question)
    builder = PromptBuilder()

    amb_msgs = builder.build_ambiguity_messages(question, catalog, linking, retrieved, nlu_analysis=nlu)
    gen_msgs = builder.build_generation_messages(question, catalog, linking, retrieved, nlu_analysis=nlu)

    for msgs in (amb_msgs, gen_msgs):
        user_msg = msgs[1]["content"]
        assert f"User Question: {question}" in user_msg
        assert "STRUCTURED NLU ENTITIES & CONSTRAINTS" in user_msg
        assert "Dimensions / Grouping:" in user_msg
        assert "Sorting:" in user_msg


def _column_clarification_case(
    *,
    options: list[str] | None = None,
    unresolved_terms: list[str] | None = None,
) -> tuple[MetadataCatalog, SchemaLinkingResult, ClarificationQuestion]:
    catalog = MetadataCatalog(
        connection_id="conn-clarification",
        database_name="bankcorp",
        metadata_version="v1",
        tables=[
            TableMetadata(
                schema_name="public",
                table_name="transactions",
                columns=[ColumnMetadata(name="amount", data_type="numeric")],
            ),
            TableMetadata(
                schema_name="public",
                table_name="card_transactions",
                columns=[ColumnMetadata(name="amount", data_type="numeric")],
            ),
        ],
    )
    targets = options or [
        "public.transactions.amount",
        "public.card_transactions.amount",
    ]
    linking = SchemaLinkingResult(
        intent=IntentType.RETRIEVAL,
        linked_candidates=[
            LinkedCandidate(
                entity_text="amount",
                object_type="column",
                schema_name="public",
                table_name="transactions",
                column_name="amount",
                confidence=0.82,
            ),
            LinkedCandidate(
                entity_text="amount",
                object_type="column",
                schema_name="public",
                table_name="card_transactions",
                column_name="amount",
                confidence=0.81,
            ),
        ],
        unresolved_terms=unresolved_terms or [],
        overall_confidence=0.82,
    )
    question = ClarificationQuestion(
        question_id="q_amount",
        issue_id="iss_amount",
        term="amount",
        ambiguity_type=AmbiguityType.MULTIPLE_COLUMN_CANDIDATES,
        prompt="Which amount column?",
        candidate_options=targets,
        options=targets,
        metadata_version=catalog.metadata_version,
    )
    return catalog, linking, question


def test_qualified_amount_clarifications_select_exact_candidate() -> None:
    for selected, expected_table in (
        ("public.transactions.amount", "transactions"),
        ("public.card_transactions.amount", "card_transactions"),
    ):
        catalog, linking, question = _column_clarification_case()

        updated, records, _ = AmbiguityDetector.apply_clarifications(
            catalog,
            linking,
            [ClarificationAnswer(question_id=question.question_id, selected_option=selected)],
            [question],
        )

        assert len(records) == 1
        record = records[0]
        assert record.question_id == question.question_id
        assert record.issue_id == question.issue_id
        assert record.term == question.term
        assert record.ambiguity_type == question.ambiguity_type
        assert record.is_resolved is True
        assert record.resolved_columns == [selected]
        assert record.resolved_tables == [f"public.{expected_table}"]
        assert record.applied_constraint == f"column:{selected}"
        assert [
            f"{candidate.schema_name}.{candidate.table_name}.{candidate.column_name}"
            for candidate in updated.linked_candidates
            if candidate.entity_text == "amount"
        ] == [selected]


def test_bare_shared_column_answer_stays_ambiguous() -> None:
    catalog, linking, question = _column_clarification_case()

    _, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [ClarificationAnswer(question_id=question.question_id, free_text="amount")],
        [question],
    )

    assert records[0].is_resolved is False
    assert "ambiguous" in records[0].resolution_note.lower()


def test_table_qualified_column_fallback_resolves_unique_candidate() -> None:
    catalog, linking, question = _column_clarification_case()

    updated, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [
            ClarificationAnswer(
                question_id=question.question_id,
                free_text="transactions.amount",
            )
        ],
        [question],
    )

    assert records[0].is_resolved is True
    assert records[0].resolved_columns == ["public.transactions.amount"]
    assert [
        f"{candidate.schema_name}.{candidate.table_name}.{candidate.column_name}"
        for candidate in updated.linked_candidates
        if candidate.entity_text == "amount"
    ] == ["public.transactions.amount"]


def test_unissued_option_is_not_accepted() -> None:
    catalog, linking, question = _column_clarification_case()

    _, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [
            ClarificationAnswer(
                question_id=question.question_id,
                selected_option="public.accounts.amount",
            )
        ],
        [question],
    )

    assert records[0].is_resolved is False


def test_fully_qualified_candidate_must_exist_in_catalog() -> None:
    missing_target = "public.accounts.amount"
    catalog, linking, question = _column_clarification_case(options=[missing_target])

    _, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [ClarificationAnswer(question_id=question.question_id, selected_option=missing_target)],
        [question],
    )

    assert records[0].is_resolved is False
    assert records[0].resolved_columns == []


def test_resolved_column_issue_is_suppressed_but_unrelated_issue_remains() -> None:
    catalog, linking, question = _column_clarification_case(
        unresolved_terms=["unmapped_metric"]
    )
    updated, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [
            ClarificationAnswer(
                question_id=question.question_id,
                selected_option="public.transactions.amount",
            )
        ],
        [question],
    )
    updated = updated.model_copy(
        update={
            "linked_candidates": [
                *updated.linked_candidates,
                LinkedCandidate(
                    entity_text="amount",
                    object_type="column",
                    schema_name="public",
                    table_name="card_transactions",
                    column_name="amount",
                    confidence=0.81,
                ),
            ]
        }
    )
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version=catalog.metadata_version,
    )

    issues, questions = AmbiguityDetector().detect(
        "Show amount",
        catalog,
        updated,
        retrieved,
        clarification_questions=[question],
        resolved_clarifications=records,
    )

    assert [issue.term for issue in issues] == ["unmapped_metric"]
    assert [item.term for item in questions] == ["unmapped_metric"]


def test_resolved_column_issue_does_not_repeat_on_second_detection() -> None:
    catalog, linking, question = _column_clarification_case()
    updated, records, _ = AmbiguityDetector.apply_clarifications(
        catalog,
        linking,
        [
            ClarificationAnswer(
                question_id=question.question_id,
                selected_option="public.transactions.amount",
            )
        ],
        [question],
    )
    updated = updated.model_copy(
        update={
            "linked_candidates": [
                *updated.linked_candidates,
                LinkedCandidate(
                    entity_text="amount",
                    object_type="column",
                    schema_name="public",
                    table_name="card_transactions",
                    column_name="amount",
                    confidence=0.81,
                ),
            ]
        }
    )
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version=catalog.metadata_version,
    )

    issues, questions = AmbiguityDetector().detect(
        "Show amount",
        catalog,
        updated,
        retrieved,
        clarification_questions=[question],
        resolved_clarifications=records,
    )

    assert issues == []
    assert questions == []

def test_negative_existence_prompt_preserves_complete_entity_scope() -> None:
    from nl2sql.prompts.builder import PromptBuilder

    catalog = make_sample_catalog()
    linking = make_sample_linking_result()
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version="v1.0",
    )

    question = "Show entities that have no prohibited related records."
    builder = PromptBuilder()

    generation = builder.build_generation_messages(
        question, catalog, linking, retrieved
    )
    correction = builder.build_correction_messages(
        question, "SELECT 1", [], catalog, linking, retrieved
    )

    for messages in (generation, correction):
        system = messages[0]["content"].lower()
        assert "complete related-record set" in system
        assert "negative-existence conditions" in system
        assert "outer join" in system

