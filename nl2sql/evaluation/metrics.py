"""Evaluation metrics for syntax, schema grounding, AST equivalence, clarification, and latency."""

from __future__ import annotations

import math
import time
from pydantic import BaseModel, Field
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from nl2sql.contracts.pipeline import ChunkType, NL2SQLRequest, NL2SQLResponse, PipelineStatus
from nl2sql.contracts.upstream import Dialect, MetadataCatalog, SchemaLinkingResult
from nl2sql.retrieval.retriever import SemanticContextRetriever

_SQLGLOT_DIALECT: dict[Dialect, str] = {
    Dialect.POSTGRESQL: "postgres",
    Dialect.REDSHIFT: "redshift",
    Dialect.TSQL: "tsql",
    Dialect.DATABRICKS: "databricks",
}


class BenchmarkCase(BaseModel):
    """Single NL2SQL evaluation item."""

    case_id: str
    request: NL2SQLRequest
    expected_status: PipelineStatus = PipelineStatus.SQL_READY
    expected_sql: str | None = None
    expected_tables: list[str] = Field(default_factory=list)
    notes: str = ""


class CaseResult(BaseModel):
    """Evaluation outcome for one BenchmarkCase."""

    case_id: str
    expected_status: PipelineStatus
    actual_status: PipelineStatus
    status_match: bool
    syntax_valid: bool
    schema_grounded: bool
    ast_exact_match: bool
    table_recall: float
    parameterized_cleanly: bool = True
    explanation_consistent: bool = True
    generated_sql: str | None = None
    correction_attempts: int = 0
    latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error_message: str | None = None


class EvaluationSummary(BaseModel):
    """Aggregated evaluation report for a candidate model/pipeline configuration."""

    model_profile: str
    model_id: str
    total_cases: int
    status_accuracy: float
    syntax_validity_rate: float
    schema_grounding_rate: float
    ast_match_rate: float
    avg_table_recall: float
    clarification_accuracy: float
    parameterization_rate: float = 1.0
    explanation_consistency_rate: float = 1.0
    total_corrections: int = 0
    avg_latency_ms: float
    p95_latency_ms: float
    total_tokens: int
    results: list[CaseResult] = Field(default_factory=list)


class RetrievalCase(BaseModel):
    """Single retrieval benchmark item expecting specific table chunk IDs."""

    case_id: str
    question: str
    catalog: MetadataCatalog
    linking_result: SchemaLinkingResult
    expected_table_ids: list[str]


class RetrievalSummary(BaseModel):
    """Aggregated vector retrieval metrics (Precision@K, Recall@K, MRR, latency)."""

    k: int
    total_cases: int
    precision_at_k: float
    recall_at_k: float
    mrr: float
    avg_latency_ms: float


def normalize_sql(sql: str, dialect: Dialect = Dialect.POSTGRESQL) -> str:
    """Canonicalize SQL via SQLGlot for structural comparison."""
    d_name = _SQLGLOT_DIALECT.get(dialect, "postgres")
    try:
        transpiled = sqlglot.transpile(sql, read=d_name, write=d_name, normalize=True)
        return transpiled[0].strip().lower() if transpiled else sql.strip().lower()
    except ParseError:
        return " ".join(sql.strip().lower().split())


def evaluate_case(case: BenchmarkCase, response: NL2SQLResponse) -> CaseResult:
    """Score a single pipeline response against a BenchmarkCase."""
    status_match = response.status == case.expected_status
    trace = response.trace

    if response.generated_sql is not None:
        syntax_valid = True
        schema_grounded = len(response.validation_issues) == 0
        actual_tables = {t.lower() for t in response.generated_sql.referenced_tables}
        expected_tables = {t.lower() for t in case.expected_tables}
        if expected_tables:
            matched_tables = sum(
                1
                for exp_t in expected_tables
                if exp_t in actual_tables or any(a.endswith(f".{exp_t}") for a in actual_tables)
            )
            table_recall = matched_tables / len(expected_tables)
        else:
            table_recall = 1.0

        if case.expected_sql:
            ast_exact_match = normalize_sql(
                response.generated_sql.sql, response.dialect
            ) == normalize_sql(case.expected_sql, response.dialect)
        else:
            ast_exact_match = status_match

        parameterized_cleanly = not any(
            i.code in {"MISSING_PARAMETER_BINDING", "UNUSED_PARAMETER_BINDING", "UNPARAMETERIZED_LITERAL", "DUPLICATE_PARAMETER_NAME"}
            for i in response.validation_issues
        )
        ref_tables_lower = {t.lower() for t in response.generated_sql.referenced_tables}
        exp_tables_lower = {t.lower() for t in response.generated_sql.explanation.tables_used}
        explanation_consistent = bool(response.generated_sql.explanation.summary.strip()) and (
            not ref_tables_lower or ref_tables_lower == exp_tables_lower
        )
    else:
        syntax_valid = case.expected_status == PipelineStatus.NEEDS_CLARIFICATION and status_match
        schema_grounded = syntax_valid
        table_recall = 1.0 if status_match else 0.0
        ast_exact_match = status_match
        parameterized_cleanly = syntax_valid
        explanation_consistent = syntax_valid

    return CaseResult(
        case_id=case.case_id,
        expected_status=case.expected_status,
        actual_status=response.status,
        status_match=status_match,
        syntax_valid=syntax_valid,
        schema_grounded=schema_grounded,
        ast_exact_match=ast_exact_match,
        table_recall=round(table_recall, 4),
        parameterized_cleanly=parameterized_cleanly,
        explanation_consistent=explanation_consistent,
        generated_sql=response.generated_sql.sql if response.generated_sql else None,
        correction_attempts=trace.correction_attempts if trace else 0,
        latency_ms=trace.latency_ms if trace else 0.0,
        prompt_tokens=trace.prompt_tokens if trace else 0,
        completion_tokens=trace.completion_tokens if trace else 0,
        error_message=response.error_message,
    )


