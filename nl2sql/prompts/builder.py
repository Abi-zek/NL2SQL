"""Model-agnostic prompt builder grounded in verified metadata and KG context."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nl2sql.config import ModelProfile
from nl2sql.contracts.pipeline import (
    ChunkType,
    ClarificationAnswer,
    ClarificationQuestion,
    ResolvedClarification,
    RetrievedContext,
    ValidationIssue,
)
from nl2sql.contracts.upstream import Dialect, MetadataCatalog, SchemaLinkingResult

if TYPE_CHECKING:
    from nl2sql.nlu.extractor import NLUAnalysis

_DIALECT_GUIDANCE: dict[Dialect, str] = {
    Dialect.POSTGRESQL: (
        "Target Dialect: PostgreSQL SQL. Use PostgreSQL functions/syntax (e.g., DATE_TRUNC, "
        "ILIKE, :: casts, COALESCE, NULLIF). Use named parameter placeholders like :param_name "
        "for literal filter values."
    ),
    Dialect.REDSHIFT: (
        "Target Dialect: Amazon Redshift SQL. Use Redshift-compatible functions and named "
        "parameter placeholders like :param_name."
    ),
    Dialect.TSQL: (
        "Target Dialect: Microsoft SQL Server T-SQL. Use TOP/OFFSET-FETCH and DATEADD/DATEDIFF "
        "with named parameter placeholders like :param_name."
    ),
    Dialect.DATABRICKS: (
        "Target Dialect: Databricks SQL. Use Spark/Databricks SQL syntax with named parameter "
        "placeholders like :param_name."
    ),
}


class PromptBuilder:
    """Builds compact, grounded prompts for ambiguity checking, SQL generation, and correction."""

    @staticmethod
    def format_schema_context(
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
    ) -> str:
        """Render verified tables, KG metrics, join paths, and retrieved examples cleanly."""
        sections: list[str] = []

        # Group retrieved chunks by type for deterministic readability across small SLMs.
        tables = [c.chunk.text for c in retrieved.chunks if c.chunk.chunk_type == ChunkType.TABLE_SCHEMA]
        metrics = [c.chunk.text for c in retrieved.chunks if c.chunk.chunk_type == ChunkType.BUSINESS_METRIC]
        glossary = [c.chunk.text for c in retrieved.chunks if c.chunk.chunk_type == ChunkType.GLOSSARY]
        joins = [c.chunk.text for c in retrieved.chunks if c.chunk.chunk_type == ChunkType.JOIN_PATH]
        examples = [c.chunk.text for c in retrieved.chunks if c.chunk.chunk_type == ChunkType.FEW_SHOT_EXAMPLE]

        if tables:
            sections.append("### VERIFIED TABLES & COLUMNS\n" + "\n\n".join(tables))
        elif catalog.tables:
            # Fallback to compact catalog listing if retriever returned zero table chunks.
            fallback = [
                f"- {t.qualified_name}: {', '.join(c.name + ' (' + c.data_type + ')' for c in t.columns)}"
                for t in catalog.tables
            ]
            sections.append("### VERIFIED TABLES & COLUMNS\n" + "\n".join(fallback))

        if joins:
            sections.append("### VERIFIED JOIN PATHS\n" + "\n\n".join(joins))

        if metrics or glossary:
            biz_parts = metrics + glossary
            sections.append("### BUSINESS DEFINITIONS & GLOSSARY\n" + "\n\n".join(biz_parts))

        if linking_result.linked_candidates:
            linked_lines = [
                f"- '{c.entity_text}' -> {c.schema_name}.{c.table_name}"
                + (f".{c.column_name}" if c.column_name else "")
                + f" ({c.object_type}, conf={c.confidence:.2f})"
                for c in linking_result.linked_candidates[:15]
            ]
            sections.append("### LINKED ENTITIES\n" + "\n".join(linked_lines))

        if examples:
            sections.append("### SIMILAR VERIFIED EXAMPLES\n" + "\n\n".join(examples))

        return "\n\n".join(sections)

    @staticmethod
    def format_nlu_context(
        linking_result: SchemaLinkingResult,
        nlu_analysis: NLUAnalysis | None = None,
    ) -> str:
        """Render structured NLU entities and explicit constraints for ambiguity and SQL prompts."""
        grouped: dict[str, list[str]] = {}
        for ent in linking_result.entities:
            val = ent.normalized_value or ent.text
            label = f"{ent.text} ({val})" if ent.normalized_value and ent.normalized_value.lower() != ent.text.lower() else ent.text
            bucket = grouped.setdefault(ent.entity_type, [])
            if label not in bucket:
                bucket.append(label)

        if nlu_analysis is not None:
            for key, values in (
                ("table", nlu_analysis.business_entities),
                ("dimension", nlu_analysis.dimensions),
                ("metric", nlu_analysis.metrics),
                ("filter_value", nlu_analysis.filters),
                ("sort", nlu_analysis.sorting),
                ("time_range", nlu_analysis.time_constraints),
            ):
                bucket = grouped.setdefault(key, [])
                for v in values:
                    if v not in bucket:
                        bucket.append(v)

        lines = [f"- Intent: {linking_result.intent.value}"]
        labels = [
            ("table", "Business Entities"),
            ("metric", "Metrics"),
            ("dimension", "Dimensions / Grouping"),
            ("filter_value", "Filters"),
            ("time_range", "Time Constraints"),
            ("sort", "Sorting"),
            ("limit", "Limit"),
        ]
        for key, title in labels:
            vals = grouped.get(key)
            if vals:
                lines.append(f"- {title}: {', '.join(vals)}")

        if nlu_analysis is not None and nlu_analysis.universal_constraints:
            lines.append(
                "- Universal Constraints (must hold for every matching value): "
                + ", ".join(nlu_analysis.universal_constraints)
            )

        if nlu_analysis is not None and nlu_analysis.negative_existence_constraints:
            lines.append(
                "- Negative Existence Constraints (no matching row may exist): "
                + ", ".join(nlu_analysis.negative_existence_constraints)
            )

        if nlu_analysis is not None and nlu_analysis.explicit_requirements:
            lines.append(f"- Explicit Requirements: {', '.join(nlu_analysis.explicit_requirements)}")

        return "### STRUCTURED NLU ENTITIES & CONSTRAINTS\n" + "\n".join(lines)

    @staticmethod
    def format_clarifications(
        questions: list[ClarificationQuestion] | None,
        answers: list[ClarificationAnswer],
        resolved_clarifications: list[ResolvedClarification] | None = None,
    ) -> str:
        """Render user clarification Q&A pairs and resolved schema mappings for prompting."""
        if not answers and not resolved_clarifications:
            return ""
        q_map = {q.question_id: q for q in (questions or [])}
        lines = [
            "### STRUCTURED USER CLARIFICATIONS",
            "Note: Use these answers to resolve business intent; never invent tables/columns outside VERIFIED TABLES & COLUMNS.",
        ]
        if resolved_clarifications:
            for rc in resolved_clarifications:
                q = q_map.get(rc.question_id)
                q_text = rc.question_prompt or (q.prompt if q else "")
                term_label = rc.term or (q.term if q else "")
                header = q_text or (f"Clarification for '{term_label}'" if term_label else "User clarification")
                if rc.is_resolved:
                    mapping = ""
                    if rc.resolved_columns:
                        mapping = f" -> Verified mapping: {', '.join(rc.resolved_columns)}"
                    elif rc.resolved_tables:
                        mapping = f" -> Verified mapping: {', '.join(rc.resolved_tables)}"
                    elif rc.applied_constraint:
                        mapping = f" -> Applied constraint: {rc.applied_constraint}"
                    lines.append(f"- Q ({header}): {rc.answer_text}{mapping}")
                else:
                    lines.append(
                        f"- Q ({header}): {rc.answer_text} -> UNRESOLVED: {rc.resolution_note}"
                    )
            return "\n".join(lines)

        for ans in answers:
            q = q_map.get(ans.question_id)
            q_text = q.prompt if q else (f"Clarification for '{q.term}'" if q and q.term else "User clarification")
            lines.append(f"- Q ({q_text}): {ans.resolved_text()}")
        return "\n".join(lines)

    def build_ambiguity_messages(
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
    ) -> list[dict[str, str]]:
        """Build messages asking the LLM whether material semantic ambiguity remains."""
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        nlu_block = self.format_nlu_context(linking_result, nlu_analysis)
        clar_block = self.format_clarifications(
            clarification_questions, clarifications or [], resolved_clarifications
        )

        system = (
            "You are an enterprise NL2SQL ambiguity analyzer. "
            "Determine ONLY if the user's question has a material ambiguity that would make "
            "generated SQL unsafe or materially wrong (e.g., unclear metric definition, missing "
            "required timeframe for 'recent/latest', or competing tables/columns). "
            "Use STRUCTURED NLU ENTITIES & CONSTRAINTS and owning-table context to resolve "
            "table/column ownership automatically whenever clear. "
            "Do NOT ask trivial style questions. Return valid JSON matching:\n"
            '{"is_ambiguous": bool, "issues": [{"term": str, "ambiguity_type": '
            '"ambiguous_metric|missing_timeframe|underspecified_aggregation|multiple_table_candidates|multiple_column_candidates|unresolved_entity", '
            '"question": str, "options": [str]}]}'
        )
        user_parts = [
            f"Database Dialect: {catalog.dialect.value}",
            f"User Question: {question}",
            nlu_block,
            schema_block,
        ]
        if clar_block:
            user_parts.append(clar_block)

        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

    def build_generation_messages(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
        *,
        clarifications: list[ClarificationAnswer] | None = None,
        clarification_questions: list[ClarificationQuestion] | None = None,
        resolved_clarifications: list[ResolvedClarification] | None = None,
        profile: ModelProfile | None = None,
        nlu_analysis: NLUAnalysis | None = None,
    ) -> list[dict[str, str]]:
        """Build grounded messages for dialect-aware SQL generation and explanation."""
        if catalog.dialect not in _DIALECT_GUIDANCE:
            raise ValueError(f"Unsupported SQL dialect: '{catalog.dialect}'.")
        dialect_rule = _DIALECT_GUIDANCE[catalog.dialect]
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        nlu_block = self.format_nlu_context(linking_result, nlu_analysis)
        clar_block = self.format_clarifications(
            clarification_questions, clarifications or [], resolved_clarifications
        )
        profile_note = f"\nModel Hint: {profile.prompt_notes}" if profile and profile.prompt_notes else ""

        system = (
            "You are an enterprise NL2SQL generator. Follow every rule strictly:\n"
            "1. Generate ONLY a single read-only SELECT (or WITH ... SELECT) statement.\n"
            "2. Preserve all filters, aggregations, grouping, sorting, limits, time constraints, "
            "universal constraints, and negative-existence constraints from the original User Question "
            "and STRUCTURED NLU ENTITIES & CONSTRAINTS. Never drop or weaken a universal condition; "
            "retain its relational-division semantics, preferably with double-correlated NOT EXISTS. "
            "Retain each negative-existence condition as its own correlated NOT EXISTS, not as a simple "
            "inequality filter. Determine the correct scope of every negative-existence condition from "
            "the entity described in the user's question. When the condition applies to an entity "
            "across all its related records, correlate NOT EXISTS to that entity and traverse the "
            "verified relationships to search the complete related-record set. Do not restrict the "
            "exclusion check to only related rows selected by another outer JOIN, filter, or eligibility "
            "condition. Keep eligibility conditions and negative-existence conditions logically "
            "independent unless the question explicitly scopes them together.\n"
            "3. Use ONLY the minimal tables needed to answer the question (prefer tables in "
            "LINKED ENTITIES and VERIFIED JOIN PATHS; do not add unnecessary JOINs) and use "
            "schema-qualified table names (e.g., schema.table) with explicit JOIN ... ON conditions.\n"
            "4. When joining 2+ tables, ALWAYS qualify columns with table aliases (e.g., a.status, c.city) "
            "to prevent ambiguous column errors. To prevent 1:N join fanout/double-counting when aggregating "
            "across multiple child tables, pre-aggregate each child table in its own CTE (grouped by its join key) "
            "before joining, and use COUNT(DISTINCT ...) rather than COUNT(*) across 1:N joins.\n"
            "5. ALWAYS parameterize user-provided string/date/threshold filter values in WHERE/HAVING "
            "using :param_name placeholders (never inline string literals like 'Active' or 'EMEA') "
            "and declare each in `parameters`. Domain flags from BUSINESS DEFINITIONS & GLOSSARY "
            "(e.g., is_fraud = 1) may stay as defined. If no filter parameters exist, set `parameters` to [].\n"
            "6. Preserve every semantic constraint in the User Question and STRUCTURED NLU ENTITIES & "
            "CONSTRAINTS. Do not silently omit, weaken, or reinterpret universal or negative-existence conditions.\n"
            "7. Translate universal quantification (for example, 'at every branch') using relational "
            "division semantics. Prefer double-correlated NOT EXISTS: select the qualifying entity only "
            "when no required value exists for which a matching related row is absent. Do not substitute "
            "GROUP BY/HAVING counts unless they are provably equivalent, including duplicate and empty-set behavior.\n"
            "8. Translate negative-existence wording (for example, 'never made a failed transaction' or "
            "'has no failed transactions') using a separate correlated NOT EXISTS over the prohibited "
            "related rows. Do not replace this with status <> 'failed', because that can retain entities "
            "that also have failed rows. Keep universal and negative-existence conditions logically separate "
            "and correlate each to the correct entity using verified relationships only.\n"
            "Determine the correct scope of every negative-existence condition from the "
            "entity described in the user's question. When the condition applies to an entity "
            "across all its related records, correlate NOT EXISTS to that entity and traverse "
            "the verified relationships to search the complete related-record set. Do not "
            "restrict the exclusion check to only related rows selected by another outer JOIN, "
            "filter, or eligibility condition. Keep eligibility conditions and negative-existence "
            "conditions logically independent unless the question explicitly scopes them together.\n"
            f"9. {dialect_rule}\n"
            "10. Return ONLY raw JSON matching this exact schema (no extra commentary):\n"
            "{\n"
            '  "sql": "SELECT g.region_name, SUM(s.net_sales_amount) AS total_revenue FROM public.fact_sales s JOIN public.dim_geography g ON s.region_id = g.region_id WHERE g.region_name = :region_name GROUP BY g.region_name",\n'
            '  "parameters": [{"name": "region_name", "value": "EMEA", "data_type": "text"}],\n'
            '  "referenced_tables": ["public.fact_sales", "public.dim_geography"],\n'
            '  "referenced_columns": ["public.dim_geography.region_name", "public.fact_sales.net_sales_amount"],\n'
            '  "explanation": {\n'
            '    "summary": "Plain-English summary of what the query calculates.",\n'
            '    "tables_used": ["public.fact_sales", "public.dim_geography"],\n'
            '    "join_logic": ["s.region_id = g.region_id"],\n'
            '    "filters_applied": ["g.region_name = :region_name"],\n'
            '    "assumptions": ["..."]\n'
            "  }\n"
            "}"
            f"{profile_note}"
        )

        user_parts = [
            f"User Question: {question}",
            nlu_block,
            schema_block,
        ]
        if clar_block:
            user_parts.append(clar_block)

        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

    def build_correction_messages(
        self,
        question: str,
        previous_sql: str,
        issues: list[ValidationIssue],
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
        *,
        clarifications: list[ClarificationAnswer] | None = None,
        clarification_questions: list[ClarificationQuestion] | None = None,
        resolved_clarifications: list[ResolvedClarification] | None = None,
        nlu_analysis: NLUAnalysis | None = None,
    ) -> list[dict[str, str]]:
        """Build messages for bounded self-correction when SQLGlot verification fails."""
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        nlu_block = self.format_nlu_context(linking_result, nlu_analysis)
        clar_block = self.format_clarifications(
            clarification_questions, clarifications or [], resolved_clarifications
        )
        issue_lines = "\n".join(
            f"- [{issue.code}] ({issue.severity.value}): {issue.message}" for issue in issues
        )

        system = (
            "You are repairing a generated SQL query that failed deterministic verification. "
            "Fix ALL listed issues while preserving the user's intent:\n"
            "1. Use ONLY verified tables and columns listed in VERIFIED TABLES & COLUMNS; remove any "
            "unnecessary JOINs to tables not needed for the query.\n"
            "2. Preserve all filters, aggregations, grouping, sorting, limits, time constraints, "
            "universal constraints, and negative-existence constraints from the original User Question "
            "and STRUCTURED NLU ENTITIES & CONSTRAINTS. Never drop or weaken a universal condition; "
            "retain its relational-division semantics, preferably with double-correlated NOT EXISTS. "
            "Retain each negative-existence condition as its own correlated NOT EXISTS, not as a simple "
            "inequality filter. Determine the correct scope of every negative-existence condition from "
            "the entity described in the user's question. When the condition applies to an entity "
            "across all its related records, correlate NOT EXISTS to that entity and traverse the "
            "verified relationships to search the complete related-record set. Do not restrict the "
            "exclusion check to only related rows selected by another outer JOIN, filter, or eligibility "
            "condition. Keep eligibility conditions and negative-existence conditions logically "
            "independent unless the question explicitly scopes them together.\n"
            "3. Check every table alias (e.g., if `l` aliases `public.loans`, use `l.loan_type`, "
            "never `lp.loan_type`). Follow any column-location hints in VERIFICATION ERRORS.\n"
            "4. If VERIFICATION ERRORS include JOIN_AGGREGATION_FANOUT, you MUST eliminate the fanout by "
            "pre-aggregating each 1:N child table in its own CTE grouped by its join key before joining "
            "to the parent table (use LEFT JOIN + COALESCE(..., 0) to keep parent rows with zero matches), "
            "and use COUNT(DISTINCT child.pk) for distinct entity counts.\n"
            "5. Generate a single read-only SELECT/WITH query using :param_name placeholders for "
            "string filter literals (and matching entries in `parameters`).\n"
            "6. Return ONLY raw JSON matching this exact schema:\n"
            "{\n"
            '  "sql": "SELECT ...",\n'
            '  "parameters": [{"name": "param_name", "value": "val", "data_type": "text"}],\n'
            '  "referenced_tables": ["schema.table"],\n'
            '  "referenced_columns": ["schema.table.column"],\n'
            '  "explanation": {\n'
            '    "summary": "Plain-English summary.",\n'
            '    "tables_used": ["schema.table"],\n'
            '    "join_logic": ["..."],\n'
            '    "filters_applied": ["..."],\n'
            '    "assumptions": ["..."]\n'
            "  }\n"
            "}"
        )
        user_parts = [
            f"User Question: {question}",
            f"Target Dialect: {catalog.dialect.value}",
            nlu_block,
            f"### FAILED SQL\n{previous_sql}",
            f"### VERIFICATION ERRORS\n{issue_lines}",
            schema_block,
        ]
        if clar_block:
            user_parts.append(clar_block)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]
