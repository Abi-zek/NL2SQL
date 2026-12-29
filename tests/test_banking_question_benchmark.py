from nl2sql.contracts.pipeline import ClarificationAnswer, RetrievedContext
from nl2sql.linking.schema_linker import HybridSchemaLinker
from nl2sql.nlu import NLUExtractor
from nl2sql.pipeline.ambiguity import AmbiguityDetector
from nl2sql.prompts.builder import PromptBuilder
from tests.fixtures.banking_context import make_banking_catalog
from tests.fixtures.banking_question_benchmark import make_banking_100_question_suite


def test_generation_prompt_fallback_includes_linked_tables_not_full_catalog() -> None:
    catalog = make_banking_catalog()
    question = (
        "Show each customer with total account balance, total loan amount, "
        "total principal repaid and total card spending."
    )
    nlu = NLUExtractor().extract(question)
    linking = HybridSchemaLinker().link(question, catalog, nlu_analysis=nlu)
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version=catalog.metadata_version,
    )

    messages = PromptBuilder().build_generation_messages(
        question, catalog, linking, retrieved, nlu_analysis=nlu
    )
    user_prompt = messages[1]["content"]

    assert "- public.customers:" in user_prompt
    assert "- public.accounts:" in user_prompt
    assert "- public.loan_payments:" in user_prompt
    assert "- public.card_transactions:" in user_prompt
    assert "- public.support_tickets:" not in user_prompt


def test_user_banking_benchmark_has_grounded_links_for_all_100_questions() -> None:
    cases = make_banking_100_question_suite()

    assert len(cases) == 100
    assert [case.case_id for case in cases] == [
        f"bank-q{question_id:03}" for question_id in range(1, 101)
    ]
    for case in cases:
        linked_tables = {
            f"{candidate.schema_name}.{candidate.table_name}".lower()
            for candidate in case.request.linking_result.linked_candidates
        }
        expected_tables = {table.lower() for table in case.expected_tables}
        assert expected_tables <= linked_tables, (
            f"{case.case_id} is missing linked tables "
            f"{sorted(expected_tables - linked_tables)}"
        )


def test_unknown_defaulted_status_asks_then_resolves_to_verified_loan_status() -> None:
    catalog = make_banking_catalog()
    question = (
        "Identify customers with active or defaulted loans whose principal repayments "
        "are significantly lower than their original loan amounts."
    )
    nlu = NLUExtractor().extract(question)
    linking = HybridSchemaLinker().link(question, catalog, nlu_analysis=nlu)
    retrieved = RetrievedContext(
        connection_id=catalog.connection_id,
        metadata_version=catalog.metadata_version,
    )
    detector = AmbiguityDetector()

    issues, questions = detector.detect(
        question, catalog, linking, retrieved, nlu_analysis=nlu
    )
    assert any(issue.term == "defaulted loan status" for issue in issues)
    assert len(questions) == 1

    updated_linking, resolved, updated_nlu = detector.apply_clarifications(
        catalog,
        linking,
        [ClarificationAnswer(question_id=questions[0].question_id, free_text="Closed")],
        questions,
        nlu_analysis=nlu,
    )
    assert resolved[0].is_resolved is True
    assert resolved[0].applied_constraint == "filter:public.loans.status=Closed"
    assert any(
        candidate.table_name == "loans" and candidate.column_name == "status"
        for candidate in updated_linking.linked_candidates
    )
    assert updated_nlu is not None
    assert any(
        entity.entity_type == "filter_value" and entity.text == "Closed"
        for entity in updated_nlu.entities
    )
