"""Synthetic upstream fixtures simulating Person 1's Metadata, KG, and Schema Linking outputs."""

from __future__ import annotations

from nl2sql.contracts.pipeline import FewShotExample
from nl2sql.contracts.upstream import (
    BusinessMetricDefinition,
    ColumnMetadata,
    Dialect,
    ExtractedEntity,
    ForeignKeyRelation,
    IntentType,
    JoinPath,
    KnowledgeGraphContext,
    LinkedCandidate,
    MetadataCatalog,
    SchemaLinkingResult,
    TableMetadata,
)


def make_sample_catalog(metadata_version: str = "v1.0") -> MetadataCatalog:
    """Return a synthetic PostgreSQL MetadataCatalog for unit tests only."""
    return MetadataCatalog(
        connection_id="conn-pg-test",
        database_name="analytics_test",
        dialect=Dialect.POSTGRESQL,
        engine_version="16.2",
        metadata_version=metadata_version,
        tables=[
            TableMetadata(
                schema_name="public",
                table_name="fact_sales",
                description="Daily sales transactions.",
                synonyms=["orders", "sales"],
                columns=[
                    ColumnMetadata(name="sale_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_id", data_type="bigint", is_foreign_key=True, nullable=False),
                    ColumnMetadata(name="region_id", data_type="integer", is_foreign_key=True, nullable=False),
                    ColumnMetadata(
                        name="net_sales_amount",
                        data_type="numeric(12,2)",
                        description="Net revenue after discounts.",
                        synonyms=["revenue", "net sales"],
                    ),
                    ColumnMetadata(name="sale_date", data_type="date", description="Transaction date."),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="dim_geography",
                description="Geographic regions.",
                columns=[
                    ColumnMetadata(name="region_id", data_type="integer", is_primary_key=True, nullable=False),
                    ColumnMetadata(
                        name="region_name",
                        data_type="text",
                        sample_values=["EMEA", "APAC", "AMER"],
                    ),
                    ColumnMetadata(name="country_code", data_type="text"),
                ],
            ),
            TableMetadata(
                schema_name="public",
                table_name="dim_customer",
                description="Customer master dimension.",
                columns=[
                    ColumnMetadata(name="customer_id", data_type="bigint", is_primary_key=True, nullable=False),
                    ColumnMetadata(name="customer_segment", data_type="text", sample_values=["Enterprise", "SMB"]),
                ],
            ),
        ],
        foreign_keys=[
            ForeignKeyRelation(
                from_table="fact_sales",
                from_column="region_id",
                to_table="dim_geography",
                to_column="region_id",
                constraint_name="fk_sales_region",
            ),
            ForeignKeyRelation(
                from_table="fact_sales",
                from_column="customer_id",
                to_table="dim_customer",
                to_column="customer_id",
                constraint_name="fk_sales_customer",
            ),
        ],
    )


def make_sample_linking_result() -> SchemaLinkingResult:
    """Return a clean, high-confidence SchemaLinkingResult for revenue-by-region queries."""
    return SchemaLinkingResult(
        intent=IntentType.AGGREGATION,
        entities=[
            ExtractedEntity(text="revenue", entity_type="metric", normalized_value="net_sales_amount"),
            ExtractedEntity(text="region", entity_type="dimension", normalized_value="region_name"),
            ExtractedEntity(text="EMEA", entity_type="filter_value", normalized_value="EMEA"),
        ],
        linked_candidates=[
            LinkedCandidate(
                entity_text="revenue",
                object_type="column",
                schema_name="public",
                table_name="fact_sales",
                column_name="net_sales_amount",
                confidence=0.95,
                source="knowledge_graph",
            ),
            LinkedCandidate(
                entity_text="region",
                object_type="column",
                schema_name="public",
                table_name="dim_geography",
                column_name="region_name",
                confidence=0.93,
                source="metadata",
            ),
        ],
        unresolved_terms=[],
        kg_context=KnowledgeGraphContext(
            metrics=[
                BusinessMetricDefinition(
                    name="Revenue",
                    description="Sum of net_sales_amount from fact_sales.",
                    expression_hint="SUM(public.fact_sales.net_sales_amount)",
                    related_tables=["public.fact_sales"],
                    related_columns=["public.fact_sales.net_sales_amount"],
                    synonyms=["net sales", "turnover"],
                )
            ],
            glossary_terms={"EMEA": "Europe, Middle East, and Africa region_name value."},
            verified_join_paths=[
                JoinPath(
                    from_table="public.fact_sales",
                    to_table="public.dim_geography",
                    join_conditions=["public.fact_sales.region_id = public.dim_geography.region_id"],
                    verified_by_metadata=True,
                )
            ],
        ),
        overall_confidence=0.94,
    )


def make_sample_few_shots() -> list[FewShotExample]:
    """Return synthetic few-shot examples for retrieval tests."""
    return [
        FewShotExample(
            example_id="ex-1",
            question="Total revenue by region",
            sql=(
                "SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue "
                "FROM public.fact_sales s "
                "JOIN public.dim_geography g ON s.region_id = g.region_id "
                "GROUP BY g.region_name"
            ),
            dialect=Dialect.POSTGRESQL,
            tables_used=["public.fact_sales", "public.dim_geography"],
        )
    ]
