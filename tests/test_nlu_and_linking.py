"""Tests for NLU extraction and hybrid schema linking."""

from __future__ import annotations

from nl2sql.contracts.upstream import IntentType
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


def test_find_fk_join_paths_supports_two_hop_banking_chain() -> None:
    catalog = make_banking_catalog()
    paths = find_fk_join_paths(["public.customers", "public.card_transactions"], catalog)
    assert len(paths) == 1
    assert len(paths[0].join_conditions) == 2
