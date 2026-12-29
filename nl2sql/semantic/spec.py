"""Declarative, standardized schema for manual or automated semantic layer definitions."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field

SemanticRole = Literal[
    "IDENTIFIER",
    "SURROGATE_KEY",
    "BUSINESS_KEY",
    "DIMENSION",
    "MEASURE",
    "DATE",
    "FLAG",
    "AUDIT",
]


class SemanticColumnSpec(BaseModel):
    """Business definition for a single physical column."""

    column_name: str
    business_name: str
    business_description: str
    semantic_role: SemanticRole = "DIMENSION"
    synonyms: list[str] = Field(default_factory=list)
    sample_values: list[str] = Field(default_factory=list)


class SemanticTableSpec(BaseModel):
    """Business definition for a physical table and its columns."""

    schema_name: str = "public"
    table_name: str
    business_name: str
    business_description: str
    domain: str = "general"
    synonyms: list[str] = Field(default_factory=list)
    columns: list[SemanticColumnSpec] = Field(default_factory=list)


class SemanticTermSpec(BaseModel):
    """Business glossary term mapped to a table/column or global rule."""

    term_name: str
    definition: str
    synonyms: list[str] = Field(default_factory=list)
    table_name: str | None = None
    schema_name: str | None = None
    column_name: str | None = None


class SemanticMetricSpec(BaseModel):
    """Approved business KPI / metric formula."""

    metric_name: str
    description: str
    calculation_formula: str
    unit: str = ""
    synonyms: list[str] = Field(default_factory=list)
    base_schema: str = "public"
    base_table: str


class SemanticJoinSpec(BaseModel):
    """Explicitly approved join relationship between two tables."""

    join_name: str
    source_schema: str = "public"
    source_table: str
    source_columns: list[str]
    target_schema: str = "public"
    target_table: str
    target_columns: list[str]
    join_type: str = "INNER"
    business_purpose: str = ""


class SemanticSpec(BaseModel):
    """Complete standardized semantic layer specification for a database connection."""

    version: str = "1.0"
    connection_id: str
    owner: str = "data-steward"
    approval_status: Literal["DRAFT", "APPROVED"] = "APPROVED"
    tables: list[SemanticTableSpec] = Field(default_factory=list)
    terms: list[SemanticTermSpec] = Field(default_factory=list)
    metrics: list[SemanticMetricSpec] = Field(default_factory=list)
    approved_joins: list[SemanticJoinSpec] = Field(default_factory=list)

    def save_json(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: str | Path) -> "SemanticSpec":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))
