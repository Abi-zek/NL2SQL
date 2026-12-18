"""NL2SQL evaluation metrics and multi-model benchmarking harness."""

from nl2sql.evaluation.metrics import (
    BenchmarkCase,
    CaseResult,
    EvaluationSummary,
    RetrievalCase,
    RetrievalSummary,
    evaluate_case,
    evaluate_retrieval,
    normalize_sql,
    summarize_results,
)
from nl2sql.evaluation.runner import BenchmarkRunner

__all__ = [
    "BenchmarkCase",
    "BenchmarkRunner",
    "CaseResult",
    "EvaluationSummary",
    "RetrievalCase",
    "RetrievalSummary",
    "evaluate_case",
    "evaluate_retrieval",
    "normalize_sql",
    "summarize_results",
]
