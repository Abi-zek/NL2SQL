"""Contracts owned by Person 2's AI/NL2SQL pipeline."""

from __future__ import annotations

from enum import Enum
from typing import Any
from pydantic import BaseModel, Field, field_validator

from nl2sql.contracts.upstream import (
    Dialect,
    MetadataCatalog,
    SchemaLinkingResult,
)


class ChunkType(str, Enum):
    """Types of semantic documents indexed for vector retrieval."""

    TABLE_SCHEMA = "table_schema"
    BUSINESS_METRIC = "business_metric"
    GLOSSARY = "glossary"
    JOIN_PATH = "join_path"
    FEW_SHOT_EXAMPLE = "few_shot_example"


class FewShotExample(BaseModel):
    """Verified NL-to-SQL example used for semantic retrieval and prompting."""

    example_id: str
    question: str
    sql: str
    dialect: Dialect = Dialect.POSTGRESQL
    tables_used: list[str] = Field(default_factory=list)
    notes: str = ""


class SemanticChunk(BaseModel):
    """Versioned semantic document stored in the vector index."""

    chunk_id: str
    chunk_type: ChunkType
    connection_id: str
    metadata_version: str
    text: str
    payload: dict[str, Any] = Field(default_factory=dict)


class RetrievedChunk(BaseModel):
    """A semantic chunk paired with its similarity score."""

    chunk: SemanticChunk
    score: float


class RetrievedContext(BaseModel):
    """Semantic context assembled by the retriever for prompt construction."""

    connection_id: str
    metadata_version: str
    chunks: list[RetrievedChunk] = Field(default_factory=list)
    total_candidates_scanned: int = 0


class AmbiguityType(str, Enum):
    """Categories of query or schema-linking ambiguity."""

    UNRESOLVED_ENTITY = "unresolved_entity"
    MULTIPLE_TABLE_CANDIDATES = "multiple_table_candidates"
    MULTIPLE_COLUMN_CANDIDATES = "multiple_column_candidates"
    AMBIGUOUS_METRIC = "ambiguous_metric"
    MISSING_TIMEFRAME = "missing_timeframe"
    UNDERSPECIFIED_AGGREGATION = "underspecified_aggregation"
    LOW_LINKING_CONFIDENCE = "low_linking_confidence"


class AmbiguityIssue(BaseModel):
    """Detected ambiguity preventing safe SQL generation."""

    issue_id: str
    ambiguity_type: AmbiguityType
    term: str
    message: str
    candidate_options: list[str] = Field(default_factory=list)


class ClarificationQuestion(BaseModel):
    """Structured clarification question presented to the user."""

    question_id: str
    issue_id: str
    prompt: str
    term: str = ""
    ambiguity_type: AmbiguityType | None = None
    candidate_options: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)
    allow_free_text: bool = True
    metadata_version: str = ""


class ClarificationAnswer(BaseModel):
    """User response to a clarification question."""

    question_id: str
    selected_option: str | None = None
    free_text: str | None = None

    def resolved_text(self) -> str:
        """Return normalized answer text."""
        parts = [p.strip() for p in (self.selected_option, self.free_text) if p and p.strip()]
        return " - ".join(parts)


class ResolvedClarification(BaseModel):
    """Structured result of applying a user clarification answer to schema linking."""

    question_id: str
    issue_id: str = ""
    term: str = ""
    ambiguity_type: AmbiguityType | None = None
    question_prompt: str = ""
    answer_text: str
    resolved_tables: list[str] = Field(default_factory=list)
    resolved_columns: list[str] = Field(default_factory=list)
    applied_constraint: str = ""
    is_resolved: bool = False
    resolution_note: str = ""


class SQLParameter(BaseModel):
    """Typed parameter extracted for parameterized SQL execution."""

    name: str
    value: Any
    data_type: str = "text"


class ValidationSeverity(str, Enum):
    """Severity of a SQLGlot generation-time check."""

    ERROR = "error"
    WARNING = "warning"


class ValidationIssue(BaseModel):
    """Deterministic issue reported by SQLGlotVerifier."""

    code: str
    severity: ValidationSeverity = ValidationSeverity.ERROR
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class SQLExplanation(BaseModel):
    """Human-readable explanation accompanying generated SQL."""

    summary: str
    tables_used: list[str] = Field(default_factory=list)
    join_logic: list[str] = Field(default_factory=list)
    filters_applied: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)

    @field_validator("tables_used", "join_logic", "filters_applied", "assumptions", mode="before")
    @classmethod
    def _coerce_str_to_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            return [stripped] if stripped else []
        return value


class GeneratedSQL(BaseModel):
    """Structured SQL generation output."""

    sql: str
    dialect: Dialect
    parameters: list[SQLParameter] = Field(default_factory=list)
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: list[str] = Field(default_factory=list)
    explanation: SQLExplanation
    is_verified_read_only: bool = False
    correction_attempts: int = 0


class PipelineStatus(str, Enum):
    """Outcome state of an NL2SQL pipeline run."""

    NEEDS_CLARIFICATION = "needs_clarification"
    SQL_READY = "sql_ready"
    FAILED = "failed"


class GenerationTrace(BaseModel):
    """Telemetry for model benchmarking and observability."""

    model_profile: str
    model_id: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    retrieval_ms: float = 0.0
    correction_attempts: int = 0


class NL2SQLRequest(BaseModel):
    """Input to Person 2's NL2SQL pipeline."""

    question: str = Field(min_length=1)
    catalog: MetadataCatalog
    linking_result: SchemaLinkingResult
    clarifications: list[ClarificationAnswer] = Field(default_factory=list)
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    resolved_clarifications: list[ResolvedClarification] = Field(default_factory=list)
    few_shot_examples: list[FewShotExample] = Field(default_factory=list)
    skip_ambiguity_check: bool = False


class NL2SQLResponse(BaseModel):
    """Output returned by Person 2's NL2SQL pipeline."""

    status: PipelineStatus
    dialect: Dialect
    generated_sql: GeneratedSQL | None = None
    clarification_questions: list[ClarificationQuestion] = Field(default_factory=list)
    ambiguities: list[AmbiguityIssue] = Field(default_factory=list)
    resolved_clarifications: list[ResolvedClarification] = Field(default_factory=list)
    validation_issues: list[ValidationIssue] = Field(default_factory=list)
    retrieved_context: RetrievedContext | None = None
    trace: GenerationTrace | None = None
    error_message: str | None = None
