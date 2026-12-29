"""End-to-end AI/NL2SQL pipeline orchestrator (Person 2)."""

from __future__ import annotations

import json
import time
from pydantic import BaseModel, Field, ValidationError

from nl2sql.config import NL2SQLSettings
from nl2sql.contracts.pipeline import (
    GeneratedSQL,
    GenerationTrace,
    NL2SQLRequest,
    NL2SQLResponse,
    PipelineStatus,
    SQLExplanation,
    SQLParameter,
    ValidationIssue,
)
from nl2sql.pipeline.ambiguity import AmbiguityDetector
from nl2sql.pipeline.sql_verifier import SQLGlotVerifier
from nl2sql.prompts.builder import PromptBuilder
from nl2sql.providers.base import ChatMessage, LLMProvider, LLMResponse
from nl2sql.retrieval.retriever import SemanticContextRetriever


class _LLMGeneratedPayload(BaseModel):
    """Structured JSON shape requested from the LLM."""

    sql: str
    parameters: list[SQLParameter] = Field(default_factory=list)
    referenced_tables: list[str] = Field(default_factory=list)
    referenced_columns: list[str] = Field(default_factory=list)
    explanation: SQLExplanation


class NL2SQLPipeline:
    """Orchestrates semantic retrieval, ambiguity detection, generation, and SQLGlot correction."""

    def __init__(
        self,
        *,
        llm_provider: LLMProvider,
        retriever: SemanticContextRetriever,
        settings: NL2SQLSettings | None = None,
        ambiguity_detector: AmbiguityDetector | None = None,
        sql_verifier: SQLGlotVerifier | None = None,
        prompt_builder: PromptBuilder | None = None,
    ) -> None:
        self._llm = llm_provider
        self._retriever = retriever
        self._settings = settings or NL2SQLSettings()
        self._prompt_builder = prompt_builder or PromptBuilder()
        self._ambiguity = ambiguity_detector or AmbiguityDetector(
            confidence_threshold=self._settings.ambiguity_confidence_threshold,
            llm_provider=llm_provider,
            prompt_builder=self._prompt_builder,
        )
        self._verifier = sql_verifier or SQLGlotVerifier()

    def run(
        self,
        request: NL2SQLRequest,
        *,
        use_llm_ambiguity_check: bool = False,
    ) -> NL2SQLResponse:
        """Run the NL2SQL pipeline for a single user request."""
        overall_start = time.perf_counter()

        # 1. Semantic context retrieval (version-scoped)
        ret_start = time.perf_counter()
        retrieved = self._retriever.retrieve(
            request.question,
            request.catalog,
            request.linking_result,
            few_shot_examples=request.few_shot_examples,
            top_k=self._settings.retrieval_top_k,
        )
        retrieval_ms = (time.perf_counter() - ret_start) * 1000.0

        # 2. Ambiguity detection & clarification before SQL generation
        if not request.skip_ambiguity_check:
            ambiguities, questions = self._ambiguity.detect(
                request.question,
                request.catalog,
                request.linking_result,
                retrieved,
                request.clarifications,
                use_llm=use_llm_ambiguity_check,
            )
            if questions:
                return NL2SQLResponse(
                    status=PipelineStatus.NEEDS_CLARIFICATION,
                    dialect=request.catalog.dialect,
                    clarification_questions=questions,
                    ambiguities=ambiguities,
                    retrieved_context=retrieved,
                    trace=GenerationTrace(
                        model_profile=self._llm.profile_name,
                        model_id=self._llm.model_id,
                        retrieval_ms=round(retrieval_ms, 2),
                        latency_ms=round((time.perf_counter() - overall_start) * 1000.0, 2),
                    ),
                )

        # 3. Initial SQL generation
        total_prompt_tokens = 0
        total_completion_tokens = 0
        profile = self._settings.active_profile()

        raw_msgs = self._prompt_builder.build_generation_messages(
            request.question,
            request.catalog,
            request.linking_result,
            retrieved,
            clarifications=request.clarifications,
            profile=profile,
        )
        messages = [ChatMessage(**m) for m in raw_msgs]

        try:
            payload, llm_resp = self._invoke_structured(messages)
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            return NL2SQLResponse(
                status=PipelineStatus.FAILED,
                dialect=request.catalog.dialect,
                retrieved_context=retrieved,
                error_message=f"Model returned invalid structured SQL payload: {exc}",
                trace=GenerationTrace(
                    model_profile=self._llm.profile_name,
                    model_id=self._llm.model_id,
                    retrieval_ms=round(retrieval_ms, 2),
                    latency_ms=round((time.perf_counter() - overall_start) * 1000.0, 2),
                ),
            )

        total_prompt_tokens += llm_resp.prompt_tokens
        total_completion_tokens += llm_resp.completion_tokens

        # 4. Deterministic SQLGlot verification + bounded self-correction loop
        verification = self._verifier.verify(payload.sql, request.catalog, payload.parameters)
        correction_attempts = 0
        max_retries = self._settings.max_correction_retries

        while not verification.is_valid and correction_attempts < max_retries:
            correction_attempts += 1
            corr_msgs_raw = self._prompt_builder.build_correction_messages(
                request.question,
                payload.sql,
                verification.issues,
                request.catalog,
                request.linking_result,
                retrieved,
            )
            corr_msgs = [ChatMessage(**m) for m in corr_msgs_raw]
            try:
                payload, corr_resp = self._invoke_structured(corr_msgs)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                verification.issues.append(
                    ValidationIssue(
                        code="INVALID_JSON_OUTPUT",
                        message=f"Previous correction response was not valid schema JSON: {exc}",
                    )
                )
                continue
            total_prompt_tokens += corr_resp.prompt_tokens
            total_completion_tokens += corr_resp.completion_tokens
            verification = self._verifier.verify(payload.sql, request.catalog, payload.parameters)

        trace = GenerationTrace(
            model_profile=self._llm.profile_name,
            model_id=self._llm.model_id,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=total_completion_tokens,
            latency_ms=round((time.perf_counter() - overall_start) * 1000.0, 2),
            retrieval_ms=round(retrieval_ms, 2),
            correction_attempts=correction_attempts,
        )

        if not verification.is_valid:
            return NL2SQLResponse(
                status=PipelineStatus.FAILED,
                dialect=request.catalog.dialect,
                validation_issues=verification.issues,
                retrieved_context=retrieved,
                trace=trace,
                error_message="Generated SQL failed verification after maximum correction attempts.",
            )

        normalized_params = [
            p.model_copy(update={"name": p.name.lstrip(":$@")})
            for p in payload.parameters
        ]
        verified_tables = verification.referenced_tables or payload.referenced_tables
        explanation = payload.explanation
        if verified_tables and {t.lower() for t in explanation.tables_used} != {
            t.lower() for t in verified_tables
        }:
            explanation = explanation.model_copy(update={"tables_used": verified_tables})

        generated = GeneratedSQL(
            sql=payload.sql.strip(),
            dialect=request.catalog.dialect,
            parameters=normalized_params,
            referenced_tables=verified_tables,
            referenced_columns=verification.referenced_columns or payload.referenced_columns,
            explanation=explanation,
            is_verified_read_only=verification.is_read_only,
            correction_attempts=correction_attempts,
        )

        return NL2SQLResponse(
            status=PipelineStatus.SQL_READY,
            dialect=request.catalog.dialect,
            generated_sql=generated,
            validation_issues=verification.issues,
            retrieved_context=retrieved,
            trace=trace,
        )

    def _invoke_structured(
        self, messages: list[ChatMessage]
    ) -> tuple[_LLMGeneratedPayload, LLMResponse]:
        return self._llm.generate_structured(messages, _LLMGeneratedPayload)
