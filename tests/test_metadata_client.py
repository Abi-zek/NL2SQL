"""Tests for Java metadata-service HTTP client and contract mappers."""

from __future__ import annotations

import json
import httpx

from nl2sql.clients import CatalogMapper, MetadataServiceClient, is_internal_app_table
from nl2sql.contracts.upstream import Dialect


def test_is_internal_app_table_filters_metadata_catalog_and_semantic_tables() -> None:
    assert is_internal_app_table("metadata_snapshots") is True
    assert is_internal_app_table("catalog_tables") is True
    assert is_internal_app_table("semantic_metrics") is True
    assert is_internal_app_table("nl2sql_semantic_chunks") is True
    assert is_internal_app_table("customers") is False
    assert is_internal_app_table("card_transactions") is False


def test_catalog_mapper_excludes_internal_tables_and_maps_fks() -> None:
    raw_metadata = {
        "databaseProductName": "PostgreSQL",
        "databaseProductVersion": "18.6",
        "databaseType": "postgresql",
        "catalog": "bankcorp",
        "extractedAt": "2026-12-18T12:00:00Z",
        "tables": [
            {
                "catalog": "bankcorp",
                "schema": "public",
                "name": "metadata_snapshots",
                "type": "TABLE",
                "columns": [{"name": "id", "typeName": "int8", "nullable": False}],
                "primaryKey": {"columnNames": ["id"]},
                "importedKeys": [],
            },
            {
                "catalog": "bankcorp",
                "schema": "public",
                "name": "customers",
                "type": "TABLE",
                "remarks": "Bank customers",
                "columns": [
                    {"name": "customer_id", "typeName": "int4", "nullable": False},
                    {"name": "name", "typeName": "text", "nullable": True},
                    {"name": "annual_income", "typeName": "numeric", "columnSize": 14, "decimalDigits": 2, "nullable": True},
                ],
                "primaryKey": {"columnNames": ["customer_id"]},
                "importedKeys": [],
            },
            {
                "catalog": "bankcorp",
                "schema": "public",
                "name": "accounts",
                "type": "TABLE",
                "columns": [
                    {"name": "account_id", "typeName": "int8", "nullable": False},
                    {"name": "customer_id", "typeName": "int4", "nullable": False},
                ],
                "primaryKey": {"columnNames": ["account_id"]},
                "importedKeys": [
                    {
                        "constraintName": "accounts_customer_id_fkey",
                        "sourceSchema": "public",
                        "sourceTable": "accounts",
                        "sourceColumns": ["customer_id"],
                        "targetSchema": "public",
                        "targetTable": "customers",
                        "targetColumns": ["customer_id"],
                    }
                ],
            },
        ],
    }

    catalog = CatalogMapper.from_database_metadata(
        raw_metadata,
        connection_id="conn-bankcorp",
        metadata_version="snap-2",
    )

    assert catalog.dialect == Dialect.POSTGRESQL
    assert catalog.database_name == "bankcorp"
    assert [t.table_name for t in catalog.tables] == ["customers", "accounts"]
    assert len(catalog.foreign_keys) == 1
    assert catalog.foreign_keys[0].from_table == "accounts"
    assert catalog.foreign_keys[0].to_table == "customers"
    income_col = next(c for c in catalog.tables[0].columns if c.name == "annual_income")
    assert income_col.data_type == "numeric(14,2)"
    cust_fk_col = next(c for c in catalog.tables[1].columns if c.name == "customer_id")
    assert cust_fk_col.is_foreign_key is True


def test_map_semantic_search_and_graph_join_paths() -> None:
    sem_payload = {
        "candidates": [
            {
                "entityType": "METRIC",
                "schemaName": "public",
                "tableName": "accounts",
                "columnName": "balance",
                "title": "Total Account Balance",
                "description": "Sum of active account balances",
                "calculationFormula": "SUM(accounts.balance)",
                "synonyms": ["total balance", "account balances"],
                "rrfScore": 0.032,
                "vectorSimilarity": 0.89,
            },
            {
                "entityType": "TERM",
                "schemaName": "public",
                "tableName": "customers",
                "columnName": None,
                "title": "Active Customer",
                "description": "Customer with at least one active account",
                "rrfScore": 0.025,
                "vectorSimilarity": 0.81,
            },
        ]
    }
    candidates, kg = CatalogMapper.map_semantic_search_response("total balance", sem_payload)
    assert len(candidates) == 2
    assert len(kg.metrics) == 1
    assert kg.metrics[0].name == "Total Account Balance"
    assert kg.metrics[0].expression_hint == "SUM(accounts.balance)"
    assert kg.metrics[0].synonyms == ["total balance", "account balances"]
    assert "Active Customer" in kg.glossary_terms

    raw_paths = [
        {
            "hopCount": 1,
            "tableIds": [1, 2],
            "tableNames": ["accounts", "customers"],
            "edges": [
                {
                    "relationshipType": "REFERENCES",
                    "sourceTableName": "accounts",
                    "targetTableName": "customers",
                    "sourceColumnNames": ["customer_id"],
                    "targetColumnNames": ["customer_id"],
                }
            ],
        }
    ]
    join_paths = CatalogMapper.map_graph_join_paths(raw_paths)
    assert len(join_paths) == 1
    assert join_paths[0].from_table == "public.accounts"
    assert join_paths[0].to_table == "public.customers"
    assert join_paths[0].join_conditions == ["public.accounts.customer_id = public.customers.customer_id"]


def test_metadata_service_client_uses_mock_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Internal-Service-Token") == "secret-tok"
        if request.url.path == "/api/metadata/latest":
            return httpx.Response(
                200,
                json={
                    "databaseType": "postgresql",
                    "catalog": "bankcorp",
                    "extractedAt": "2026-12-18T12:00:00Z",
                    "tables": [],
                },
            )
        if request.url.path == "/api/semantic/search":
            body = json.loads(request.content.decode("utf-8"))
            assert body["query"] == "balance"
            return httpx.Response(200, json={"candidates": []})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = MetadataServiceClient("http://metadata.local:8080", internal_token="secret-tok", client=http_client)
    catalog = client.fetch_metadata_catalog(connection_id="conn-bankcorp")
    assert catalog.connection_id == "conn-bankcorp"
    assert client.semantic_search("balance") == {"candidates": []}


def test_catalog_mapper_rejects_unsupported_or_missing_database_type() -> None:
    import pytest

    with pytest.raises(ValueError, match="Unsupported database dialect"):
        CatalogMapper.from_database_metadata(
            {"databaseType": "mysql", "catalog": "shop", "tables": []},
            connection_id="conn-mysql",
            metadata_version="v1",
        )

    with pytest.raises(ValueError, match="missing 'databaseType'"):
        CatalogMapper.from_database_metadata(
            {"catalog": "shop", "tables": []},
            connection_id="conn-unknown",
            metadata_version="v1",
        )
