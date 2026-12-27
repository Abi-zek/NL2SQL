"""Ambiguity detection, clarification validation, and type-aware clarification resolution."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import re
from typing import Literal
from pydantic import BaseModel, Field

from nl2sql.contracts.pipeline import (
    AmbiguityIssue,
    AmbiguityType,
    ClarificationAnswer,
    ClarificationQuestion,
    ResolvedClarification,
    RetrievedContext,
)
from nl2sql.contracts.upstream import LinkedCandidate, MetadataCatalog, SchemaLinkingResult
from nl2sql.nlu.extractor import NLUAnalysis, NLUExtractor
from nl2sql.prompts.builder import PromptBuilder
from nl2sql.providers.base import ChatMessage, LLMProvider

_ALWAYS_NON_INFORMATIVE = {"idk", "n/a", "na", "none", "?", "-", "unsure", "unknown", "whatever", "anything"}
_YES_NO_VALUES = {"yes", "no", "y", "n"}
_TOK_RE = re.compile(r"[a-z0-9_]+")
_AGG_KEYWORDS = {
    "sum": "SUM",
    "total": "SUM",
    "count": "COUNT",
    "average": "AVG",
    "avg": "AVG",
    "mean": "AVG",
    "minimum": "MIN",
    "min": "MIN",
    "maximum": "MAX",
    "max": "MAX",
    "distinct": "COUNT(DISTINCT)",
    "daily": "daily",
    "weekly": "weekly",
    "monthly": "monthly",
    "quarterly": "quarterly",
    "yearly": "yearly",
}
_TIME_HINT_RE = re.compile(
    r"\b(last\s+\d+\s+\w+|past\s+\d+\s+\w+|this\s+\w+|last\s+\w+|ytd|qtd|mtd|all\s+time|\d{4}-\d{2}-\d{2}|20\d{2}|since\s+\S+|between\s+\S+\s+and\s+\S+)\b",
    re.IGNORECASE,
)


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in _TOK_RE.findall(text.lower()):
        out.add(tok)
        if "_" in tok:
            out.update(p for p in tok.split("_") if p)
    return out


def _normalized_phrase_tokens(text: str) -> frozenset[str]:
    normalized: set[str] = set()
    for token in _tokens(text):
        if token.endswith("ies") and len(token) > 4:
            normalized.add(token[:-3] + "y")
        elif token.endswith("es") and len(token) > 4:
            normalized.add(token[:-2])
        elif token.endswith("s") and len(token) > 3:
            normalized.add(token[:-1])
        else:
            normalized.add(token)
    return frozenset(normalized)


def _explicit_table_keys(
    catalog: MetadataCatalog,
    nlu_analysis: NLUAnalysis | None,
) -> set[str]:
    if nlu_analysis is None:
        return set()

    mentions = [
        *nlu_analysis.business_entities,
        *(
            entity.text
            for entity in nlu_analysis.entities
            if entity.entity_type == "table"
        ),
    ]

    mention_keys = {
        _normalized_phrase_tokens(mention)
        for mention in mentions
        if _normalized_phrase_tokens(mention)
    }

    explicit: set[str] = set()
    for table in catalog.tables:
        names = [table.table_name, *table.synonyms]
        if any(
            _normalized_phrase_tokens(name) in mention_keys
            for name in names
        ):
            explicit.add(
                f"{table.schema_name.lower()}.{table.table_name.lower()}"
            )

    return explicit


def _are_fk_equivalent_columns(options: list[str], catalog: MetadataCatalog) -> bool:
    """Return True when all candidate columns are join-equivalent via ForeignKeyRelation edges."""
    if len(options) < 2:
        return False
    adj: dict[str, set[str]] = {}
    for fk in catalog.foreign_keys:
        src = f"{fk.from_schema}.{fk.from_table}.{fk.from_column}".lower()
        tgt = f"{fk.to_schema}.{fk.to_table}.{fk.to_column}".lower()
        adj.setdefault(src, set()).add(tgt)
        adj.setdefault(tgt, set()).add(src)
    start = options[0].lower()
    if start not in adj:
        return False
    visited: set[str] = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, set()):
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return all(opt.lower() in visited for opt in options[1:])


def _is_yes_no_allowed(question: ClarificationQuestion | None) -> bool:
    if question is None:
        return False
    opt_lows = {o.strip().lower() for o in question.options}
    if opt_lows & _YES_NO_VALUES:
        return True
    prompt_low = question.prompt.lower()
    return prompt_low.startswith(("do you ", "should ", "is ", "are ", "include ", "exclude "))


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

    @staticmethod
    def validate_clarifications(
        clarifications: list[ClarificationAnswer] | None,
        questions: list[ClarificationQuestion] | None = None,
        *,
        accepted_question_ids: set[str] | None = None,
        require_known_questions: bool = True,
    ) -> list[str]:
        """Validate clarification answers against server-issued questions, options, and policy."""
        if not clarifications:
            return []

        errors: list[str] = []
        q_map = {q.question_id: q for q in (questions or [])}
        if require_known_questions and not q_map:
            return ["Clarification answers cannot be validated without server-issued question metadata."]

        seen_qids: set[str] = set()
        accepted_ids = accepted_question_ids or set()

        for ans in clarifications:
            qid = ans.question_id.strip()
            if not qid:
                errors.append("Clarification answer is missing question_id.")
                continue
            if qid in seen_qids:
                errors.append(f"Duplicate clarification answer for '{qid}'.")
                continue
            seen_qids.add(qid)

            if qid in accepted_ids:
                errors.append(f"Clarification question '{qid}' has already been answered and accepted.")
                continue

            if q_map and qid not in q_map:
                errors.append(f"Unknown or expired clarification question_id '{qid}'.")
                continue

            has_opt = bool(ans.selected_option and ans.selected_option.strip())
            has_text = bool(ans.free_text and ans.free_text.strip())
            if has_opt and has_text:
                errors.append(
                    f"Clarification '{qid}' must provide either selected_option or free_text, not both."
                )
                continue
            if not has_opt and not has_text:
                errors.append(f"Clarification answer for '{qid}' must not be empty.")
                continue

            resolved_text = ans.resolved_text()
            low_text = resolved_text.strip().lower()
            q = q_map.get(qid)

            if low_text in _ALWAYS_NON_INFORMATIVE:
                errors.append(f"Clarification answer '{resolved_text}' for '{qid}' is not informative.")
                continue
            if low_text in _YES_NO_VALUES and not _is_yes_no_allowed(q):
                errors.append(
                    f"Clarification answer '{resolved_text}' for '{qid}' is not valid for a non-boolean question."
                )
                continue

            if q is not None:
                if has_opt and q.options and ans.selected_option.strip() not in q.options:
                    errors.append(
                        f"Selected option '{ans.selected_option}' is not valid for '{qid}'."
                    )
                if has_text and not q.allow_free_text:
                    errors.append(
                        f"Clarification '{qid}' does not allow free-text; select one of the provided options."
                    )

        return errors

    @staticmethod
    def apply_clarifications(
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        clarifications: list[ClarificationAnswer] | None,
        questions: list[ClarificationQuestion] | None = None,
        *,
        nlu_analysis: NLUAnalysis | None = None,
    ) -> tuple[SchemaLinkingResult, list[ResolvedClarification], NLUAnalysis | None]:
        """Authoritatively apply validated clarification answers to linking and NLU state."""
        if not clarifications:
            return linking_result, [], nlu_analysis

        q_map = {q.question_id: q for q in (questions or [])}
        table_lookup = catalog.table_lookup()
        updated_candidates = list(linking_result.linked_candidates)
        remaining_unresolved = list(linking_result.unresolved_terms)
        explicit_tables = _explicit_table_keys(catalog, nlu_analysis)
        resolved_records: list[ResolvedClarification] = []
        nlu_extractor = NLUExtractor()

        for ans in clarifications:
            qid = ans.question_id.strip()
            answer_text = ans.resolved_text()
            q = q_map.get(qid)
            if q is None:
                resolved_records.append(
                    ResolvedClarification(
                        question_id=qid,
                        answer_text=answer_text,
                        is_resolved=False,
                        resolution_note="Missing server-issued question metadata.",
                    )
                )
                continue

            term = q.term.strip()
            amb_type = q.ambiguity_type
            ans_lower = answer_text.lower()
            ans_tokens = _tokens(answer_text)

            matched_tables: list[str] = []
            matched_columns: list[str] = []
            added_cands: list[LinkedCandidate] = []
            applied_constraint = ""
            is_resolved = False
            note = ""

            if amb_type in {
                AmbiguityType.MULTIPLE_COLUMN_CANDIDATES,
                AmbiguityType.MULTIPLE_TABLE_CANDIDATES,
            }:
                allowed_targets = q.candidate_options or q.options
                normalized_answer = ".".join(
                    part.strip().lower() for part in answer_text.split(".")
                )
                exact_matches = [
                    target
                    for target in allowed_targets
                    if ".".join(part.strip().lower() for part in target.split("."))
                    == normalized_answer
                ]
                matched_targets = exact_matches

                if not exact_matches:
                    # Consider successively less-specific forms only when the complete
                    # qualified candidate was not selected. Ambiguous forms stay unresolved.
                    for specificity in (2, 1):
                        fallback_matches: list[str] = []
                        for target in allowed_targets:
                            parts = [
                                part.strip().lower()
                                for part in target.split(".")
                            ]
                            if len(parts) == 3 and specificity == 2:
                                fallback = ".".join(parts[-2:])
                            elif specificity == 1:
                                fallback = parts[-1] if len(parts) in {2, 3} else ""
                            else:
                                fallback = ""
                            if fallback and normalized_answer == fallback:
                                fallback_matches.append(target)
                        if fallback_matches:
                            matched_targets = fallback_matches
                            break

                if len(matched_targets) == 1:
                    chosen = matched_targets[0]
                    parts = chosen.split(".")
                    if len(parts) == 3:
                        tkey = f"{parts[0].lower()}.{parts[1].lower()}"
                        tbl = table_lookup.get(tkey)
                        actual_column = (
                            next(
                                (
                                    col.name
                                    for col in tbl.columns
                                    if col.name.lower() == parts[2].lower()
                                ),
                                None,
                            )
                            if tbl
                            else None
                        )
                        if tbl and actual_column:
                            matched_tables.append(tbl.qualified_name)
                            matched_columns.append(f"{tbl.qualified_name}.{actual_column}")
                            added_cands.append(
                                LinkedCandidate(
                                    entity_text=term or actual_column.replace("_", " "),
                                    object_type="column",
                                    schema_name=tbl.schema_name,
                                    table_name=tbl.table_name,
                                    column_name=actual_column,
                                    confidence=0.96,
                                    source="metadata",
                                )
                            )
                            applied_constraint = f"column:{tbl.qualified_name}.{actual_column}"
                            is_resolved = True
                            note = f"Selected {tbl.qualified_name}.{actual_column} from issue candidates."
                    elif len(parts) == 2:
                        tkey = f"{parts[0].lower()}.{parts[1].lower()}"
                        tbl = table_lookup.get(tkey)
                        if tbl:
                            matched_tables.append(tbl.qualified_name)
                            added_cands.append(
                                LinkedCandidate(
                                    entity_text=term or tbl.table_name,
                                    object_type="table",
                                    schema_name=tbl.schema_name,
                                    table_name=tbl.table_name,
                                    confidence=0.95,
                                    source="metadata",
                                )
                            )
                            applied_constraint = f"table:{tbl.qualified_name}"
                            is_resolved = True
                            note = f"Selected {tbl.qualified_name} from issue candidates."
                else:
                    note = (
                        "Answer was still ambiguous across candidate options."
                        if len(matched_targets) > 1
                        else "Answer did not match any candidate option for this issue."
                    )

            elif amb_type == AmbiguityType.UNRESOLVED_ENTITY:
                col_matches: list[tuple[str, str, str, bool]] = []
                tbl_matches: list[tuple[str, str, bool]] = []
                for tbl in catalog.tables:
                    q_tbl = tbl.qualified_name
                    is_linked = q_tbl.lower() in explicit_tables
                    if (
                        q_tbl.lower() == ans_lower
                        or q_tbl.lower() in ans_lower
                        or tbl.table_name.lower() in ans_tokens
                        or any(s.lower() == ans_lower for s in tbl.synonyms)
                    ):
                        tbl_matches.append((tbl.schema_name, tbl.table_name, is_linked))
                    for col in tbl.columns:
                        q_col = f"{q_tbl}.{col.name}"
                        if (
                            q_col.lower() in ans_lower
                            or f"{tbl.table_name.lower()}.{col.name.lower()}" in ans_lower
                            or col.name.lower() in ans_tokens
                            or any(s.lower() == ans_lower for s in col.synonyms)
                        ):
                            col_matches.append((tbl.schema_name, tbl.table_name, col.name, is_linked))

                # Prefer matches on already-linked tables when multiple tables share a bare column name
                if len(col_matches) > 1 and any(m[3] for m in col_matches):
                    col_matches = [m for m in col_matches if m[3]]
                if len(tbl_matches) > 1 and any(m[2] for m in tbl_matches):
                    tbl_matches = [m for m in tbl_matches if m[2]]

                if len(col_matches) == 1:
                    s_name, t_name, c_name, _ = col_matches[0]
                    q_tbl = f"{s_name}.{t_name}"
                    q_col = f"{q_tbl}.{c_name}"
                    matched_tables.append(q_tbl)
                    matched_columns.append(q_col)
                    added_cands.append(
                        LinkedCandidate(
                            entity_text=term or c_name.replace("_", " "),
                            object_type="column",
                            schema_name=s_name,
                            table_name=t_name,
                            column_name=c_name,
                            confidence=0.95,
                            source="metadata",
                        )
                    )
                    applied_constraint = f"metric:{q_col}"
                    is_resolved = True
                    note = f"Mapped '{term}' to {q_col}."
                elif not col_matches and len(tbl_matches) == 1:
                    s_name, t_name, _ = tbl_matches[0]
                    q_tbl = f"{s_name}.{t_name}"
                    matched_tables.append(q_tbl)
                    added_cands.append(
                        LinkedCandidate(
                            entity_text=term or t_name,
                            object_type="table",
                            schema_name=s_name,
                            table_name=t_name,
                            confidence=0.93,
                            source="metadata",
                        )
                    )
                    applied_constraint = f"table:{q_tbl}"
                    is_resolved = True
                    note = f"Mapped '{term}' to {q_tbl}."
                else:
                    kg_metric = next(
                        (m for m in linking_result.kg_context.metrics if m.name.lower() in ans_lower),
                        None,
                    )
                    if kg_metric is not None:
                        applied_constraint = f"metric:{kg_metric.name}"
                        is_resolved = True
                        note = f"Mapped '{term}' to KG metric '{kg_metric.name}'."
                    else:
                        note = (
                            "Answer matched multiple unrelated schema objects; please specify table.column."
                            if (len(col_matches) > 1 or len(tbl_matches) > 1)
                            else "Answer did not match a verified table, column, or metric."
                        )

            elif amb_type == AmbiguityType.MISSING_TIMEFRAME:
                parsed_nlu = nlu_extractor.extract(answer_text)
                tf_match = _TIME_HINT_RE.search(answer_text)
                tf_val = (
                    parsed_nlu.time_constraints[0]
                    if parsed_nlu.time_constraints
                    else (tf_match.group(1) if tf_match else (ans.selected_option or "").strip())
                )
                if tf_val:
                    applied_constraint = f"time_range:{tf_val}"
                    is_resolved = True
                    note = f"Applied timeframe constraint '{tf_val}'."
                else:
                    note = "Could not interpret a concrete timeframe from the answer."

            elif amb_type == AmbiguityType.UNDERSPECIFIED_AGGREGATION:
                agg_hit = next(
                    (norm for kw, norm in _AGG_KEYWORDS.items() if kw in ans_tokens),
                    (ans.selected_option or "").strip(),
                )
                if agg_hit:
                    applied_constraint = f"aggregation:{agg_hit}"
                    is_resolved = True
                    note = f"Applied aggregation/grain '{agg_hit}'."
                else:
                    note = "Could not interpret aggregation or grain from the answer."

            elif amb_type in {AmbiguityType.AMBIGUOUS_METRIC, AmbiguityType.LOW_LINKING_CONFIDENCE}:
                if ans.selected_option and ans.selected_option.strip():
                    allowed = set(q.options or q.candidate_options)
                    selected = ans.selected_option.strip()
                    if selected in allowed:
                        applied_constraint = f"metric:{selected}"
                        is_resolved = True
                        note = f"Applied selected definition '{selected}'."
                    else:
                        note = "Selected value was not one of the server-issued metadata-backed options."
                else:
                    kg_metric = next(
                        (
                            m for m in linking_result.kg_context.metrics
                            if m.name.lower() in ans_tokens
                        ),
                        None,
                    )
                    col_or_table_match = any(
                        answer_text.lower() in {
                            c.entity_text.lower(),
                            c.table_name.lower(),
                            (c.column_name or "").lower(),
                        }
                        for c in updated_candidates
                    )
                    if kg_metric is not None:
                        applied_constraint = f"metric:{kg_metric.name}"
                        is_resolved = True
                        note = f"Applied verified glossary metric '{kg_metric.name}'."
                    elif col_or_table_match:
                        applied_constraint = f"scope:{answer_text.strip()}"
                        is_resolved = True
                        note = f"Applied verified schema scope '{answer_text.strip()}'."
                    else:
                        note = "Answer did not map to a verified column, table, or glossary metric."

            if is_resolved:
                if term and (matched_columns or matched_tables):
                    norm_term = term.lower()
                    selected_targets = {
                        target.lower() for target in matched_columns
                    } | {target.lower() for target in matched_tables}
                    updated_candidates = [
                        c
                        for c in updated_candidates
                        if c.entity_text.lower() != norm_term
                        or (
                            (
                                f"{c.schema_name}.{c.table_name}.{c.column_name}".lower()
                                in selected_targets
                            )
                            if c.column_name
                            else f"{c.schema_name}.{c.table_name}".lower()
                            in selected_targets
                        )
                    ]
                existing_keys = {
                    (c.object_type, c.schema_name.lower(), c.table_name.lower(), (c.column_name or "").lower())
                    for c in updated_candidates
                }
                for cand in added_cands:
                    ckey = (cand.object_type, cand.schema_name.lower(), cand.table_name.lower(), (cand.column_name or "").lower())
                    if ckey not in existing_keys:
                        existing_keys.add(ckey)
                        updated_candidates.insert(0, cand)
                if term and amb_type == AmbiguityType.UNRESOLVED_ENTITY:
                    remaining_unresolved = [
                        u for u in remaining_unresolved if u.strip().lower() != term.lower()
                    ]

            resolved_records.append(
                ResolvedClarification(
                    question_id=qid,
                    issue_id=q.issue_id,
                    term=term,
                    ambiguity_type=amb_type,
                    question_prompt=q.prompt,
                    answer_text=answer_text,
                    resolved_tables=matched_tables,
                    resolved_columns=matched_columns,
                    applied_constraint=applied_constraint,
                    is_resolved=is_resolved,
                    resolution_note=note,
                )
            )

        # Recompute confidence strictly from verified candidates and remaining unresolved terms
        overall_conf = linking_result.overall_confidence
        if updated_candidates:
            top_scores = sorted((c.confidence for c in updated_candidates), reverse=True)[:3]
            avg_top = sum(top_scores) / len(top_scores)
            penalty = min(0.45, 0.2 * len(remaining_unresolved))
            overall_conf = round(max(0.0, min(1.0, avg_top - penalty)), 4)

        updated_linking = linking_result.model_copy(
            update={
                "linked_candidates": updated_candidates,
                "unresolved_terms": remaining_unresolved,
                "overall_confidence": overall_conf,
            }
        )
        updated_nlu = (
            NLUExtractor.apply_clarification_constraints(nlu_analysis, resolved_records)
            if nlu_analysis is not None
            else None
        )
        return updated_linking, resolved_records, updated_nlu

    def detect(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
        clarifications: list[ClarificationAnswer] | None = None,
        *,
        clarification_questions: list[ClarificationQuestion] | None = None,
        resolved_clarifications: list[ResolvedClarification] | None = None,
        nlu_analysis: NLUAnalysis | None = None,
        use_llm: bool = False,
    ) -> tuple[list[AmbiguityIssue], list[ClarificationQuestion]]:
        """Detect unresolved ambiguities using already-applied resolved_clarifications."""
        nlu_analysis = nlu_analysis or NLUExtractor().extract(question)
        resolved_list = resolved_clarifications or []
        prior_q_by_key = {
            (q.ambiguity_type, q.term.strip().lower()): q
            for q in (clarification_questions or [])
            if q.ambiguity_type is not None and q.term.strip()
        }

        resolved_qids = {r.question_id for r in resolved_list if r.is_resolved}
        resolved_keys = {
            (r.ambiguity_type, r.term.strip().lower())
            for r in resolved_list
            if r.is_resolved and r.ambiguity_type is not None and r.term.strip()
        }

        def make_ids(amb_type: AmbiguityType, term: str, candidates: list[str]) -> tuple[str, str]:
            existing_q = prior_q_by_key.get((amb_type, term.strip().lower()))
            if existing_q is not None:
                return existing_q.issue_id, existing_q.question_id
            sig_parts = [amb_type.value, term.strip().lower(), *sorted(c.lower() for c in candidates)]
            issue_id = _stable_id("iss", *sig_parts)
            question_id = _stable_id("q", catalog.metadata_version, *sig_parts)
            return issue_id, question_id

        def is_issue_resolved(qid: str, amb_type: AmbiguityType, term: str) -> bool:
            return qid in resolved_qids or (amb_type, term.strip().lower()) in resolved_keys

        issues: list[AmbiguityIssue] = []
        questions: list[ClarificationQuestion] = []

        # 1. Unresolved terms reported by schema linker
        for term in linking_result.unresolved_terms:
            issue_id, qid = make_ids(AmbiguityType.UNRESOLVED_ENTITY, term, [])
            if is_issue_resolved(qid, AmbiguityType.UNRESOLVED_ENTITY, term):
                continue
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
                    term=term,
                    ambiguity_type=AmbiguityType.UNRESOLVED_ENTITY,
                    prompt=f"What does '{term}' refer to in your database or business glossary?",
                    candidate_options=[],
                    options=[],
                    allow_free_text=True,
                    metadata_version=catalog.metadata_version,
                )
            )

        # 2. Competing candidates with close confidence after contextual ranking
        explicit_tables = _explicit_table_keys(catalog, nlu_analysis)
        linked_table_set = {
            f"{c.schema_name.lower()}.{c.table_name.lower()}"
            for c in linking_result.linked_candidates
            if c.object_type == "table"
        }
        by_term: dict[str, list[tuple[str, float, str]]] = defaultdict(list)
        for cand in linking_result.linked_candidates:
            table_key = f"{cand.schema_name.lower()}.{cand.table_name.lower()}"
            target = (
                f"{cand.schema_name}.{cand.table_name}.{cand.column_name}"
                if cand.column_name
                else f"{cand.schema_name}.{cand.table_name}"
            )
            by_term[cand.entity_text.lower()].append((target, cand.confidence, table_key))

        for term_key, candidates in by_term.items():
            if len(candidates) < 2:
                continue

            if explicit_tables:
                owned = [c for c in candidates if c[2] in explicit_tables]
                if owned and len(owned) < len(candidates):
                    candidates = owned

            # Apply grammatical attribute ownership only when the NLU hint,
            # catalog metadata, and linked candidate all agree unambiguously.
            if nlu_analysis is not None:
                matching_hints = [
                    hint
                    for hint in nlu_analysis.ownership_hints
                    if hint.attribute.strip().lower() == term_key
                ]
                if len(matching_hints) == 1:
                    owner_text = matching_hints[0].owner.strip().lower()
                    owner_tables = [
                        table
                        for table in catalog.tables
                        if table.table_name.strip().lower() == owner_text
                        or any(
                            synonym.strip().lower() == owner_text
                            for synonym in table.synonyms
                        )
                    ]
                    if len(owner_tables) == 1:
                        owner_table = owner_tables[0]
                        attribute_columns = [
                            column
                            for column in owner_table.columns
                            if column.name.strip().lower() == term_key
                            or any(
                                synonym.strip().lower() == term_key
                                for synonym in column.synonyms
                            )
                        ]
                        if len(attribute_columns) == 1:
                            owner_table_key = (
                                f"{owner_table.schema_name.lower()}."
                                f"{owner_table.table_name.lower()}"
                            )
                            owner_column_target = (
                                f"{owner_table.schema_name}."
                                f"{owner_table.table_name}."
                                f"{attribute_columns[0].name}"
                            ).lower()
                            ownership_candidates = [
                                candidate
                                for candidate in candidates
                                if candidate[2] == owner_table_key
                                and candidate[0].lower() == owner_column_target
                            ]
                            if ownership_candidates:
                                candidates = ownership_candidates

            # Check explicit modifier+attribute phrase in the user question (e.g. "branch city",
            # "loan status", "card transaction amount", "ticket status") to resolve owning table by intent.
            q_low = question.lower()
            phrase_matched: list[tuple[str, float, str]] = []
            for cand in candidates:
                t_parts = cand[2].split(".")[-1]
                sing = t_parts[:-3] + "y" if t_parts.endswith("ies") and len(t_parts) > 4 else (
                    t_parts[:-2] if t_parts.endswith("es") and len(t_parts) > 4 else (
                        t_parts[:-1] if t_parts.endswith("s") and len(t_parts) > 3 else t_parts
                    )
                )
                owner_phrases = {t_parts.replace("_", " "), sing.replace("_", " ")}
                if any(
                    f"{op} {term_key}" in q_low or f"{op}'s {term_key}" in q_low
                    for op in owner_phrases
                ):
                    phrase_matched.append(cand)
            if len(phrase_matched) == 1:
                candidates = phrase_matched
            elif explicit_tables:
                # Prefer candidates on tables directly connected (1-hop FK) to explicitly mentioned tables
                # over tables multiple hops away via unmentioned intermediate tables.
                fk_neighbors: set[str] = set()
                for fk in catalog.foreign_keys:
                    src = f"{fk.from_schema}.{fk.from_table}".lower()
                    tgt = f"{fk.to_schema}.{fk.to_table}".lower()
                    if src in explicit_tables and tgt not in explicit_tables:
                        fk_neighbors.add(tgt)
                    elif tgt in explicit_tables and src not in explicit_tables:
                        fk_neighbors.add(src)
                neighbor_cands = [c for c in candidates if c[2] in fk_neighbors]
                if neighbor_cands and len(neighbor_cands) < len(candidates):
                    candidates = neighbor_cands

            sorted_cands = sorted(candidates, key=lambda x: x[1], reverse=True)
            top_target, top_conf, _ = sorted_cands[0]
            amb_type = (
                AmbiguityType.MULTIPLE_COLUMN_CANDIDATES
                if "." in top_target and top_target.count(".") >= 2
                else AmbiguityType.MULTIPLE_TABLE_CANDIDATES
            )
            plausible = [
                t
                for t, conf, _ in sorted_cands
                if (top_conf - conf) <= 0.12
            ]
            unique_plausible = list(dict.fromkeys(plausible))

            if len(unique_plausible) >= 2:
                # FK-equivalent join keys (e.g. accounts.customer_id <-> customers.customer_id,
                # accounts.branch_id <-> branches.branch_id) have identical values in equijoins.
                if (
                    amb_type == AmbiguityType.MULTIPLE_COLUMN_CANDIDATES
                    and _are_fk_equivalent_columns(unique_plausible, catalog)
                ):
                    continue
                # When multiple tables are linked/needed in the same query (e.g. card_transactions + transactions)
                # and each has a co-occurring generic measure like 'amount', both are used together — not ambiguous.
                cooccurring_tables = explicit_tables | linked_table_set
                if (
                    amb_type == AmbiguityType.MULTIPLE_COLUMN_CANDIDATES
                    and len(cooccurring_tables) >= 2
                    and term_key in {"amount", "status", "type", "date", "balance", "id", "created_at"}
                    and all(
                        any(cand[0] == opt and cand[2] in cooccurring_tables for cand in sorted_cands)
                        for opt in unique_plausible
                    )
                ):
                    continue
                options = unique_plausible[:4]
                issue_id, qid = make_ids(amb_type, term_key, options)
                if is_issue_resolved(qid, amb_type, term_key):
                    continue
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
                        term=term_key,
                        ambiguity_type=amb_type,
                        prompt=f"Which field or table should '{term_key}' map to?",
                        candidate_options=options,
                        options=options,
                        allow_free_text=True,
                        metadata_version=catalog.metadata_version,
                    )
                )

        # 3. Overall low linking confidence when no specific entity issues were emitted
        if (
            not issues
            and linking_result.overall_confidence < self._confidence_threshold
        ):
            issue_id, qid = make_ids(AmbiguityType.LOW_LINKING_CONFIDENCE, "low_confidence", [])
            if not is_issue_resolved(qid, AmbiguityType.LOW_LINKING_CONFIDENCE, "low_confidence"):
                issues.append(
                    AmbiguityIssue(
                        issue_id=issue_id,
                        ambiguity_type=AmbiguityType.LOW_LINKING_CONFIDENCE,
                        term="low_confidence",
                        message=(
                            f"Schema linking confidence ({linking_result.overall_confidence:.2f}) "
                            f"is below threshold ({self._confidence_threshold:.2f})."
                        ),
                    )
                )
                questions.append(
                    ClarificationQuestion(
                        question_id=qid,
                        issue_id=issue_id,
                        term="low_confidence",
                        ambiguity_type=AmbiguityType.LOW_LINKING_CONFIDENCE,
                        prompt=(
                            "Could you clarify which specific metrics, dimensions, or date range "
                            "you would like included?"
                        ),
                        candidate_options=[],
                        options=[],
                        allow_free_text=True,
                        metadata_version=catalog.metadata_version,
                    )
                )

        # 4. Optional semantic ambiguity check via LLM (e.g., missing timeframe or metric grain)
        if use_llm and self._llm is not None and not issues:
            raw_msgs = self._prompt_builder.build_ambiguity_messages(
                question,
                catalog,
                linking_result,
                retrieved,
                clarifications,
                clarification_questions=clarification_questions,
                resolved_clarifications=resolved_list,
                nlu_analysis=nlu_analysis,
            )
            messages = [ChatMessage(**m) for m in raw_msgs]
            assessment, _ = self._llm.generate_structured(messages, _LLMAmbiguityAssessment)
            if assessment.is_ambiguous:
                for item in assessment.issues:
                    amb_type = AmbiguityType(item.ambiguity_type)
                    issue_id, qid = make_ids(amb_type, item.term, item.options)
                    if is_issue_resolved(qid, amb_type, item.term):
                        continue
                    issues.append(
                        AmbiguityIssue(
                            issue_id=issue_id,
                            ambiguity_type=amb_type,
                            term=item.term,
                            message=item.question,
                            candidate_options=item.options,
                        )
                    )
                    questions.append(
                        ClarificationQuestion(
                            question_id=qid,
                            issue_id=issue_id,
                            term=item.term,
                            ambiguity_type=amb_type,
                            prompt=item.question,
                            candidate_options=item.options,
                            options=item.options,
                            allow_free_text=True,
                            metadata_version=catalog.metadata_version,
                        )
                    )

        return issues, questions
