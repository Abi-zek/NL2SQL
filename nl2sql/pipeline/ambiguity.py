"""Ambiguity detection and clarification question generation."""

from __future__ import annotations

from collections import defaultdict
from typing import Literal
from pydantic import BaseModel, Field

from nl2sql.contracts.pipeline import (
    AmbiguityIssue,
    AmbiguityType,
    ClarificationAnswer,
    ClarificationQuestion,
    RetrievedContext,
)
from nl2sql.contracts.upstream import MetadataCatalog, SchemaLinkingResult
from nl2sql.prompts.builder import PromptBuilder
from nl2sql.providers.base import ChatMessage, LLMProvider


class _LLMAmbiguityItem(BaseModel):
    term: str
    ambiguity_type: Literal[
        "ambiguous_metric",
        "missing_timeframe",
        "underspecified_aggregation",
        "multiple_table_candidates",
        "multiple_column_candidates",
        "unresolved_entity",
    ]
    question: str
    options: list[str] = Field(default_factory=list)


class _LLMAmbiguityAssessment(BaseModel):
    is_ambiguous: bool = False
    issues: list[_LLMAmbiguityItem] = Field(default_factory=list)


class AmbiguityDetector:
    """Combines deterministic schema-linking ambiguity checks with optional LLM semantic checks."""

    def __init__(
        self,
        *,
        confidence_threshold: float = 0.65,
        llm_provider: LLMProvider | None = None,
        prompt_builder: PromptBuilder | None = None,
    ) -> None:
        self._confidence_threshold = confidence_threshold
        self._llm = llm_provider
        self._prompt_builder = prompt_builder or PromptBuilder()

    def detect(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
        clarifications: list[ClarificationAnswer] | None = None,
        *,
        use_llm: bool = False,
    ) -> tuple[list[AmbiguityIssue], list[ClarificationQuestion]]:
        """Detect unresolved ambiguities and generate structured clarification questions."""
        if clarifications:
            # User has already answered clarification prompts for this turn; proceed to generation
            # unless deterministic unresolved terms still remain with zero options resolved.
            resolved_terms = {a.question_id for a in clarifications}
        else:
            resolved_terms = set()

        issues: list[AmbiguityIssue] = []
        questions: list[ClarificationQuestion] = []

        # 1. Unresolved terms reported by Person 1's schema linker
        for idx, term in enumerate(linking_result.unresolved_terms):
            qid = f"clarify_unresolved_{idx}"
            if qid in resolved_terms or clarifications:
                continue
            issue_id = f"amb_unresolved_{idx}"
            issues.append(
                AmbiguityIssue(
                    issue_id=issue_id,
                    ambiguity_type=AmbiguityType.UNRESOLVED_ENTITY,
                    term=term,
                    message=f"Could not map '{term}' to a verified table, column, or business metric.",
                )
            )
            questions.append(
                ClarificationQuestion(
                    question_id=qid,
                    issue_id=issue_id,
                    prompt=f"What does '{term}' refer to in your database or business glossary?",
                    options=[],
                    allow_free_text=True,
                )
            )

        # 2. Competing candidates with close confidence for the same entity_text
        linked_table_conf: dict[str, float] = {}
        for cand in linking_result.linked_candidates:
            if cand.object_type == "table":
                tkey = f"{cand.schema_name}.{cand.table_name}".lower()
                linked_table_conf[tkey] = max(linked_table_conf.get(tkey, 0.0), cand.confidence)

        by_term: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for cand in linking_result.linked_candidates:
            target = (
                f"{cand.schema_name}.{cand.table_name}.{cand.column_name}"
                if cand.column_name
                else f"{cand.schema_name}.{cand.table_name}"
            )
            by_term[cand.entity_text.lower()].append((target, cand.confidence))

        for term_key, candidates in by_term.items():
            if len(candidates) < 2 or clarifications:
                continue
            sorted_cands = sorted(candidates, key=lambda x: x[1], reverse=True)
            top_target, top_conf = sorted_cands[0]
            second_target, second_conf = sorted_cands[1]
            if top_target != second_target and abs(top_conf - second_conf) <= 0.12:
                # If this is a column tie, check if one candidate's table is clearly linked in the query
                if top_target.count(".") >= 2 and second_target.count(".") >= 2:
                    top_tbl = ".".join(top_target.split(".")[:2]).lower()
                    sec_tbl = ".".join(second_target.split(".")[:2]).lower()
                    top_col = top_target.split(".")[-1].lower()
                    sec_col = second_target.split(".")[-1].lower()
                    top_tbl_conf = linked_table_conf.get(top_tbl, 0.0)
                    sec_tbl_conf = linked_table_conf.get(sec_tbl, 0.0)

                    # One candidate belongs to a strongly linked table and the other does not.
                    if top_tbl_conf >= 0.70 and sec_tbl_conf < 0.50:
                        continue

                    # Neither candidate's table is linked, but a more specific column on a linked
                    # table already covers this term (e.g. 'loans.loan_amount' covers 'amount').
                    if top_tbl_conf < 0.50 and sec_tbl_conf < 0.50:
                        term_tokens = set(term_key.replace("_", " ").split())
                        covered_by_linked_col = False
                        for cand in linking_result.linked_candidates:
                            if cand.object_type != "column" or not cand.column_name:
                                continue
                            ctbl = f"{cand.schema_name}.{cand.table_name}".lower()
                            if linked_table_conf.get(ctbl, 0.0) < 0.70:
                                continue
                            cand_tokens = set(cand.column_name.lower().replace("_", " ").split())
                            cand_tokens.update(cand.entity_text.lower().replace("_", " ").split())
                            if term_tokens and term_tokens.issubset(cand_tokens):
                                covered_by_linked_col = True
                                break
                        if covered_by_linked_col:
                            continue

                    # Shared identifier/join key columns (e.g. loans.customer_id vs customers.customer_id)
                    # are not business ambiguities when tables share the key via FK relationships.
                    if top_col == sec_col and top_col.endswith("_id"):
                        continue
                issue_id = f"amb_multi_{term_key.replace(' ', '_')}"
                qid = f"clarify_{issue_id}"
                options = [t for t, _ in sorted_cands[:4]]
                amb_type = (
                    AmbiguityType.MULTIPLE_COLUMN_CANDIDATES
                    if "." in top_target and top_target.count(".") >= 2
                    else AmbiguityType.MULTIPLE_TABLE_CANDIDATES
                )
                issues.append(
                    AmbiguityIssue(
                        issue_id=issue_id,
                        ambiguity_type=amb_type,
                        term=term_key,
                        message=(
                            f"Multiple close schema matches found for '{term_key}': "
                            f"{', '.join(options)}."
                        ),
                        candidate_options=options,
                    )
                )
                questions.append(
                    ClarificationQuestion(
                        question_id=qid,
                        issue_id=issue_id,
                        prompt=f"Which field or table should '{term_key}' map to?",
                        options=options,
                        allow_free_text=True,
                    )
                )

        # 3. Overall low linking confidence when no entities were clearly matched
        if (
            not issues
            and not clarifications
            and linking_result.overall_confidence < self._confidence_threshold
        ):
            issue_id = "amb_low_confidence"
            issues.append(
                AmbiguityIssue(
                    issue_id=issue_id,
                    ambiguity_type=AmbiguityType.LOW_LINKING_CONFIDENCE,
                    term=question,
                    message=(
                        f"Schema linking confidence ({linking_result.overall_confidence:.2f}) "
                        f"is below threshold ({self._confidence_threshold:.2f})."
                    ),
                )
            )
            questions.append(
                ClarificationQuestion(
                    question_id=issue_id,
                    issue_id="clarify_low_confidence",
                    prompt=(
                        "Could you clarify which specific metrics, dimensions, or date range "
                        "you would like included?"
                    ),
                    options=[],
                    allow_free_text=True,
                )
            )

        # 4. Optional semantic ambiguity check via LLM (e.g., missing timeframe or metric grain)
        if use_llm and self._llm is not None and not issues and not clarifications:
            raw_msgs = self._prompt_builder.build_ambiguity_messages(
                question, catalog, linking_result, retrieved, clarifications
            )
            messages = [ChatMessage(**m) for m in raw_msgs]
            assessment, _ = self._llm.generate_structured(messages, _LLMAmbiguityAssessment)
            if assessment.is_ambiguous:
                for idx, item in enumerate(assessment.issues):
                    issue_id = f"amb_llm_{idx}"
                    issues.append(
                        AmbiguityIssue(
                            issue_id=issue_id,
                            ambiguity_type=AmbiguityType(item.ambiguity_type),
                            term=item.term,
                            message=item.question,
                            candidate_options=item.options,
                        )
                    )
                    questions.append(
                        ClarificationQuestion(
                            question_id=f"clarify_llm_{idx}",
                            issue_id=issue_id,
                            prompt=item.question,
                            options=item.options,
                            allow_free_text=True,
                        )
                    )

        return issues, questions
