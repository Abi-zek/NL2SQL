"""Generalization checks for the optional grammar-backed NLU path."""

from __future__ import annotations

import pytest

from nl2sql.nlu import NLUExtractor

spacy = pytest.importorskip("spacy")
if not spacy.util.is_package("en_core_web_sm"):
    pytest.skip("optional en_core_web_sm model is not installed", allow_module_level=True)


@pytest.fixture
def extractor() -> NLUExtractor:
    return NLUExtractor(require_grammar=True)


def test_grouped_customer_count_keeps_entity_metric_and_dimension(extractor: NLUExtractor) -> None:
    analysis = extractor.extract("Show total number of customers grouped by city")

    assert analysis.intent.value == "grouping"
    assert "customers" in [item.lower() for item in analysis.business_entities]
    assert "city" in [item.lower() for item in analysis.grouping]
    assert "COUNT(customers)" in analysis.metrics


def test_requested_branch_name_and_loan_metrics(extractor: NLUExtractor) -> None:
    analysis = extractor.extract(
        "Show each branch name, number of loans issued, and total loan amount."
    )

    assert "branch name" in [item.lower() for item in analysis.dimensions]
    assert "branch" in [item.lower() for item in analysis.business_entities]
    assert "loans" in [item.lower() for item in analysis.business_entities]
    assert "each branch" not in [item.lower() for item in analysis.business_entities]
    assert "COUNT(loans)" in analysis.metrics
    assert "SUM(loan amount)" in analysis.metrics


def test_identifier_after_possessive_with_phrase_is_requested(extractor: NLUExtractor) -> None:
    analysis = extractor.extract(
        "Provide me with account id and branch id of the customer with his IFSC code."
    )

    assert {"account id", "branch id", "ifsc code"}.issubset(
        {item.lower() for item in analysis.dimensions}
    )
    assert "customer" in [item.lower() for item in analysis.business_entities]


def test_agent_phrase_is_not_grouping_and_sort_attribute_is_not_dimension(
    extractor: NLUExtractor,
) -> None:
    analysis = extractor.extract(
        "shows top 10 loan amounts taken by customers and their interest rates "
        "sorted by customer id"
    )

    assert analysis.limit_value == 10
    assert any("loan amounts" in item.lower() for item in analysis.metrics)
    assert any("interest rates" in item.lower() for item in analysis.metrics)
    assert any(item.lower() == "customer id" for item in analysis.sorting)
    assert "customer id" not in [item.lower() for item in analysis.dimensions]
    assert "by customer" not in [item.lower() for item in analysis.business_entities]
    assert not analysis.grouping


def test_grouping_and_sorting_roles_remain_distinct(extractor: NLUExtractor) -> None:
    grouped = extractor.extract("List loans grouped by customers")
    sorted_query = extractor.extract("List loans sorted by customer ID")
    agent_phrase = extractor.extract("List loans taken by customers")

    assert "customers" in [item.lower() for item in grouped.grouping]
    assert any("customer id" in item.lower() for item in sorted_query.sorting)
    assert sorted_query.intent != grouped.intent
    assert not agent_phrase.grouping


def test_multiple_grouping_dimensions_are_retained(extractor: NLUExtractor) -> None:
    analysis = extractor.extract("Show loan totals grouped by branch and city")

    assert {"branch", "city"}.issubset({item.lower() for item in analysis.grouping})
    assert any("loan totals" in item.lower() for item in analysis.metrics)


def test_aggregation_operations_are_distinct(extractor: NLUExtractor) -> None:
    total = extractor.extract("Show total loan amount")
    average = extractor.extract("Show average account balance")
    count = extractor.extract("Show number of customers")
    maximum = extractor.extract("Show maximum loan amount")

    assert "SUM(loan amount)" in total.metrics
    assert "AVG(account balance)" in average.metrics
    assert "COUNT(customers)" in count.metrics
    assert "MAX(loan amount)" in maximum.metrics


def test_each_entity_is_not_automatically_grouping(extractor: NLUExtractor) -> None:
    analysis = extractor.extract(
        "Show loan amount and interest rate for each customer"
    )

    assert "customer" in [item.lower() for item in analysis.business_entities]
    assert not analysis.grouping


def test_highest_and_lowest_express_sort_direction(extractor: NLUExtractor) -> None:
    highest = extractor.extract("Show highest loan amounts")
    lowest = extractor.extract("Show lowest account balances")

    assert any(item.lower().endswith("desc") for item in highest.sorting)
    assert any(item.lower().endswith("asc") for item in lowest.sorting)


