"""Tests for NLU extraction and hybrid schema linking."""

from __future__ import annotations

from nl2sql.contracts.upstream import (
    BusinessMetricDefinition,
    ExtractedEntity,
    IntentType,
    KnowledgeGraphContext,
)
from nl2sql.nlu.extractor import NLUAnalysis
from nl2sql.linking import HybridSchemaLinker, find_fk_join_paths
from nl2sql.nlu import NLUExtractor
from nl2sql.providers.mock import HashEmbeddingProvider
from nl2sql.retrieval.retriever import SemanticContextRetriever
from nl2sql.retrieval.store import InMemoryVectorStore
from tests.fixtures.banking_context import make_banking_catalog


def test_nlu_extractor_identifies_intent_limit_timeframe_and_filters() -> None:
    nlu = NLUExtractor()

    trend = nlu.extract("Show monthly total Deposit amount from transactions")
    assert trend.intent == IntentType.TREND
    assert trend.has_timeframe is True
    assert any(e.entity_type == "filter_value" and e.normalized_value == "Deposit" for e in trend.entities)

    ranking = nlu.extract("List the top 5 customers by account balance")
    assert ranking.intent == IntentType.RANKING
    assert ranking.limit_value == 5
    assert any(e.entity_type == "limit" and e.normalized_value == "5" for e in ranking.entities)


def test_hybrid_schema_linker_links_tables_columns_and_join_paths() -> None:
    catalog = make_banking_catalog()
    embedder = HashEmbeddingProvider(dimensions=128)
    store = InMemoryVectorStore(dimensions=128)
    retriever = SemanticContextRetriever(embedder, store, default_top_k=4)
    linker = HybridSchemaLinker(retriever=retriever)

    result = linker.link("Show total loan_amount for Active loans by branch state", catalog)

    linked_tables = {c.table_name for c in result.linked_candidates}
    assert "loans" in linked_tables
    assert "branches" in linked_tables
    assert result.overall_confidence > 0.5
    assert any(
        "loans.branch_id" in " ".join(jp.join_conditions).lower()
        and "branches.branch_id" in " ".join(jp.join_conditions).lower()
        for jp in result.kg_context.verified_join_paths
    )


def test_hybrid_schema_linker_flags_unresolved_metrics() -> None:
    catalog = make_banking_catalog()
    linker = HybridSchemaLinker()

    result = linker.link("Show delinquency rate by branch", catalog)
    assert any("delinquency" in term for term in result.unresolved_terms)


def test_metric_synonyms_resolve_unresolved_metrics() -> None:
    analysis = NLUAnalysis(
        entities=[
            ExtractedEntity(text="SUM(deposits)", entity_type="metric"),
        ]
    )
    kg_context = KnowledgeGraphContext(
        metrics=[
            BusinessMetricDefinition(
                name="Total Account Balance",
                description="Sum of current balances across customer accounts.",
                expression_hint="SUM(accounts.balance)",
                synonyms=["total deposits", "AUM"],
            )
        ]
    )

    unresolved = HybridSchemaLinker._find_unresolved_metrics(
        analysis, [], kg_context
    )

    assert unresolved == []


def test_unknown_metric_remains_unresolved_with_metric_synonyms() -> None:
    analysis = NLUAnalysis(
        entities=[
            ExtractedEntity(text="delinquency rate", entity_type="metric"),
        ]
    )
    kg_context = KnowledgeGraphContext(
        metrics=[
            BusinessMetricDefinition(
                name="Total Account Balance",
                description="Sum of current balances.",
                synonyms=["total deposits", "AUM"],
            )
        ]
    )

    unresolved = HybridSchemaLinker._find_unresolved_metrics(
        analysis, [], kg_context
    )

    assert unresolved == ["delinquency rate"]


def test_find_fk_join_paths_supports_two_hop_banking_chain() -> None:
    catalog = make_banking_catalog()
    paths = find_fk_join_paths(["public.customers", "public.card_transactions"], catalog)
    assert len(paths) == 1
    assert len(paths[0].join_conditions) == 2


def test_nlu_extractor_captures_entities_dimensions_metrics_sorting_and_constraints() -> None:
    nlu = NLUExtractor()
    q = (
        "Show the total number of customers onboarded after 2024-01-01 "
        "grouped by city ordered by count descending"
    )
    analysis = nlu.extract(q)

    assert analysis.intent == IntentType.GROUPING
    assert any("customer" in e.lower() for e in analysis.business_entities)
    assert "city" in [d.lower() for d in analysis.dimensions]
    assert "city" in [g.lower() for g in analysis.grouping]
    assert any("customer" in m.lower() for m in analysis.metrics)
    assert any("2024-01-01" in f for f in analysis.filters)
    assert any("2024-01-01" in t for t in analysis.time_constraints)
    assert any("desc" in s.lower() for s in analysis.sorting)
    assert any("group by city" in r.lower() for r in analysis.explicit_requirements)


def test_contextual_disambiguation_resolves_customers_city_and_avoids_spurious_joins() -> None:
    from nl2sql.contracts.upstream import ColumnMetadata, ForeignKeyRelation, MetadataCatalog, TableMetadata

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
                    ColumnMetadata(name="customer_id", data_type="integer", is_foreign_key=True),
                    ColumnMetadata(name="branch_id", data_type="integer", is_foreign_key=True),
                    ColumnMetadata(name="city", data_type="text"),
                    ColumnMetadata(name="amount", data_type="numeric"),
                ],
            ),
        ],
        foreign_keys=[
            ForeignKeyRelation(
                from_table="transactions",
                from_column="customer_id",
                to_table="customers",
                to_column="customer_id",
            ),
            ForeignKeyRelation(
                from_table="transactions",
                from_column="branch_id",
                to_table="branches",
                to_column="branch_id",
            ),
        ],
    )
    linker = HybridSchemaLinker()
    result = linker.link("Show the total number of customers grouped by city", catalog)

    city_cols = [c for c in result.linked_candidates if c.column_name == "city"]
    assert len(city_cols) == 1
    assert city_cols[0].table_name == "customers"
    linked_tables = {c.table_name for c in result.linked_candidates}
    assert linked_tables == {"customers"}
    assert result.kg_context.verified_join_paths == []

def test_loan_query_links_only_relevant_tables_and_columns() -> None:
    catalog = make_banking_catalog()
    linker = HybridSchemaLinker()

    question = (
        "Give me the names of customers who have taken loans, "
        "their loan amounts, interest rates, loan statuses, "
        "and the branch responsible for their loans."
    )

    result = linker.link(question, catalog)

    linked_tables = {
        f"{c.schema_name}.{c.table_name}"
        for c in result.linked_candidates
    }

    assert linked_tables == {
        "public.customers",
        "public.loans",
        "public.branches",
    }

    linked_columns = {
        f"{c.schema_name}.{c.table_name}.{c.column_name}"
        for c in result.linked_candidates
        if c.object_type == "column"
    }

    assert {
        "public.customers.name",
        "public.loans.loan_amount",
        "public.loans.interest_rate",
        "public.loans.status",
        "public.branches.branch_name",
    }.issubset(linked_columns)

    assert "public.transactions.amount" not in linked_columns
    assert "public.card_transactions.amount" not in linked_columns
    assert "public.loan_payments.amount_paid" not in linked_columns

    joins = result.kg_context.verified_join_paths

    assert len(joins) == 2
    assert all(
        "public.loans.customer_id = public.customers.customer_id"
        in join.join_conditions
        or "public.loans.branch_id = public.branches.branch_id"
        in join.join_conditions
        for join in joins
    )