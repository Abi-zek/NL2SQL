"""Model-agnostic prompt builder grounded in verified metadata and KG context."""

from __future__ import annotations

from nl2sql.config import ModelProfile
from nl2sql.contracts.pipeline import (
    ChunkType,
    ClarificationAnswer,
    ClarificationQuestion,
    RetrievedContext,
    ValidationIssue,
)
from nl2sql.contracts.upstream import Dialect, MetadataCatalog, SchemaLinkingResult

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
            joined_tables = "\n\n".join(tables)
            if len(joined_tables) > 12000 and len(tables) > 3:
                # Keep top-ranked tables within LLM payload/context budget
                kept: list[str] = []
                total_len = 0
                for t_text in tables:
                    if kept and total_len + len(t_text) > 12000:
                        break
                    kept.append(t_text)
                    total_len += len(t_text)
                joined_tables = "\n\n".join(kept)
            sections.append("### VERIFIED TABLES & COLUMNS\n" + joined_tables)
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
                + f" ({c.object_type}, confidence={c.confidence:.2f}, source={c.source})"
                for c in linking_result.linked_candidates
            ]
            sections.append("### LINKED ENTITIES\n" + "\n".join(linked_lines))

        if examples:
            sections.append("### SIMILAR VERIFIED EXAMPLES\n" + "\n\n".join(examples))

        return "\n\n".join(sections)

    @staticmethod
    def format_clarifications(
        questions: list[ClarificationQuestion] | None,
        answers: list[ClarificationAnswer],
    ) -> str:
        """Render user clarification Q&A pairs for downstream prompting."""
        if not answers:
            return ""
        q_map = {q.question_id: q.prompt for q in (questions or [])}
        lines = ["### USER CLARIFICATIONS"]
        for ans in answers:
            q_text = q_map.get(ans.question_id, ans.question_id)
            lines.append(f"- Q ({q_text}): {ans.resolved_text()}")
        return "\n".join(lines)

    def build_ambiguity_messages(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        retrieved: RetrievedContext,
        clarifications: list[ClarificationAnswer] | None = None,
    ) -> list[dict[str, str]]:
        """Build messages asking the LLM whether material semantic ambiguity remains."""
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        clar_block = self.format_clarifications(None, clarifications or [])

        system = (
            "You are an enterprise NL2SQL ambiguity analyzer. "
            "Determine ONLY if the user's question has a material ambiguity that would make "
            "generated SQL unsafe or materially wrong (e.g., unclear metric definition, missing "
            "required timeframe for 'recent/latest', or competing tables/columns). "
            "Do NOT ask trivial style questions. Return valid JSON matching:\n"
            '{"is_ambiguous": bool, "issues": [{"term": str, "ambiguity_type": '
            '"ambiguous_metric|missing_timeframe|underspecified_aggregation|multiple_table_candidates|multiple_column_candidates|unresolved_entity", '
            '"question": str, "options": [str]}]}'
        )
        user_parts = [
            f"Database Dialect: {catalog.dialect.value}",
            f"User Question: {question}",
            f"Detected Intent: {linking_result.intent.value}",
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
        profile: ModelProfile | None = None,
    ) -> list[dict[str, str]]:
        """Build grounded messages for dialect-aware SQL generation and explanation."""
        dialect_rule = _DIALECT_GUIDANCE.get(
            catalog.dialect,
            f"Target Dialect: {catalog.dialect.value}. Use named parameter placeholders like :param_name.",
        )
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        clar_block = self.format_clarifications(clarification_questions, clarifications or [])
        profile_note = f"\nModel Hint: {profile.prompt_notes}" if profile and profile.prompt_notes else ""

        system = (
            "You are an enterprise NL2SQL generator. Follow every rule strictly:\n"
            "1. Generate ONLY a single read-only SELECT (or WITH ... SELECT) statement.\n"
            "2. Never invent tables, columns, or relationships. Only reference tables listed as "
            "'Table:' entries in VERIFIED TABLES & COLUMNS or bridge tables referenced in VERIFIED "
            "JOIN PATHS.\n"
            "3. Use ONLY the minimal tables needed to answer the question (prefer tables in "
            "LINKED ENTITIES and VERIFIED JOIN PATHS; do not add unnecessary JOINs) and use "
            "schema-qualified table names (e.g., schema.table) with explicit JOIN ... ON conditions.\n"
            "3b. Always follow the COMPLETE join path to the entity requested by the user and GROUP BY "
            "that requested entity (e.g., for 'customers with the highest number of fraudulent "
            "transactions', traverse card_transactions -> cards -> customers and GROUP BY customer_id, "
            "name — never stop at an intermediate key like card_id).\n"
            "4. When joining 2+ tables, ALWAYS qualify columns with table aliases (e.g., a.status, c.city) "
            "to prevent ambiguous column errors.\n"
            "4b. AVOID JOIN FANOUT (row multiplication): never compute SUM() or AVG() on a column from a "
            "parent (one-side) table in the same SELECT that joins a 1-to-many child table (e.g., joining "
            "loans to loan_payments and doing SUM(l.loan_amount)). Instead, pre-aggregate the parent and "
            "child measures separately in CTEs (WITH loan_totals AS (...), payment_totals AS (...)) at the "
            "target grain (e.g., customer_id), then join the CTEs together.\n"
            "5. For simple single-table retrieval queries asking for all records/details without "
            "specific column names or aggregations (e.g., 'show all branches', 'list loans'), "
            "use `SELECT *` (or `SELECT t.*` when aliased) instead of listing every column.\n"
            "6. ALWAYS parameterize user-provided string/date/threshold filter values in WHERE/HAVING "
            "using :param_name placeholders (never inline string literals like 'Active' or 'EMEA') "
            "and declare each in `parameters`. Domain flags from BUSINESS DEFINITIONS & GLOSSARY "
            "(e.g., is_fraud = 1) may stay as defined. If no filter parameters exist, set `parameters` to [].\n"
            f"7. {dialect_rule}\n"
            "8. Return ONLY raw JSON matching this exact schema (no extra commentary):\n"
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
            f"Detected Intent: {linking_result.intent.value}",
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
    ) -> list[dict[str, str]]:
        """Build messages for bounded self-correction when SQLGlot verification fails."""
        schema_block = self.format_schema_context(catalog, linking_result, retrieved)
        issue_lines = "\n".join(
            f"- [{issue.code}] ({issue.severity.value}): {issue.message}" for issue in issues
        )

        system = (
            "You are repairing a generated SQL query that failed deterministic verification. "
            "Fix ALL listed issues while preserving the user's intent:\n"
            "1. Use ONLY verified tables and columns listed in VERIFIED TABLES & COLUMNS; remove any "
            "unnecessary JOINs to tables not needed for the query.\n"
            "2. Check every table alias (e.g., if `l` aliases `public.loans`, use `l.loan_type`, "
            "never `lp.loan_type`). Follow any column-location hints in VERIFICATION ERRORS.\n"
            "3. Generate a single read-only SELECT/WITH query using :param_name placeholders for "
            "string filter literals (and matching entries in `parameters`).\n"
            "4. Return ONLY raw JSON matching this exact schema:\n"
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
        user = (
            f"User Question: {question}\n"
            f"Target Dialect: {catalog.dialect.value}\n\n"
            f"### FAILED SQL\n{previous_sql}\n\n"
            f"### VERIFICATION ERRORS\n{issue_lines}\n\n"
            f"{schema_block}"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