def summarize_results(
    model_profile: str,
    model_id: str,
    results: list[CaseResult],
) -> EvaluationSummary:
    """Aggregate CaseResults into an EvaluationSummary."""
    total = len(results)
    if total == 0:
        return EvaluationSummary(
            model_profile=model_profile,
            model_id=model_id,
            total_cases=0,
            status_accuracy=0.0,
            syntax_validity_rate=0.0,
            schema_grounding_rate=0.0,
            ast_match_rate=0.0,
            avg_table_recall=0.0,
            clarification_accuracy=0.0,
            avg_latency_ms=0.0,
            p95_latency_ms=0.0,
            total_tokens=0,
            results=[],
        )

    sql_cases = [r for r in results if r.expected_status == PipelineStatus.SQL_READY]
    clar_cases = [r for r in results if r.expected_status == PipelineStatus.NEEDS_CLARIFICATION]

    latencies = sorted(r.latency_ms for r in results)
    p95_idx = min(len(latencies) - 1, max(0, math.ceil(0.95 * len(latencies)) - 1))

    return EvaluationSummary(
        model_profile=model_profile,
        model_id=model_id,
        total_cases=total,
        status_accuracy=round(sum(r.status_match for r in results) / total, 4),
        syntax_validity_rate=round(
            (sum(r.syntax_valid for r in sql_cases) / len(sql_cases)) if sql_cases else 1.0,
            4,
        ),
        schema_grounding_rate=round(
            (sum(r.schema_grounded for r in sql_cases) / len(sql_cases)) if sql_cases else 1.0,
            4,
        ),
        ast_match_rate=round(
            (sum(r.ast_exact_match for r in sql_cases) / len(sql_cases)) if sql_cases else 1.0,
            4,
        ),
        avg_table_recall=round(sum(r.table_recall for r in results) / total, 4),
        clarification_accuracy=round(
            (sum(r.status_match for r in clar_cases) / len(clar_cases)) if clar_cases else 1.0,
            4,
        ),
        parameterization_rate=round(
            (sum(r.parameterized_cleanly for r in sql_cases) / len(sql_cases)) if sql_cases else 1.0,
            4,
        ),
        explanation_consistency_rate=round(
            (sum(r.explanation_consistent for r in sql_cases) / len(sql_cases)) if sql_cases else 1.0,
            4,
        ),
        total_corrections=sum(r.correction_attempts for r in results),
        avg_latency_ms=round(sum(latencies) / total, 2),
        p95_latency_ms=round(latencies[p95_idx], 2),
        total_tokens=sum(r.prompt_tokens + r.completion_tokens for r in results),
        results=results,
    )


def evaluate_retrieval(
    retriever: SemanticContextRetriever,
    cases: list[RetrievalCase],
    *,
    top_k: int = 4,
) -> RetrievalSummary:
    """Measure Precision@K, Recall@K, MRR, and latency for TABLE_SCHEMA vector retrieval."""
    if not cases:
        return RetrievalSummary(
            k=top_k, total_cases=0, precision_at_k=0.0, recall_at_k=0.0, mrr=0.0, avg_latency_ms=0.0
        )

    precisions: list[float] = []
    recalls: list[float] = []
    rrs: list[float] = []
    latencies: list[float] = []

    for case in cases:
        retriever.index_context(case.catalog, case.linking_result)
        query_vec = retriever._embedder.embed_query(case.question)
        t0 = time.perf_counter()
        hits = retriever._store.search(
            query_vec,
            connection_id=case.catalog.connection_id,
            metadata_version=case.catalog.metadata_version,
            top_k=top_k,
            chunk_types={ChunkType.TABLE_SCHEMA},
        )
        latencies.append((time.perf_counter() - t0) * 1000.0)

        expected = {t.lower() for t in case.expected_table_ids}
        retrieved_tables = [
            f"{h.chunk.payload.get('schema_name', 'public').lower()}.{h.chunk.payload.get('table_name', '').lower()}"
            for h in hits
        ]
        matched = sum(1 for t in retrieved_tables if t in expected)
        precisions.append(matched / top_k if top_k > 0 else 0.0)
        recalls.append((matched / len(expected)) if expected else 1.0)

        rr = 0.0
        for rank, tbl in enumerate(retrieved_tables, start=1):
            if tbl in expected:
                rr = 1.0 / rank
                break
        rrs.append(rr)

    n = len(cases)
    return RetrievalSummary(
        k=top_k,
        total_cases=n,
        precision_at_k=round(sum(precisions) / n, 4),
        recall_at_k=round(sum(recalls) / n, 4),
        mrr=round(sum(rrs) / n, 4),
        avg_latency_ms=round(sum(latencies) / n, 2),
    )
