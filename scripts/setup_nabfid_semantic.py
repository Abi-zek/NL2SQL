"""Populate nabfid_catalog and nabfid_semantic from NaBFID (dwh schema) and nabfid_semantic_layer.json."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[1]
SEMANTIC_JSON_PATH = ROOT / "data" / "nabfid_semantic_layer.json"

PG_USER = "postgres"
PG_PASS = "postgres"
PG_HOST = "localhost"
PG_PORT = 5432

EMBEDDING_URL = "http://localhost:8001/embed/passage"

_JDBC_TYPE_MAP = {
    "integer": (4, "int4"),
    "bigint": (-5, "int8"),
    "smallint": (5, "int2"),
    "numeric": (2, "numeric"),
    "decimal": (3, "numeric"),
    "real": (7, "float4"),
    "double precision": (8, "float8"),
    "character varying": (12, "varchar"),
    "character": (1, "bpchar"),
    "text": (12, "text"),
    "boolean": (-7, "bool"),
    "date": (91, "date"),
    "timestamp without time zone": (93, "timestamp"),
    "timestamp with time zone": (93, "timestamptz"),
}


def dsn(dbname: str) -> str:
    return f"postgresql://{PG_USER}:{PG_PASS}@{PG_HOST}:{PG_PORT}/{dbname}"


def embed_passage(client: httpx.Client, text: str) -> tuple[str, list[float]]:
    resp = client.post(EMBEDDING_URL, json={"text": text}, timeout=15.0)
    resp.raise_for_status()
    data = resp.json()
    return str(data["model"]), list(data["embedding"])


def vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.8f}" for x in vec) + "]"


def split_table(qname: str) -> tuple[str, str]:
    if "." in qname:
        s, t = qname.split(".", 1)
        return s.strip(), t.strip()
    return "dwh", qname.strip()


def humanize(name: str) -> str:
    return name.replace("_", " ").strip().title()


def main() -> int:
    spec = json.loads(SEMANTIC_JSON_PATH.read_text(encoding="utf-8"))
    rules: list[str] = spec.get("rules", [])
    tables_spec: list[dict] = spec.get("tables", [])
    rels_spec: list[dict] = spec.get("relationships", [])

    table_meta_by_name: dict[str, dict] = {}
    for t in tables_spec:
        s, tbl = split_table(t["table"])
        table_meta_by_name[f"{s}.{tbl}".lower()] = t

    # 1. Introspect physical columns from NaBFID.dwh
    with psycopg.connect(dsn("NaBFID")) as src_conn:
        with src_conn.cursor() as cur:
            cur.execute("SELECT version();")
            pg_version_raw = cur.fetchone()[0]
            pg_version = pg_version_raw.split()[1] if pg_version_raw else "18.3"

            cur.execute(
                """
                SELECT table_schema, table_name, table_type
                FROM information_schema.tables
                WHERE table_schema = 'dwh'
                ORDER BY table_name;
                """
            )
            phys_tables = cur.fetchall()

            cur.execute(
                """
                SELECT
                    table_schema,
                    table_name,
                    column_name,
                    data_type,
                    udt_name,
                    character_maximum_length,
                    numeric_precision,
                    numeric_scale,
                    is_nullable,
                    column_default,
                    ordinal_position
                FROM information_schema.columns
                WHERE table_schema = 'dwh'
                ORDER BY table_name, ordinal_position;
                """
            )
            cols_by_table: dict[str, list[dict]] = {}
            for row in cur.fetchall():
                (
                    t_schema,
                    t_name,
                    c_name,
                    data_type,
                    udt_name,
                    char_max,
                    num_prec,
                    num_scale,
                    is_null,
                    col_def,
                    ord_pos,
                ) = row
                jdbc_code, type_name = _JDBC_TYPE_MAP.get(data_type.lower(), (12, udt_name or data_type))
                col_size = char_max if char_max is not None else (num_prec if num_prec is not None else 2147483647)
                dec_digits = num_scale if num_scale is not None else 0
                cols_by_table.setdefault(f"{t_schema}.{t_name}".lower(), []).append(
                    {
                        "name": c_name,
                        "dataType": jdbc_code,
                        "typeName": type_name,
                        "columnSize": col_size,
                        "decimalDigits": dec_digits,
                        "nullable": (is_null == "YES"),
                        "defaultValue": col_def,
                        "ordinalPosition": int(ord_pos),
                    }
                )

    # Build importedKeys / exportedKeys from relationships JSON
    imported_by_tbl: dict[str, list[dict]] = {}
    exported_by_tbl: dict[str, list[dict]] = {}
    for rel in rels_spec:
        fs, ft = split_table(rel["from_table"])
        ts, tt = split_table(rel["to_table"])
        on_col = rel["on"]
        cname = f"fk_{ft}_{tt}_{on_col}"
        fk_obj = {
            "constraintName": cname,
            "sourceSchema": fs,
            "sourceTable": ft,
            "sourceColumns": [on_col],
            "targetSchema": ts,
            "targetTable": tt,
            "targetColumns": [on_col],
            "updateRule": 3,
            "deleteRule": 3,
        }
        imported_by_tbl.setdefault(f"{fs}.{ft}".lower(), []).append(fk_obj)
        exported_by_tbl.setdefault(f"{ts}.{tt}".lower(), []).append(fk_obj)

    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    snapshot_tables = []
    for t_schema, t_name, t_type in phys_tables:
        qname = f"{t_schema}.{t_name}".lower()
        t_spec = table_meta_by_name.get(qname, {})
        bk = t_spec.get("business_key") or []
        sk = t_spec.get("surrogate_key")
        desc = t_spec.get("description") or ""
        remarks = desc
        if bk or sk:
            parts = [desc] if desc else []
            if sk:
                parts.append(f"Surrogate Key: {sk}")
            if bk:
                parts.append(f"Business Key (PK): ({', '.join(bk)})")
            remarks = " | ".join(parts)

        indexes = []
        if sk:
            indexes.append({"indexName": f"uk_{t_name}_{sk}", "unique": True, "columnNames": [sk]})
        if bk:
            indexes.append({"indexName": f"pk_{t_name}_bk", "unique": True, "columnNames": bk})

        snapshot_tables.append(
            {
                "catalog": None,
                "schema": t_schema,
                "name": t_name,
                "type": "VIEW" if "VIEW" in t_type.upper() else "TABLE",
                "remarks": remarks,
                "columns": cols_by_table.get(qname, []),
                "primaryKey": {"constraintName": f"pk_{t_name}", "columnNames": bk} if bk else None,
                "importedKeys": imported_by_tbl.get(qname, []),
                "exportedKeys": exported_by_tbl.get(qname, []),
                "indexes": indexes,
            }
        )

    metadata_json = {
        "databaseType": "postgresql",
        "catalog": "NaBFID",
        "databaseProductVersion": pg_version,
        "extractedAt": now_iso,
        "tables": snapshot_tables,
    }

    # 2. Populate nabfid_catalog
    now = datetime.now(timezone.utc)
    table_id_map: dict[str, int] = {}
    col_id_map: dict[tuple[str, str], int] = {}

    with psycopg.connect(dsn("nabfid_catalog")) as cat_conn:
        with cat_conn.cursor() as cur:
            # Clean any previous run in nabfid_catalog only
            cur.execute(
                """
                TRUNCATE TABLE
                    catalog_ingestion_history,
                    catalog_relationships,
                    catalog_foreign_keys,
                    catalog_primary_keys,
                    catalog_constraints,
                    catalog_indexes,
                    catalog_columns,
                    catalog_tables,
                    catalog_schemas,
                    catalog_databases,
                    metadata_snapshots
                RESTART IDENTITY CASCADE;
                """
            )

            cur.execute(
                """
                INSERT INTO metadata_snapshots (database_type, catalog_name, extracted_at, metadata_json)
                VALUES (%s, %s, %s, %s::jsonb)
                RETURNING id;
                """,
                ("postgresql", "NaBFID", now, json.dumps(metadata_json)),
            )
            snapshot_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO catalog_databases (database_type, catalog_name, product_name, product_version, last_snapshot_id, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id;
                """,
                ("postgresql", "NaBFID", "PostgreSQL", pg_version, snapshot_id, now),
            )
            db_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO catalog_schemas (database_id, schema_name, updated_at)
                VALUES (%s, %s, %s)
                RETURNING id;
                """,
                (db_id, "dwh", now),
            )
            schema_id = cur.fetchone()[0]

            col_count = 0
            fk_count = 0
            for tbl in snapshot_tables:
                cur.execute(
                    """
                    INSERT INTO catalog_tables (schema_id, table_name, table_type, remarks, is_active, updated_at)
                    VALUES (%s, %s, %s, %s, TRUE, %s)
                    RETURNING id;
                    """,
                    (schema_id, tbl["name"], tbl["type"], tbl["remarks"], now),
                )
                tid = cur.fetchone()[0]
                qname = f"{tbl['schema']}.{tbl['name']}".lower()
                table_id_map[qname] = tid

                for col in tbl["columns"]:
                    cur.execute(
                        """
                        INSERT INTO catalog_columns
                            (table_id, column_name, data_type, type_name, column_size, decimal_digits,
                             nullable, default_value, ordinal_position, is_active, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, %s)
                        RETURNING id;
                        """,
                        (
                            tid,
                            col["name"],
                            col["dataType"],
                            col["typeName"],
                            col["columnSize"],
                            col["decimalDigits"],
                            col["nullable"],
                            col["defaultValue"],
                            col["ordinalPosition"],
                            now,
                        ),
                    )
                    cid = cur.fetchone()[0]
                    col_id_map[(qname, col["name"].lower())] = cid
                    col_count += 1

                if tbl["primaryKey"]:
                    pk = tbl["primaryKey"]
                    for seq, cname in enumerate(pk["columnNames"], start=1):
                        cur.execute(
                            """
                            INSERT INTO catalog_primary_keys (table_id, constraint_name, column_name, key_seq)
                            VALUES (%s, %s, %s, %s);
                            """,
                            (tid, pk["constraintName"], cname, seq),
                        )

                for idx in tbl["indexes"]:
                    for seq, cname in enumerate(idx["columnNames"], start=1):
                        cur.execute(
                            """
                            INSERT INTO catalog_indexes (table_id, index_name, is_unique, column_name, ordinal_position)
                            VALUES (%s, %s, %s, %s, %s);
                            """,
                            (tid, idx["indexName"], idx["unique"], cname, seq),
                        )

            # Insert foreign keys & relationships
            for tbl in snapshot_tables:
                src_q = f"{tbl['schema']}.{tbl['name']}".lower()
                src_tid = table_id_map[src_q]
                for fk in tbl["importedKeys"]:
                    tgt_q = f"{fk['targetSchema']}.{fk['targetTable']}".lower()
                    tgt_tid = table_id_map.get(tgt_q)
                    for seq, (sc, tc) in enumerate(zip(fk["sourceColumns"], fk["targetColumns"]), start=1):
                        cur.execute(
                            """
                            INSERT INTO catalog_foreign_keys
                                (source_table_id, constraint_name, source_column, target_schema,
                                 target_table, target_column, key_seq, update_rule, delete_rule)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                            """,
                            (src_tid, fk["constraintName"], sc, fk["targetSchema"], fk["targetTable"], tc, seq, 3, 3),
                        )
                        if tgt_tid is not None:
                            cur.execute(
                                """
                                INSERT INTO catalog_relationships
                                    (source_table_id, target_table_id, constraint_name, source_column, target_column, key_seq)
                                VALUES (%s, %s, %s, %s, %s, %s);
                                """,
                                (src_tid, tgt_tid, fk["constraintName"], sc, tc, seq),
                            )
                        fk_count += 1

            cur.execute(
                """
                INSERT INTO catalog_ingestion_history
                    (snapshot_id, database_type, catalog_name, status, drift_summary, ingested_at)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s);
                """,
                (
                    snapshot_id,
                    "postgresql",
                    "NaBFID",
                    "SUCCESS",
                    json.dumps({"tables": len(snapshot_tables), "columns": col_count, "relationships": fk_count}),
                    now,
                ),
            )
        cat_conn.commit()
    print(f"[nabfid_catalog] Populated {len(snapshot_tables)} tables, {col_count} columns, {fk_count} relationships.")

    # 3. Populate nabfid_semantic + embeddings
    owner = "data_engineering"
    with httpx.Client() as http_client, psycopg.connect(dsn("nabfid_semantic")) as sem_conn:
        with sem_conn.cursor() as cur:
            cur.execute(
                """
                TRUNCATE TABLE
                    semantic_embeddings,
                    semantic_version_history,
                    semantic_approved_joins,
                    semantic_terms,
                    semantic_metrics,
                    semantic_column_metadata,
                    semantic_table_metadata
                RESTART IDENTITY CASCADE;
                """
            )

            # 3a. Semantic table metadata
            sem_table_count = 0
            for t_spec in tables_spec:
                s, tbl = split_table(t_spec["table"])
                qname = f"{s}.{tbl}".lower()
                tid = table_id_map.get(qname)
                if tid is None:
                    print(f"WARNING: table {qname} not found in NaBFID")
                    continue
                desc = t_spec["description"]
                bk = t_spec.get("business_key") or []
                sk = t_spec.get("surrogate_key") or ""
                bname = humanize(tbl.removeprefix("dim_").removeprefix("fact_").removeprefix("mstr_"))
                full_desc = f"{desc}. Surrogate key: {sk}. Business key (PK): ({', '.join(bk)})."
                if tbl.startswith("dim_"):
                    full_desc += " Dimension table: filter active_flag = 'Y' for current records."
                synonyms = [tbl, bname.lower(), desc.lower()]
                if sk:
                    synonyms.append(sk)

                cur.execute(
                    """
                    INSERT INTO semantic_table_metadata
                        (catalog_table_id, business_name, business_description, domain, synonyms,
                         approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 'APPROVED', %s, 1, %s, %s)
                    RETURNING id;
                    """,
                    (tid, bname, full_desc, "NaBFID_DWH", synonyms, owner, now, now),
                )
                sem_tid = cur.fetchone()[0]
                text = f"{bname}. {full_desc} Synonyms: {', '.join(synonyms)}"
                model_name, emb = embed_passage(http_client, text)
                cur.execute(
                    """
                    INSERT INTO semantic_embeddings
                        (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id,
                         content_text, embedding, model_name, updated_at)
                    VALUES ('TABLE', %s, 1, %s, NULL, %s, %s::vector, %s, %s);
                    """,
                    (sem_tid, tid, text, vector_literal(emb), model_name, now),
                )
                sem_table_count += 1

            # 3b. Semantic column metadata (surrogate keys, business keys, active_flag)
            sem_col_count = 0
            seen_cols: set[int] = set()
            for t_spec in tables_spec:
                s, tbl = split_table(t_spec["table"])
                qname = f"{s}.{tbl}".lower()
                tid = table_id_map.get(qname)
                if tid is None:
                    continue

                sk = t_spec.get("surrogate_key")
                bk = t_spec.get("business_key") or []

                col_entries: list[tuple[str, str, str]] = []
                if sk:
                    col_entries.append((sk, "surrogate_key", f"Surrogate primary key for {qname} used for star-schema joins"))
                for bk_col in bk:
                    col_entries.append((bk_col, "business_key", f"Business key (natural primary key) column for {qname}"))
                if tbl.startswith("dim_"):
                    col_entries.append(("active_flag", "active_flag", f"Current record flag for {qname}; filter active_flag = 'Y' for active records"))

                for cname, role, cdesc in col_entries:
                    cid = col_id_map.get((qname, cname.lower()))
                    if cid is None or cid in seen_cols:
                        continue
                    seen_cols.add(cid)
                    cbname = humanize(cname)
                    cur.execute(
                        """
                        INSERT INTO semantic_column_metadata
                            (catalog_column_id, business_name, business_description, semantic_role, synonyms,
                             approval_status, owner, version, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, 'APPROVED', %s, 1, %s, %s)
                        RETURNING id;
                        """,
                        (cid, cbname, cdesc, role, [cname, cbname.lower(), role], owner, now, now),
                    )
                    sem_cid = cur.fetchone()[0]
                    text = f"{cbname} ({role}) on {qname}. {cdesc}"
                    model_name, emb = embed_passage(http_client, text)
                    cur.execute(
                        """
                        INSERT INTO semantic_embeddings
                            (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id,
                             content_text, embedding, model_name, updated_at)
                        VALUES ('COLUMN', %s, 1, %s, %s, %s, %s::vector, %s, %s);
                        """,
                        (sem_cid, tid, cid, text, vector_literal(emb), model_name, now),
                    )
                    sem_col_count += 1

            # 3c. Semantic approved joins (all 23 relationships)
            sem_join_count = 0
            for rel in rels_spec:
                fs, ft = split_table(rel["from_table"])
                ts, tt = split_table(rel["to_table"])
                on_col = rel["on"]
                fq = f"{fs}.{ft}".lower()
                tq = f"{ts}.{tt}".lower()
                ftid = table_id_map.get(fq)
                ttid = table_id_map.get(tq)
                fcid = col_id_map.get((fq, on_col.lower()))
                tcid = col_id_map.get((tq, on_col.lower()))
                if not all([ftid, ttid, fcid, tcid]):
                    print(f"WARNING: skipping join {fq} -> {tq} on {on_col} (missing table/col id)")
                    continue
                jname = f"{ft}_to_{tt}_on_{on_col}"
                purpose = f"{rel.get('type', 'many-to-one')} join from {fq} to {tq} on {on_col}"
                cur.execute(
                    """
                    INSERT INTO semantic_approved_joins
                        (join_name, source_table_id, target_table_id, source_column_ids, target_column_ids,
                         join_type, business_purpose, approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 'INNER', %s, 'APPROVED', %s, 1, %s, %s)
                    RETURNING id;
                    """,
                    (jname, ftid, ttid, [fcid], [tcid], purpose, owner, now, now),
                )
                sem_jid = cur.fetchone()[0]
                text = f"{jname} (INNER): {purpose}"
                model_name, emb = embed_passage(http_client, text)
                cur.execute(
                    """
                    INSERT INTO semantic_embeddings
                        (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id,
                         content_text, embedding, model_name, updated_at)
                    VALUES ('JOIN', %s, 1, %s, NULL, %s, %s::vector, %s, %s);
                    """,
                    (sem_jid, ftid, text, vector_literal(emb), model_name, now),
                )
                sem_join_count += 1

            # 3d. Semantic terms (rules + key domain terms)
            terms_data = [
                ("Active Dimension Filter", rules[1] if len(rules) > 1 else "For current records in dim_ tables, filter active_flag = 'Y'.", ["active_flag", "current records", "active"], "dwh.dim_loan", "active_flag"),
                ("Approved Relationships Rule", rules[0] if rules else "Join tables on the listed relationships.", ["join rule", "relationships", "surrogate key"], None, None),
                ("NPA Status", "Non-Performing Asset classification in dwh.dim_asset_classification", ["npa", "asset classification", "non performing asset"], "dwh.dim_asset_classification", "main_classification_system"),
                ("Loan Account", "Loan account master record in dwh.dim_loan keyed by acid / dim_loan_account_sk", ["loan", "loans", "acid", "sanctioned limit", "dpd"], "dwh.dim_loan", None),
                ("Customer", "Corporate/borrower customer record in dwh.dim_customer keyed by corp_key / dim_customer_sk", ["borrower", "corporate", "customer", "corp_key"], "dwh.dim_customer", None),
                ("Branch", "Bank branch / SOL record in dwh.dim_branch keyed by sol_id / dim_branch_sk", ["branch", "sol", "sol_id", "region"], "dwh.dim_branch", None),
                ("Collateral", "Security / collateral item in dwh.dim_collateral", ["security", "collateral", "market value"], "dwh.dim_collateral", None),
                ("Loan Demand", "Loan dues raised in dwh.fact_loan_demand_transaction", ["demand", "dues", "overdue"], "dwh.fact_loan_demand_transaction", None),
                ("EOD Balance", "End-of-day loan balance in dwh.fact_eod_balances", ["eod", "balance", "end of day"], "dwh.fact_eod_balances", None),
            ]
            sem_term_count = 0
            for tname, tdef, tsyn, tbl_ref, col_ref in terms_data:
                tid = table_id_map.get(tbl_ref.lower()) if tbl_ref else None
                cid = col_id_map.get((tbl_ref.lower(), col_ref.lower())) if (tbl_ref and col_ref) else None
                cur.execute(
                    """
                    INSERT INTO semantic_terms
                        (term_name, definition, synonyms, catalog_table_id, catalog_column_id,
                         approval_status, owner, version, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, 'APPROVED', %s, 1, %s, %s)
                    RETURNING id;
                    """,
                    (tname, tdef, tsyn, tid, cid, owner, now, now),
                )
                sem_term_id = cur.fetchone()[0]
                text = f"{tname}: {tdef} Synonyms: {', '.join(tsyn)}"
                model_name, emb = embed_passage(http_client, text)
                cur.execute(
                    """
                    INSERT INTO semantic_embeddings
                        (entity_type, entity_id, entity_version, catalog_table_id, catalog_column_id,
                         content_text, embedding, model_name, updated_at)
                    VALUES ('TERM', %s, 1, %s, %s, %s, %s::vector, %s, %s);
                    """,
                    (sem_term_id, tid, cid, text, vector_literal(emb), model_name, now),
                )
                sem_term_count += 1

        sem_conn.commit()
    print(f"[nabfid_semantic] Populated {sem_table_count} tables, {sem_col_count} columns, {sem_join_count} joins, {sem_term_count} terms.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
