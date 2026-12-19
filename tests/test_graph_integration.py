"""Tests for Neo4j graph client integration, 2-/3-table join-path mapping, and FK BFS fallback."""

from __future__ import annotations

import json
import httpx

from nl2sql.clients import CatalogMapper, MetadataServiceClient
from nl2sql.linking import HybridSchemaLinker
from tests.fixtures.banking_context import make_banking_catalog


def test_graph_client_sync_status_and_three_table_join_path_mapping() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/graph/sync":
            return httpx.Response(200, json={"status": "SUCCESS", "nodesSynced": {"Table": 10}})
        if request.url.path == "/api/graph/status":
            return httpx.Response(200, json={"status": "CONNECTED", "nodeCounts": {"Table": 10}})
        if request.url.path == "/api/semantic/search":
            return httpx.Response(200, json={"candidates": []})
        if request.url.path == "/api/graph/join-path":
            body = json.loads(request.content.decode("utf-8"))
            assert len(body["tableIds"]) >= 2
            return httpx.Response(
                200,
                json=[
                    {
                        "hopCount": 1,
                        "tableIds": [1, 2],
                        "tableNames": ["customers", "accounts"],
                        "edges": [
                            {
                                "relationshipType": "APPROVED_JOIN",
                                "sourceTableName": "accounts",
                                "targetTableName": "customers",
                                "sourceColumnNames": ["customer_id"],
                                "targetColumnNames": ["customer_id"],
                            }
                        ],
                    },
                    {
                        "hopCount": 1,
                        "tableIds": [2, 3],
                        "tableNames": ["accounts", "transactions"],
                        "edges": [
                            {
                                "relationshipType": "REFERENCES",
                                "sourceTableName": "transactions",
                                "targetTableName": "accounts",
                                "sourceColumnNames": ["account_id"],
                                "targetColumnNames": ["account_id"],
                            }
                        ],
                    },
                ],
            )
        return httpx.Response(404)

    client = MetadataServiceClient("http://metadata.local:8080", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.sync_graph()["status"] == "SUCCESS"
    assert client.get_graph_status()["status"] == "CONNECTED"

    id_map = CatalogMapper.build_table_id_map(
        [
            {"id": 1, "schemaName": "public", "tableName": "customers"},
            {"id": 2, "schemaName": "public", "tableName": "accounts"},
            {"id": 3, "schemaName": "public", "tableName": "transactions"},
        ]
    )
    linker = HybridSchemaLinker(metadata_client=client, table_name_to_id=id_map)
    catalog = make_banking_catalog()
    res = linker.link("Show customers account balance and transactions amount", catalog)

    joins = res.kg_context.verified_join_paths
    assert any("public.accounts.customer_id = public.customers.customer_id" in jp.join_conditions for jp in joins)
    assert any("public.transactions.account_id = public.accounts.account_id" in jp.join_conditions for jp in joins)


def test_map_graph_join_paths_deduplicates_approved_join_and_physical_fk() -> None:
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
                    "constraintOrJoinName": "accounts_customer_id_fkey",
                    "joinType": "INNER",
                    "origin": "PHYSICAL_FK",
                    "approvalStatus": "SYSTEM",
                    "sourceColumnNames": ["customer_id"],
                    "targetColumnNames": ["customer_id"],
                }
            ],
        },
        {
            "hopCount": 1,
            "tableIds": [2, 1],
            "tableNames": ["customers", "accounts"],
            "edges": [
                {
                    "relationshipType": "APPROVED_JOIN",
                    "sourceTableName": "accounts",
                    "targetTableName": "customers",
                    "constraintOrJoinName": "accounts_to_customers",
                    "joinType": "INNER",
                    "origin": "APPROVED_JOIN",
                    "approvalStatus": "APPROVED",
                    "sourceColumnNames": ["customer_id"],
                    "targetColumnNames": ["customer_id"],
                }
            ],
        },
        {
            "hopCount": 1,
            "tableIds": [3, 2],
            "tableNames": ["loans", "customers"],
            "edges": [
                {
                    "relationshipType": "REFERENCES",
                    "sourceTableName": "loans",
                    "targetTableName": "customers",
                    "constraintOrJoinName": "loans_customer_id_fkey",
                    "joinType": "INNER",
                    "origin": "PHYSICAL_FK",
                    "approvalStatus": "SYSTEM",
                    "sourceColumnNames": ["customer_id"],
                    "targetColumnNames": ["customer_id"],
                }
            ],
        },
    ]

    deduped = CatalogMapper.map_graph_join_paths(raw_paths)
    assert len(deduped) == 2
    assert deduped[0].origin == "APPROVED_JOIN"
    assert deduped[0].join_name == "accounts_to_customers"
    assert deduped[0].approval_status == "APPROVED"
    assert deduped[1].origin == "PHYSICAL_FK"
    assert deduped[1].join_conditions == ["public.loans.customer_id = public.customers.customer_id"]

    id_map = CatalogMapper.build_table_id_map(
        [
            {"id": 9, "schemaName": "public", "tableName": "metadata_snapshots"},
            {"id": 1, "schemaName": "public", "tableName": "accounts"},
        ]
    )
    assert "metadata_snapshots" not in id_map
    assert id_map["accounts"] == 1
