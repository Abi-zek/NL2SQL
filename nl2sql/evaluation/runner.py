"""Benchmark runner to compare candidate SLMs/LLMs on identical NL2SQL suites."""

from __future__ import annotations

from nl2sql.evaluation.metrics import (
    BenchmarkCase,
    CaseResult,
    EvaluationSummary,
    evaluate_case,
    summarize_results,
)
from nl2sql.pipeline.generator import NL2SQLPipeline


class BenchmarkRunner:
    """Runs benchmark suites across one or more configured NL2SQLPipeline instances."""

    def evaluate_pipeline(
        self,
        pipeline: NL2SQLPipeline,
        cases: list[BenchmarkCase],
        *,
        model_profile: str,
        model_id: str,
        use_llm_ambiguity_check: bool = False,
    ) -> EvaluationSummary:
        """Execute all cases on a single pipeline and return aggregated metrics."""
        results: list[CaseResult] = []
        for case in cases:
            response = pipeline.run(
                case.request,
                use_llm_ambiguity_check=use_llm_ambiguity_check,
            )
            results.append(evaluate_case(case, response))
        return summarize_results(model_profile, model_id, results)

    def compare_models(
        self,
        pipelines: dict[str, tuple[str, NL2SQLPipeline]],
        cases: list[BenchmarkCase],
        *,
        use_llm_ambiguity_check: bool = False,
    ) -> list[EvaluationSummary]:
        """Run the same cases across multiple candidate models (e.g. Phi-4-mini vs Llama 3.2)."""
        summaries: list[EvaluationSummary] = []
        for profile_name, (model_id, pipeline) in pipelines.items():
            summaries.append(
                self.evaluate_pipeline(
                    pipeline,
                    cases,
                    model_profile=profile_name,
                    model_id=model_id,
                    use_llm_ambiguity_check=use_llm_ambiguity_check,
                )
            )
        return summaries

    @staticmethod
    def format_markdown_report(summaries: list[EvaluationSummary]) -> str:
        """Format model comparison metrics as a Markdown summary table."""
        lines = [
            "| Profile | Model ID | Cases | Status Acc | Syntax Valid | Schema Grounded | Param Clean | Explain Match | Table Recall | Clarification Acc | Corrections | Avg Latency (ms) | P95 Latency (ms) | Total Tokens |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for s in summaries:
            lines.append(
                f"| {s.model_profile} | `{s.model_id}` | {s.total_cases} | "
                f"{s.status_accuracy:.0%} | {s.syntax_validity_rate:.0%} | "
                f"{s.schema_grounding_rate:.0%} | {s.parameterization_rate:.0%} | "
                f"{s.explanation_consistency_rate:.0%} | {s.avg_table_recall:.0%} | "
                f"{s.clarification_accuracy:.0%} | {s.total_corrections} | "
                f"{s.avg_latency_ms:.1f} | {s.p95_latency_ms:.1f} | {s.total_tokens} |"
            )
        return "\n".join(lines)
