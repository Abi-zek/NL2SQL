"""Upstream contracts provided by Person 1 (Metadata, NLU, Knowledge Graph, Schema Linking)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field


class Dialect(str, Enum):
    """Supported enterprise SQL dialects (context.md Section 3)."""

    POSTGRESQL = "postgresql"
    REDSHIFT = "redshift"
    TSQL = "tsql"
    DATABRICKS = "databricks"


class ColumnMetadata(BaseModel):
    """Verified column metadata extracted from the target database."""

    name: str
    data_type: str
    nullable: bool = True
    is_primary_key: bool = False
    is_foreign_key: bool = False
    description: str = ""
    sample_values: list[Any] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)


class ForeignKeyRelation(BaseModel):
    """Verified foreign key relationship between two database tables."""

    from_schema: str = "public"
    from_table: str
    from_column: str
    to_schema: str = "public"
    to_table: str
    to_column: str
    constraint_name: str = ""


class TableMetadata(BaseModel):
    """Verified table or view metadata."""

    schema_name: str = "public"
    table_name: str
    table_type: Literal["table", "view"] = "table"
    description: str = ""
    columns: list[ColumnMetadata] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)

    @property
    def qualified_name(self) -> str:
        """Return schema-qualified lowercase name."""
        return f"{self.schema_name}.{self.table_name}"


class MetadataCatalog(BaseModel):
    """Versioned database metadata snapshot supplied by Person 1's Metadata Service."""

    connection_id: str
    database_name: str
    dialect: Dialect = Dialect.POSTGRESQL
    engine_version: str = ""
    metadata_version: str
    tables: list[TableMetadata] = Field(default_factory=list)
    foreign_keys: list[ForeignKeyRelation] = Field(default_factory=list)

    def table_lookup(self) -> dict[str, TableMetadata]:
        """Map both qualified (`schema.table`) and bare (`table`) lowercase names to TableMetadata."""
        lookup: dict[str, TableMetadata] = {}
        bare_counts: dict[str, int] = {}
        for tbl in self.tables:
            bare = tbl.table_name.lower()
            bare_counts[bare] = bare_counts.get(bare, 0) + 1
            lookup[tbl.qualified_name.lower()] = tbl
        for tbl in self.tables:
            bare = tbl.table_name.lower()
            if bare_counts[bare] == 1:
                lookup[bare] = tbl
        return lookup

    def column_names_by_table(self) -> dict[str, set[str]]:
        """Map lowercase qualified and unique bare table names to lowercase column sets."""
        result: dict[str, set[str]] = {}
        for key, tbl in self.table_lookup().items():
            result[key] = {col.name.lower() for col in tbl.columns}
        return result


class IntentType(str, Enum):
    """Structured query intents identified by the NLU layer."""

    RETRIEVAL = "retrieval"
    AGGREGATION = "aggregation"
    FILTERING = "filtering"
    GROUPING = "grouping"
    RANKING = "ranking"
    COMPARISON = "comparison"
    TREND = "trend"
    UNKNOWN = "unknown"


class ExtractedEntity(BaseModel):
    """Entity or constraint extracted from the user's natural language query."""

    text: str
    entity_type: Literal[
        "metric",
        "dimension",
        "table",
        "column",
        "time_range",
        "filter_value",
        "sort",
        "limit",
    ]
    normalized_value: str | None = None


class LinkedCandidate(BaseModel):
    """Candidate database object linked to a natural-language term."""

    entity_text: str
    object_type: Literal["table", "column", "metric"]
    schema_name: str = "public"
    table_name: str
    column_name: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    source: Literal["metadata", "knowledge_graph", "glossary"] = "metadata"


class BusinessMetricDefinition(BaseModel):
    """Verified business metric definition from the Knowledge Graph / Glossary."""

    name: str
    description: str
    expression_hint: str = ""
    related_tables: list[str] = Field(default_factory=list)
    related_columns: list[str] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)


class JoinPath(BaseModel):
    """Verified join path connecting two tables."""

    from_table: str
    to_table: str
    join_conditions: list[str]
    verified_by_metadata: bool = True
    origin: str = "PHYSICAL_FK"
    join_type: str = "INNER"
    join_name: str = ""
    approval_status: str = ""


class KnowledgeGraphContext(BaseModel):
    """Relevant semantic context retrieved from Person 1's Knowledge Graph."""

    metrics: list[BusinessMetricDefinition] = Field(default_factory=list)
    glossary_terms: dict[str, str] = Field(default_factory=dict)
    verified_join_paths: list[JoinPath] = Field(default_factory=list)


class SchemaLinkingResult(BaseModel):
    """Structured output handed off from Person 1's NLU + Schema Linking layer."""

    intent: IntentType = IntentType.UNKNOWN
    entities: list[ExtractedEntity] = Field(default_factory=list)
    linked_candidates: list[LinkedCandidate] = Field(default_factory=list)
    unresolved_terms: list[str] = Field(default_factory=list)
    kg_context: KnowledgeGraphContext = Field(default_factory=KnowledgeGraphContext)
    overall_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
