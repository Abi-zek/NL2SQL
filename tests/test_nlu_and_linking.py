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


def test_account_holder_query_links_customers_and_join_with_enriched_spec() -> None:
    import json
    from pathlib import Path
    from nl2sql.contracts.upstream import ColumnMetadata, ForeignKeyRelation, MetadataCatalog, TableMetadata

    spec = json.loads(Path("data/bankcorp_semantic_spec.json").read_text(encoding="utf-8"))
    tables = [
        TableMetadata(
            schema_name=t["schema_name"],
            table_name=t["table_name"],
            description=t["business_description"],
            synonyms=t.get("synonyms", []),
            columns=[
                ColumnMetadata(
                    name=c["column_name"],
                    data_type="text",
                    description=c["business_description"],
                    synonyms=c.get("synonyms", []),
                    sample_values=c.get("sample_values", []),
                )
                for c in t["columns"]
            ],
        )
        for t in spec["tables"]
    ]
    fks = [
        ForeignKeyRelation(
            from_schema="public",
            from_table="accounts",
            from_column="customer_id",
            to_schema="public",
            to_table="customers",
            to_column="customer_id",
        )
    ]
    catalog = MetadataCatalog(
        connection_id="conn-bankcorp",
        database_name="bankcorp",
        metadata_version="1.0",
        dialect="postgresql",
        tables=tables,
        foreign_keys=fks,
    )
    linker = HybridSchemaLinker(max_candidates=20)
    result = linker.link(
        "select branch id along with the name of account holders along with their account id",
        catalog,
    )

    linked_cols = {(c.table_name, c.column_name) for c in result.linked_candidates if c.object_type == "column"}
    assert ("accounts", "branch_id") in linked_cols
    assert ("accounts", "account_id") in linked_cols
    assert ("customers", "name") in linked_cols
    assert any(
        "accounts.customer_id" in " ".join(jp.join_conditions).lower()
        and "customers.customer_id" in " ".join(jp.join_conditions).lower()
        for jp in result.kg_context.verified_join_paths
    )


def test_unresolved_non_metric_phrase_is_flagged() -> None:
    catalog = make_banking_catalog()
    linker = HybridSchemaLinker()
    result = linker.link("select branch id and wealth segment", catalog)
    assert any("wealth" in term for term in result.unresolved_terms)


def test_transaction_history_query_links_branches_and_branch_name() -> None:
    import json
    from pathlib import Path
    from nl2sql.contracts.upstream import ColumnMetadata, ForeignKeyRelation, MetadataCatalog, TableMetadata

    spec = json.loads(Path("data/bankcorp_semantic_spec.json").read_text(encoding="utf-8"))
    tables = [
        TableMetadata(
            schema_name=t["schema_name"],
            table_name=t["table_name"],
            description=t["business_description"],
            synonyms=t.get("synonyms", []),
            columns=[
                ColumnMetadata(
                    name=c["column_name"],
                    data_type="text",
                    description=c["business_description"],
                    synonyms=c.get("synonyms", []),
                    sample_values=c.get("sample_values", []),
                )
                for c in t["columns"]
            ],
        )
        for t in spec["tables"]
    ]
    fks = [
        ForeignKeyRelation(
            from_schema="public", from_table="accounts", from_column="customer_id",
            to_schema="public", to_table="customers", to_column="customer_id",
        ),
        ForeignKeyRelation(
            from_schema="public", from_table="accounts", from_column="branch_id",
            to_schema="public", to_table="branches", to_column="branch_id",
        ),
        ForeignKeyRelation(
            from_schema="public", from_table="transactions", from_column="account_id",
            to_schema="public", to_table="accounts", to_column="account_id",
        ),
    ]
    catalog = MetadataCatalog(
        connection_id="conn-bankcorp",
        database_name="bankcorp",
        metadata_version="1.0",
        dialect="postgresql",
        tables=tables,
        foreign_keys=fks,
    )
    linker = HybridSchemaLinker()
    result = linker.link(
        "Show me the transaction history of customers, including their names, account numbers, "
        "transaction dates, transaction types, transaction amounts, and the name of branch where "
        "their accounts are maintained.",
        catalog,
    )

    linked_tables = {c.table_name for c in result.linked_candidates if c.object_type == "table"}
    linked_cols = {(c.table_name, c.column_name) for c in result.linked_candidates if c.object_type == "column"}
    assert {"accounts", "customers", "transactions", "branches"}.issubset(linked_tables)
    assert ("branches", "branch_name") in linked_cols
    assert any(
        "accounts.branch_id" in " ".join(jp.join_conditions).lower()
        and "branches.branch_id" in " ".join(jp.join_conditions).lower()
        for jp in result.kg_context.verified_join_paths
    )


def test_fraud_customers_query_promotes_bridge_table_cards() -> None:
    catalog = make_banking_catalog()
    linker = HybridSchemaLinker()
    result = linker.link(
        "Find customers who have the highest number of fraudulent transactions.",
        catalog,
    )

    linked_tables = {c.table_name for c in result.linked_candidates if c.object_type == "table"}
    assert "customers" in linked_tables
    assert "card_transactions" in linked_tables
    assert "cards" in linked_tables
    assert any(
        "card_transactions.card_id" in " ".join(jp.join_conditions).lower()
        and "cards.customer_id" in " ".join(jp.join_conditions).lower()
        for jp in result.kg_context.verified_join_paths
    )


def test_simple_business_language_loan_query_has_no_false_clarification() -> None:
    import json
    from pathlib import Path
    from nl2sql.contracts.pipeline import RetrievedContext
    from nl2sql.contracts.upstream import ColumnMetadata, MetadataCatalog, TableMetadata
    from nl2sql.pipeline.ambiguity import AmbiguityDetector

    spec = json.loads(Path("data/bankcorp_semantic_spec.json").read_text(encoding="utf-8"))
    tables = [
        TableMetadata(
            schema_name=t["schema_name"],
            table_name=t["table_name"],
            description=t["business_description"],
            synonyms=t.get("synonyms", []),
            columns=[
                ColumnMetadata(
                    name=c["column_name"],
                    data_type="text",
                    description=c["business_description"],
                    synonyms=c.get("synonyms", []),
                    sample_values=c.get("sample_values", []),
                )
                for c in t["columns"]
            ],
        )
        for t in spec["tables"]
    ]
    catalog = MetadataCatalog(
        connection_id="conn-bankcorp",
        database_name="bankcorp",
        metadata_version="1.0",
        dialect="postgresql",
        tables=tables,
        foreign_keys=[],
    )
    question = (
        "Show me the names of customers who have taken loans, along with their loan amounts, "
        "interest rates, loan statuses, and the branches responsible for those loans."
    )
    linker = HybridSchemaLinker()
    linking = linker.link(question, catalog)
    assert linking.unresolved_terms == []

    detector = AmbiguityDetector()
    issues, questions = detector.detect(
        question,
        catalog,
        linking,
        RetrievedContext(connection_id=catalog.connection_id, metadata_version="1.0"),
    )
    assert issues == []
    assert questions == []