def test_unspecified_sort_direction_is_not_filled_in(extractor: NLUExtractor) -> None:
    analysis = extractor.extract("Show customers sorted by customer ID")

    assert analysis.sorting == ["customer ID"]
    sort_entity = next(entity for entity in analysis.entities if entity.entity_type == "sort")
    assert sort_entity.normalized_value is None


def test_filters_keep_entities_values_and_numeric_threshold(extractor: NLUExtractor) -> None:
    analysis = extractor.extract(
        "Find customers with active accounts and balance greater than 5000"
    )

    assert {"customers", "accounts"}.issubset(
        {item.lower() for item in analysis.business_entities}
    )
    assert any("active" in item.lower() for item in analysis.filters)
    assert any("5000" in item for item in analysis.filters)
    assert not analysis.grouping

def test_universal_and_negative_existence_constraints_are_distinct(
    extractor: NLUExtractor,
) -> None:
    analysis = extractor.extract(
        "Find customers who have transacted at every branch "
        "but have never made a failed transaction."
    )

    assert analysis.business_entities == ["customers"]
    assert not analysis.grouping
    assert analysis.universal_constraints == ["at every branch"]
    assert analysis.negative_existence_constraints == [
        "never made a failed transaction"
    ]
    assert not any("failed" in item.lower() for item in analysis.filters)

def test_additive_fields_and_relative_clause_filter_are_extracted(
    extractor: NLUExtractor,
) -> None:
    analysis = extractor.extract(
        "Show me the names of customers who have made fraudulent transactions, "
        "along with their card types, transaction amounts, transaction dates, "
        "and merchant categories."
    )

    dimensions = {item.lower() for item in analysis.dimensions}

    assert any("names" in item for item in dimensions)
    assert "card types" in dimensions
    assert "transaction dates" in dimensions
    assert "merchant categories" in dimensions
    assert any("transaction amounts" in item.lower() for item in analysis.metrics)
    assert "transactions = fraudulent" in [
        item.lower() for item in analysis.filters
    ]
    assert "customers" in {item.lower() for item in analysis.business_entities}


def test_customer_loan_repayment_measures_are_extracted_independently(
    extractor: NLUExtractor,
) -> None:
    analysis = extractor.extract(
        "Show me each customer's loan amount, total amount paid towards the loan, "
        "total principal paid, total interest paid, and the number of late payments."
    )

    normalized_metrics = {item.lower() for item in analysis.metrics}

    assert "sum(amount paid towards loan)" in normalized_metrics
    assert "sum(principal paid)" in normalized_metrics
    assert "sum(interest paid)" in normalized_metrics
    assert "count(late payments)" in normalized_metrics
    assert any("loan amount" in item for item in normalized_metrics)
    assert "customer" in {item.lower() for item in analysis.business_entities}


def test_counting_a_business_concept_does_not_make_it_a_table(
    extractor: NLUExtractor,
) -> None:
    analysis = extractor.extract("Show the number of late payments")

    assert "COUNT(late payments)" in analysis.metrics
    assert "late payments" in {item.lower() for item in analysis.business_entities}
    assert not any(
        entity.entity_type == "table"
        and entity.text.lower() == "late payments"
        for entity in analysis.entities
    )


def test_grammar_preserves_paid_aggregation_targets_and_context() -> None:
    from nl2sql.nlu.grammar import interpret_grammar, parse_english

    question = (
        "Show me each customer's loan amount, total amount paid towards the loan, "
        "total principal paid, total interest paid, and the number of late payments."
    )
    facts = interpret_grammar(parse_english(question), ())

    targets = {
        fact.operation.value: []
        for fact in facts.aggregations
    }
    for fact in facts.aggregations:
        targets[fact.operation.value].append(fact.target.normalized)

    assert "amount pay towards loan" in targets["SUM"]
    assert "principal pay" in targets["SUM"]
    assert "interest pay" in targets["SUM"]
    assert "late payment" in targets["COUNT"]

    sum_targets = [
        fact.target.text.lower()
        for fact in facts.aggregations
        if fact.operation.value == "SUM"
    ]
    assert any("amount paid towards loan" in target for target in sum_targets)
    assert any("principal paid" in target for target in sum_targets)
    assert any("interest paid" in target for target in sum_targets)

