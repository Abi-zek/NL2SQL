"""Automated semantic layer profiler, LLM bootstrapper, and Postgres sync."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any
from pydantic import BaseModel, Field

from nl2sql.contracts.upstream import ForeignKeyRelation, MetadataCatalog
from nl2sql.providers.base import ChatMessage, EmbeddingProvider, LLMProvider
from nl2sql.semantic.spec import (
    SemanticColumnSpec,
    SemanticMetricSpec,
    SemanticRole,
    SemanticSpec,
    SemanticTableSpec,
)

_AUDIT_COL_PREFIXES = ("edw_", "lchg_", "rcre_")
_AUDIT_COL_NAMES = {"hashkey", "ts_cnt", "del_flg", "entity_cre_flg", "tmdate"}
_MEASURE_HINTS = (
    "amount", "amt", "balance", "bal", "income", "salary", "limit", "lim",
    "rate", "pct", "percent", "score", "fee", "charge", "principal", "interest",
    "int", "outstanding", "disbursed", "sanction", "value", "val", "exposure",
)
_DATE_HINTS = ("date", "_dt", "time", "_ts", "year", "month")
_FLAG_HINTS = ("flag", "_flg", "is_", "has_", "status")


class _LLMTableSemantics(BaseModel):
    business_name: str
    business_description: str
    domain: str = "banking"
    synonyms: list[str] = Field(default_factory=list)
    columns: list[SemanticColumnSpec] = Field(default_factory=list)
    suggested_metrics: list[SemanticMetricSpec] = Field(default_factory=list)


def _humanize(name: str) -> str:
    return name.replace("_", " ").strip().title()


def _infer_role(col_name: str, data_type: str, is_pk: bool, is_fk: bool) -> SemanticRole:
    low = col_name.lower()
    dtype = data_type.lower()
    if low in _AUDIT_COL_NAMES or low.startswith(_AUDIT_COL_PREFIXES):
        return "AUDIT"
    if low.endswith("_sk"):
        return "SURROGATE_KEY"
    if is_pk:
        return "BUSINESS_KEY"
    if is_fk or low.endswith("_id") or low in {"acid", "sol_id", "cif_id", "cust_id"}:
        return "IDENTIFIER"
    if any(h in low for h in _FLAG_HINTS) or dtype in {"bool", "boolean"}:
        return "FLAG"
    if any(h in low for h in _DATE_HINTS) or any(t in dtype for t in ("date", "time")):
        return "DATE"
    if any(h in low for h in _MEASURE_HINTS) and any(
        t in dtype for t in ("int", "num", "dec", "float", "double", "real")
    ):
        return "MEASURE"
    return "DIMENSION"


def _profile_column_samples(target_dsn: str, schema_name: str, table_name: str, columns: list[str]) -> dict[str, list[str]]:
    """Fetch up to 6 distinct non-null sample values for low-cardinality text/flag columns."""
    import psycopg

    samples: dict[str, list[str]] = {}
    if not columns:
        return samples
    with psycopg.connect(target_dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            for col in columns:
                try:
                    cur.execute(
                        f'SELECT DISTINCT "{col}"::text FROM "{schema_name}"."{table_name}" '
                        f'WHERE "{col}" IS NOT NULL LIMIT 7;'
                    )
                    vals = [r[0] for r in cur.fetchall() if r[0] is not None and len(r[0]) <= 40]
                    if 0 < len(vals) <= 6:
                        samples[col] = vals
                except Exception:
                    conn.rollback()
    return samples


class SemanticBootstrapper:
    """Generates standardized SemanticSpec from a MetadataCatalog + optional DB profiling & LLM."""

    def __init__(self, llm_provider: LLMProvider | None = None) -> None:
        self._llm = llm_provider

    def bootstrap(
        self,
        catalog: MetadataCatalog,
        *,
        target_dsn: str | None = None,
        owner: str = "auto-bootstrapper",
        approval_status: str = "DRAFT",
        use_llm: bool = False,
    ) -> SemanticSpec:
        table_specs: list[SemanticTableSpec] = []
        metric_specs: list[SemanticMetricSpec] = []

        for tbl in catalog.tables:
            sample_candidates = [
                c.name
                for c in tbl.columns
                if not c.name.lower().startswith(_AUDIT_COL_PREFIXES)
                and c.name.lower() not in _AUDIT_COL_NAMES
                and (
                    "char" in c.data_type.lower()
                    or "text" in c.data_type.lower()
                    or any(h in c.name.lower() for h in _FLAG_HINTS)
                )
            ][:20]
            samples_by_col = (
                _profile_column_samples(target_dsn, tbl.schema_name, tbl.table_name, sample_candidates)
                if target_dsn
                else {}
            )

            col_specs: list[SemanticColumnSpec] = []
            for col in tbl.columns:
                role = _infer_role(col.name, col.data_type, col.is_primary_key, col.is_foreign_key)
                col_samples = samples_by_col.get(col.name, [])
                sample_note = f" Values include: {', '.join(col_samples[:4])}." if col_samples else ""
                bname = _humanize(col.name)
                if role == "AUDIT":
                    desc = f"Technical/audit column {col.name} on {tbl.qualified_name}."
                elif role == "SURROGATE_KEY":
                    desc = f"Surrogate join key {col.name} on {tbl.qualified_name}."
                elif role == "FLAG":
                    desc = f"Status/flag indicator {bname} on {tbl.qualified_name}.{sample_note}"
                elif role == "MEASURE":
                    desc = f"Numeric measure {bname} ({col.data_type}) on {tbl.qualified_name}."
                else:
                    desc = f"{bname} ({col.data_type}) on {tbl.qualified_name}.{sample_note}"

                col_specs.append(
                    SemanticColumnSpec(
                        column_name=col.name,
                        business_name=bname,
                        business_description=desc.strip(),
                        semantic_role=role,
                        synonyms=[col.name.replace("_", " ").lower()],
                        sample_values=col_samples,
                    )
                )

            t_spec = SemanticTableSpec(
                schema_name=tbl.schema_name,
                table_name=tbl.table_name,
                business_name=_humanize(tbl.table_name),
                business_description=tbl.description or f"Data table {tbl.qualified_name}.",
                domain="banking",
                synonyms=[tbl.table_name.replace("_", " ").lower()],
                columns=col_specs,
            )

            if use_llm and self._llm is not None:
                enriched, extra_metrics = self._enrich_table_with_llm(t_spec, col_specs)
                t_spec = enriched
                metric_specs.extend(extra_metrics)

            table_specs.append(t_spec)

        return SemanticSpec(
            connection_id=catalog.connection_id,
            owner=owner,
            approval_status="APPROVED" if approval_status == "APPROVED" else "DRAFT",
            tables=table_specs,
            metrics=metric_specs,
        )

    def _enrich_table_with_llm(
        self,
        t_spec: SemanticTableSpec,
        base_cols: list[SemanticColumnSpec],
    ) -> tuple[SemanticTableSpec, list[SemanticMetricSpec]]:
        non_audit = [c for c in base_cols if c.semantic_role != "AUDIT"]
        col_lines = "\n".join(
            f"- {c.column_name} (role={c.semantic_role}, samples={c.sample_values[:4]})"
            for c in non_audit[:60]
        )
        prompt = (
            f"Table: {t_spec.schema_name}.{t_spec.table_name}\n"
            f"Current Description: {t_spec.business_description}\n"
            f"Columns:\n{col_lines}\n\n"
            "Generate concise, accurate banking/enterprise business definitions, synonyms (natural "
            "language phrases users actually ask), and up to 2 KPI metrics for this table."
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an enterprise data steward creating semantic layer definitions for NL2SQL. "
                    "Return ONLY raw JSON matching this exact top-level schema (no wrapper object):\n"
                    "{\n"
                    '  "business_name": "Customer Accounts",\n'
                    '  "business_description": "One concise sentence describing the table.",\n'
                    '  "domain": "banking",\n'
                    '  "synonyms": ["accounts", "bank accounts"],\n'
                    '  "columns": [\n'
                    '    {"column_name": "col", "business_name": "Col Name", "business_description": "Concise meaning.", "semantic_role": "DIMENSION", "synonyms": ["syn1"], "sample_values": []}\n'
                    "  ],\n"
                    '  "suggested_metrics": [\n'
                    '    {"metric_name": "Total X", "description": "Sum of X", "calculation_formula": "SUM(table.col)", "unit": "currency", "synonyms": ["x total"], "base_schema": "' + t_spec.schema_name + '", "base_table": "' + t_spec.table_name + '"}\n'
                    "  ]\n"
                    "}\n"
                    "Allowed semantic_role values: IDENTIFIER, SURROGATE_KEY, BUSINESS_KEY, DIMENSION, MEASURE, DATE, FLAG, AUDIT."
                ),
            },
            {"role": "user", "content": prompt},
        ]
        try:
            res, _ = self._llm.generate_structured([ChatMessage(**m) for m in messages], _LLMTableSemantics)  # type: ignore[union-attr]
            by_name = {c.column_name.lower(): c for c in res.columns}
            merged_cols: list[SemanticColumnSpec] = []
            for base in base_cols:
                llm_col = by_name.get(base.column_name.lower())
                if llm_col is not None:
                    merged_cols.append(
                        base.model_copy(
                            update={
                                "business_name": llm_col.business_name or base.business_name,
                                "business_description": llm_col.business_description or base.business_description,
                                "semantic_role": llm_col.semantic_role or base.semantic_role,
                                "synonyms": list(dict.fromkeys([*base.synonyms, *llm_col.synonyms])),
                            }
                        )
                    )
                else:
                    merged_cols.append(base)
            return (
                t_spec.model_copy(
                    update={
                        "business_name": res.business_name or t_spec.business_name,
                        "business_description": res.business_description or t_spec.business_description,
                        "domain": res.domain or t_spec.domain,
                        "synonyms": list(dict.fromkeys([*t_spec.synonyms, *res.synonyms])),
                        "columns": merged_cols,
                    }
                ),
                res.suggested_metrics,
            )
        except Exception as exc:
            print(f"[warn] LLM enrichment failed for {t_spec.schema_name}.{t_spec.table_name}: {exc}")
            return t_spec, []


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def apply_spec_to_postgres(
    spec: SemanticSpec,
    *,
    catalog_dsn: str,
    semantic_dsn: str,
    embedding_provider: EmbeddingProvider | None = None,
) -> dict[str, int]:
    """Idempotently apply a SemanticSpec to *_semantic Postgres DB (and update embeddings)."""
    import psycopg

    now = datetime.now(timezone.utc)
    status = spec.approval_status
    counts = {"tables": 0, "columns": 0, "terms": 0, "metrics": 0, "joins": 0, "embeddings": 0}

    with psycopg.connect(catalog_dsn) as cat_conn:
        with cat_conn.cursor() as cur:
            cur.execute(
                """
                SELECT ct.id, cs.schema_name, ct.table_name
                FROM catalog_tables ct
                JOIN catalog_schemas cs ON cs.id = ct.schema_id
                WHERE ct.is_active = TRUE;
                """
            )
            table_id_by_name = {f"{r[1]}.{r[2]}".lower(): int(r[0]) for r in cur.fetchall()}
            cur.execute(
                """
                SELECT cc.id, cs.schema_name, ct.table_name, cc.column_name
                FROM catalog_columns cc
                JOIN catalog_tables ct ON ct.id = cc.table_id
                JOIN catalog_schemas cs ON cs.id = ct.schema_id
                WHERE cc.is_active = TRUE;
                """
            )
            col_id_by_name = {f"{r[1]}.{r[2]}.{r[3]}".lower(): int(r[0]) for r in cur.fetchall()}

    embed_queue: list[tuple[str, int, int, int | None, int | None, str]] = []

    with psycopg.connect(semantic_dsn) as sem_conn:
        with sem_conn.cursor() as cur:
            for tbl in spec.tables:
                tkey = f"{tbl.schema_name}.{tbl.table_name}".lower()
                tid = table_id_by_name.get(tkey)
                if tid is None:
                    continue
                cur.execute(
                    """
                    INSERT INTO semantic_table_metadata
                        (catalog_table_id, business_name, business_description, domain, synonyms, approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                    ON CONFLICT (catalog_table_id) DO UPDATE SET
                        business_name = EXCLUDED.business_name,
                        business_description = EXCLUDED.business_description,
                        domain = EXCLUDED.domain,
                        synonyms = EXCLUDED.synonyms,
                        approval_status = EXCLUDED.approval_status,
                        owner = EXCLUDED.owner,
                        version = semantic_table_metadata.version + 1,
                        updated_at = EXCLUDED.updated_at
                    RETURNING id, version;
                    """,
                    (tid, tbl.business_name, tbl.business_description, tbl.domain, tbl.synonyms, status, spec.owner, now, now),
                )
                sem_tid, ver = cur.fetchone()
                counts["tables"] += 1
                embed_queue.append((
                    "TABLE", int(sem_tid), int(ver), tid, None,
                    f"{tbl.business_name}. {tbl.business_description} Synonyms: {', '.join(tbl.synonyms)}",
                ))

                for col in tbl.columns:
                    ckey = f"{tkey}.{col.column_name}".lower()
                    cid = col_id_by_name.get(ckey)
                    if cid is None:
                        continue
                    cur.execute(
                        """
                        INSERT INTO semantic_column_metadata
                            (catalog_column_id, business_name, business_description, semantic_role, synonyms, approval_status, owner, version, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                        ON CONFLICT (catalog_column_id) DO UPDATE SET
                            business_name = EXCLUDED.business_name,
                            business_description = EXCLUDED.business_description,
                            semantic_role = EXCLUDED.semantic_role,
                            synonyms = EXCLUDED.synonyms,
                            approval_status = EXCLUDED.approval_status,
                            owner = EXCLUDED.owner,
                            version = semantic_column_metadata.version + 1,
                            updated_at = EXCLUDED.updated_at
                        RETURNING id, version;
                        """,
                        (cid, col.business_name, col.business_description, col.semantic_role, col.synonyms, status, spec.owner, now, now),
                    )
                    sem_cid, cver = cur.fetchone()
                    counts["columns"] += 1
                    if col.semantic_role != "AUDIT":
                        embed_queue.append((
                            "COLUMN", int(sem_cid), int(cver), tid, cid,
                            f"{tbl.business_name} - {col.business_name} ({col.semantic_role}). {col.business_description} Synonyms: {', '.join(col.synonyms)}",
                        ))

            for term in spec.terms:
                tid = table_id_by_name.get(f"{term.schema_name or 'public'}.{term.table_name}".lower()) if term.table_name else None
                cid = col_id_by_name.get(f"{term.schema_name or 'public'}.{term.table_name}.{term.column_name}".lower()) if (term.table_name and term.column_name) else None
                cur.execute(
                    """
                    INSERT INTO semantic_terms
                        (term_name, definition, synonyms, catalog_table_id, catalog_column_id, approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                    ON CONFLICT (term_name) DO UPDATE SET
                        definition = EXCLUDED.definition,
                        synonyms = EXCLUDED.synonyms,
                        catalog_table_id = EXCLUDED.catalog_table_id,
                        catalog_column_id = EXCLUDED.catalog_column_id,
                        approval_status = EXCLUDED.approval_status,
                        owner = EXCLUDED.owner,
                        version = semantic_terms.version + 1,
                        updated_at = EXCLUDED.updated_at
                    RETURNING id, version;
                    """,
                    (term.term_name, term.definition, term.synonyms, tid, cid, status, spec.owner, now, now),
                )
                sem_id, ver = cur.fetchone()
                counts["terms"] += 1
                embed_queue.append((
                    "TERM", int(sem_id), int(ver), tid, cid,
                    f"{term.term_name}: {term.definition} Synonyms: {', '.join(term.synonyms)}",
                ))

            for metric in spec.metrics:
                tid = table_id_by_name.get(f"{metric.base_schema}.{metric.base_table}".lower())
                if tid is None:
                    continue
                cur.execute(
                    """
                    INSERT INTO semantic_metrics
                        (metric_name, description, calculation_formula, unit, synonyms, base_table_id, approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                    ON CONFLICT (metric_name) DO UPDATE SET
                        description = EXCLUDED.description,
                        calculation_formula = EXCLUDED.calculation_formula,
                        unit = EXCLUDED.unit,
                        synonyms = EXCLUDED.synonyms,
                        base_table_id = EXCLUDED.base_table_id,
                        approval_status = EXCLUDED.approval_status,
                        owner = EXCLUDED.owner,
                        version = semantic_metrics.version + 1,
                        updated_at = EXCLUDED.updated_at
                    RETURNING id, version;
                    """,
                    (metric.metric_name, metric.description, metric.calculation_formula, metric.unit, metric.synonyms, tid, status, spec.owner, now, now),
                )
                sem_id, ver = cur.fetchone()
                counts["metrics"] += 1
                embed_queue.append((
                    "METRIC", int(sem_id), int(ver), tid, None,
                    f"{metric.metric_name}: {metric.description} Formula: {metric.calculation_formula} Synonyms: {', '.join(metric.synonyms)}",
                ))

            if embedding_provider is not None and embed_queue:
                vectors = embedding_provider.embed_documents([item[5] for item in embed_queue])
                for (etype, eid, ver, tid, cid, text), vec in zip(embed_queue, vectors, strict=True):
                    cur.execute(
                        """
                        INSERT INTO semantic_embeddings
                            (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id, content_text, embedding, model_name, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s, %s)
                        ON CONFLICT (entity_type, entity_id) DO UPDATE SET
                            entity_version = EXCLUDED.entity_version,
                            catalog_table_id = EXCLUDED.catalog_table_id,
                            catalog_column_id = EXCLUDED.catalog_column_id,
                            content_text = EXCLUDED.content_text,
                            embedding = EXCLUDED.embedding,
                            model_name = EXCLUDED.model_name,
                            updated_at = EXCLUDED.updated_at;
                        """,
                        (etype, eid, ver, tid, cid, text, _vector_literal(vec), embedding_provider.model_id, now),
                    )
                    counts["embeddings"] += 1

        sem_conn.commit()
    return counts


def enrich_catalog_from_postgres(
    catalog: MetadataCatalog,
    *,
    catalog_dsn: str,
    semantic_dsn: str,
) -> MetadataCatalog:
    """Overlay APPROVED semantic table/column descriptions & synonyms onto MetadataCatalog."""
    import psycopg

    with psycopg.connect(catalog_dsn) as cat_conn:
        with cat_conn.cursor() as cur:
            cur.execute(
                """
                SELECT ct.id, cs.schema_name, ct.table_name
                FROM catalog_tables ct
                JOIN catalog_schemas cs ON cs.id = ct.schema_id
                WHERE ct.is_active = TRUE;
                """
            )
            tbl_by_id = {int(r[0]): f"{r[1]}.{r[2]}".lower() for r in cur.fetchall()}
            cur.execute(
                """
                SELECT cc.id, cs.schema_name, ct.table_name, cc.column_name
                FROM catalog_columns cc
                JOIN catalog_tables ct ON ct.id = cc.table_id
                JOIN catalog_schemas cs ON cs.id = ct.schema_id
                WHERE cc.is_active = TRUE;
                """
            )
            col_by_id = {int(r[0]): (f"{r[1]}.{r[2]}".lower(), r[3].lower()) for r in cur.fetchall()}

    tbl_sem: dict[str, tuple[str, str, list[str]]] = {}
    col_sem: dict[tuple[str, str], tuple[str, str, list[str]]] = {}
    extra_fks: list[ForeignKeyRelation] = []

    with psycopg.connect(semantic_dsn) as sem_conn:
        with sem_conn.cursor() as cur:
            cur.execute(
                """
                SELECT catalog_table_id, business_name, business_description, synonyms
                FROM semantic_table_metadata
                WHERE approval_status = 'APPROVED';
                """
            )
            for tid, bname, bdesc, syns in cur.fetchall():
                tkey = tbl_by_id.get(int(tid))
                if tkey:
                    tbl_sem[tkey] = (bname or "", bdesc or "", list(syns or []))

            cur.execute(
                """
                SELECT catalog_column_id, business_name, business_description, synonyms
                FROM semantic_column_metadata
                WHERE approval_status = 'APPROVED';
                """
            )
            for cid, bname, bdesc, syns in cur.fetchall():
                ckey = col_by_id.get(int(cid))
                if ckey:
                    col_sem[ckey] = (bname or "", bdesc or "", list(syns or []))

            cur.execute(
                """
                SELECT join_name, source_table_id, target_table_id, source_column_ids, target_column_ids
                FROM semantic_approved_joins
                WHERE approval_status = 'APPROVED';
                """
            )
            for jname, stid, ttids, scids, tcids in cur.fetchall():
                s_qname = tbl_by_id.get(int(stid))
                t_qname = tbl_by_id.get(int(ttids))
                if not s_qname or not t_qname:
                    continue
                s_schema, s_tbl = s_qname.split(".", 1)
                t_schema, t_tbl = t_qname.split(".", 1)
                for scid, tcid in zip(scids or [], tcids or [], strict=False):
                    sc_info = col_by_id.get(int(scid))
                    tc_info = col_by_id.get(int(tcid))
                    if sc_info and tc_info:
                        extra_fks.append(
                            ForeignKeyRelation(
                                from_schema=s_schema,
                                from_table=s_tbl,
                                from_column=sc_info[1],
                                to_schema=t_schema,
                                to_table=t_tbl,
                                to_column=tc_info[1],
                                constraint_name=jname or "",
                            )
                        )

    updated_tables = []
    for tbl in catalog.tables:
        tkey = tbl.qualified_name.lower()
        t_info = tbl_sem.get(tkey)
        new_cols = []
        for col in tbl.columns:
            c_info = col_sem.get((tkey, col.name.lower()))
            if c_info:
                bname, bdesc, syns = c_info
                desc = f"{bname}: {bdesc}".strip(": ") if bname and bname.lower() not in bdesc.lower() else (bdesc or col.description)
                merged_syns = list(dict.fromkeys([*col.synonyms, *syns]))
                new_cols.append(col.model_copy(update={"description": desc, "synonyms": merged_syns}))
            else:
                new_cols.append(col)
        if t_info:
            bname, bdesc, syns = t_info
            desc = f"{bname} — {bdesc}".strip(" —") if bname and bname.lower() not in bdesc.lower() else (bdesc or tbl.description)
            merged_syns = list(dict.fromkeys([*tbl.synonyms, *syns]))
            updated_tables.append(tbl.model_copy(update={"description": desc, "synonyms": merged_syns, "columns": new_cols}))
        else:
            updated_tables.append(tbl.model_copy(update={"columns": new_cols}))

    existing_fk_keys = {
        (f.from_schema.lower(), f.from_table.lower(), f.from_column.lower(), f.to_schema.lower(), f.to_table.lower(), f.to_column.lower())
        for f in catalog.foreign_keys
    }
    merged_fks = list(catalog.foreign_keys)
    for fk in extra_fks:
        k = (fk.from_schema.lower(), fk.from_table.lower(), fk.from_column.lower(), fk.to_schema.lower(), fk.to_table.lower(), fk.to_column.lower())
        if k not in existing_fk_keys:
            existing_fk_keys.add(k)
            merged_fks.append(fk)

    return catalog.model_copy(update={"tables": updated_tables, "foreign_keys": merged_fks})
