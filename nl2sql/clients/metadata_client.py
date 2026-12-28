"""Python HTTP client and contract mappers for the Java metadata/semantic/graph service."""

from __future__ import annotations

from typing import Any
import httpx

from nl2sql.contracts.upstream import (
    BusinessMetricDefinition,
    ColumnMetadata,
    Dialect,
    ForeignKeyRelation,
    JoinPath,
    KnowledgeGraphContext,
    LinkedCandidate,
    MetadataCatalog,
    TableMetadata,
)

# Internal application tables that must never leak into customer query catalogs.
_INTERNAL_TABLE_EXCLUSIONS = {"metadata_snapshots"}
_INTERNAL_TABLE_PREFIXES = ("catalog_", "semantic_", "nl2sql_")

_JDBC_TO_DIALECT: dict[str, Dialect] = {
    "postgresql": Dialect.POSTGRESQL,
    "postgres": Dialect.POSTGRESQL,
    "redshift": Dialect.REDSHIFT,
    "sqlserver": Dialect.TSQL,
    "mssql": Dialect.TSQL,
    "tsql": Dialect.TSQL,
    "databricks": Dialect.DATABRICKS,
}


def is_internal_app_table(table_name: str) -> bool:
    """Return True if table_name belongs to NL2SQL internal metadata/semantic storage."""
    lower = table_name.strip().lower()
    if lower in _INTERNAL_TABLE_EXCLUSIONS:
        return True
    return lower.startswith(_INTERNAL_TABLE_PREFIXES)


def _format_sql_type(type_name: str, column_size: int | None, decimal_digits: int | None) -> str:
    base = (type_name or "text").strip().lower()
    if base in {"numeric", "decimal"} and column_size is not None and decimal_digits is not None:
        return f"{base}({column_size},{decimal_digits})"
    if base in {"varchar", "char", "character varying"} and column_size is not None:
        return f"{base}({column_size})"
    return base


class CatalogMapper:
    """Maps Java metadata-service JSON payloads into Python upstream contracts."""

    @staticmethod
    def from_database_metadata(
        payload: dict[str, Any],
        *,
        connection_id: str,
        metadata_version: str,
        exclude_internal_tables: bool = True,
    ) -> MetadataCatalog:
        """Convert `/api/metadata/latest` DatabaseMetadata JSON to MetadataCatalog."""
        db_type_raw = str(payload.get("databaseType") or "postgresql").strip().lower()
        dialect = _JDBC_TO_DIALECT.get(db_type_raw, Dialect.POSTGRESQL)
        database_name = str(payload.get("catalog") or "")
        engine_version = str(payload.get("databaseProductVersion") or "")

        tables: list[TableMetadata] = []
        foreign_keys: list[ForeignKeyRelation] = []
        seen_fk_keys: set[tuple[str, str, str, str, str, str]] = set()

        for raw_tbl in payload.get("tables") or []:
            tbl_name = str(raw_tbl.get("name") or "")
            if not tbl_name:
                continue
            if exclude_internal_tables and is_internal_app_table(tbl_name):
                continue

            schema_name = str(raw_tbl.get("schema") or "public")
            raw_type = str(raw_tbl.get("type") or "TABLE").strip().upper()
            table_type = "view" if "VIEW" in raw_type else "table"

            pk_info = raw_tbl.get("primaryKey") or {}
            pk_cols = {str(c).lower() for c in (pk_info.get("columnNames") or [])}

            fk_cols: set[str] = set()
            for raw_fk in raw_tbl.get("importedKeys") or []:
                src_schema = str(raw_fk.get("sourceSchema") or schema_name)
                src_table = str(raw_fk.get("sourceTable") or tbl_name)
                tgt_schema = str(raw_fk.get("targetSchema") or schema_name)
                tgt_table = str(raw_fk.get("targetTable") or "")
                src_cols = [str(c) for c in (raw_fk.get("sourceColumns") or [])]
                tgt_cols = [str(c) for c in (raw_fk.get("targetColumns") or [])]
                constraint_name = str(raw_fk.get("constraintName") or "")

                for sc, tc in zip(src_cols, tgt_cols, strict=False):
                    fk_cols.add(sc.lower())
                    if exclude_internal_tables and (
                        is_internal_app_table(src_table) or is_internal_app_table(tgt_table)
                    ):
                        continue
                    fk_key = (
                        src_schema.lower(),
                        src_table.lower(),
                        sc.lower(),
                        tgt_schema.lower(),
                        tgt_table.lower(),
                        tc.lower(),
                    )
                    if fk_key in seen_fk_keys:
                        continue
                    seen_fk_keys.add(fk_key)
                    foreign_keys.append(
                        ForeignKeyRelation(
                            from_schema=src_schema,
                            from_table=src_table,
                            from_column=sc,
                            to_schema=tgt_schema,
                            to_table=tgt_table,
                            to_column=tc,
                            constraint_name=constraint_name,
                        )
                    )

            columns: list[ColumnMetadata] = []
            for raw_col in raw_tbl.get("columns") or []:
                col_name = str(raw_col.get("name") or "")
                if not col_name:
                    continue
                columns.append(
                    ColumnMetadata(
                        name=col_name,
                        data_type=_format_sql_type(
                            str(raw_col.get("typeName") or "text"),
                            raw_col.get("columnSize"),
                            raw_col.get("decimalDigits"),
                        ),
                        nullable=bool(raw_col.get("nullable", True)),
                        is_primary_key=col_name.lower() in pk_cols,
                        is_foreign_key=col_name.lower() in fk_cols,
                    )
                )

            tables.append(
                TableMetadata(
                    schema_name=schema_name,
                    table_name=tbl_name,
                    table_type=table_type,  # type: ignore[arg-type]
                    description=str(raw_tbl.get("remarks") or ""),
                    columns=columns,
                )
            )

        return MetadataCatalog(
            connection_id=connection_id,
            database_name=database_name,
            dialect=dialect,
            engine_version=engine_version,
            metadata_version=metadata_version,
            tables=tables,
            foreign_keys=foreign_keys,
        )

    @staticmethod
    def map_semantic_search_response(
        query: str,
        payload: dict[str, Any],
    ) -> tuple[list[LinkedCandidate], KnowledgeGraphContext]:
        """Map `/api/semantic/search` response to LinkedCandidates and KG context."""
        candidates: list[LinkedCandidate] = []
        metrics: list[BusinessMetricDefinition] = []
        glossary: dict[str, str] = {}

        for item in payload.get("candidates") or []:
            entity_type = str(item.get("entityType") or "").upper()
            schema_name = str(item.get("schemaName") or "public")
            table_name = str(item.get("tableName") or "")
            column_name = item.get("columnName")
            title = str(item.get("title") or "")
            description = str(item.get("description") or "")
            rrf_score = float(item.get("rrfScore") or 0.0)
            vec_sim = item.get("vectorSimilarity")
            confidence = max(0.0, min(1.0, float(vec_sim) if vec_sim is not None else min(1.0, rrf_score * 30.0)))

            if entity_type == "METRIC":
                metrics.append(
                    BusinessMetricDefinition(
                        name=title,
                        description=description,
                        related_tables=[f"{schema_name}.{table_name}"] if table_name else [],
                        related_columns=(
                            [f"{schema_name}.{table_name}.{column_name}"]
                            if table_name and column_name
                            else []
                        ),
                    )
                )
                if table_name:
                    candidates.append(
                        LinkedCandidate(
                            entity_text=title or query,
                            object_type="metric",
                            schema_name=schema_name,
                            table_name=table_name,
                            column_name=str(column_name) if column_name else None,
                            confidence=round(confidence, 4),
                            source="knowledge_graph",
                        )
                    )
            elif entity_type == "TERM":
                if title and description:
                    glossary[title] = description
                if table_name:
                    candidates.append(
                        LinkedCandidate(
                            entity_text=title or query,
                            object_type="column" if column_name else "table",
                            schema_name=schema_name,
                            table_name=table_name,
                            column_name=str(column_name) if column_name else None,
                            confidence=round(confidence, 4),
                            source="glossary",
                        )
                    )
            elif entity_type in {"TABLE", "COLUMN"} and table_name:
                candidates.append(
                    LinkedCandidate(
                        entity_text=title or query,
                        object_type="column" if entity_type == "COLUMN" and column_name else "table",
                        schema_name=schema_name,
                        table_name=table_name,
                        column_name=str(column_name) if entity_type == "COLUMN" and column_name else None,
                        confidence=round(confidence, 4),
                        source="knowledge_graph",
                    )
                )

        return candidates, KnowledgeGraphContext(metrics=metrics, glossary_terms=glossary)

    @staticmethod
    def build_table_id_map(catalog_tables: list[dict[str, Any]]) -> dict[str, int]:
        """Map both `schema.table` and bare `table` lowercase names to catalog table IDs."""
        mapping: dict[str, int] = {}
        for row in catalog_tables or []:
            tid = row.get("id")
            tname = str(row.get("tableName") or "").strip().lower()
            sname = str(row.get("schemaName") or "public").strip().lower()
            if tid is not None and tname and not is_internal_app_table(tname):
                mapping[tname] = int(tid)
                mapping[f"{sname}.{tname}"] = int(tid)
        return mapping


class MetadataServiceClient:
    """Thin HTTP client for the Java Spring Boot metadata/catalog/semantic/graph service."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 5.0,
        internal_token: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._internal_token = internal_token
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=1.5),
            trust_env=False,
        )

    def _headers(self, connection_id: str | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._internal_token:
            headers["X-Internal-Service-Token"] = self._internal_token
        if connection_id:
            headers["X-Connection-Id"] = connection_id
        return headers

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def test_connection(self, *, connection_id: str | None = None) -> dict[str, Any]:
        resp = self._client.post(
            f"{self._base_url}/api/metadata/test-connection",
            headers=self._headers(connection_id),
        )
        resp.raise_for_status()
        return resp.json()

    def get_latest_metadata(self, *, connection_id: str | None = None) -> dict[str, Any]:
        resp = self._client.get(
            f"{self._base_url}/api/metadata/latest",
            headers=self._headers(connection_id),
        )
        resp.raise_for_status()
        return resp.json()

    def get_catalog_tables(
        self,
        schema: str | None = None,
        *,
        connection_id: str | None = None,
    ) -> list[dict[str, Any]]:
        params = {"schema": schema} if schema else None
        resp = self._client.get(
            f"{self._base_url}/api/catalog/tables",
            params=params,
            headers=self._headers(connection_id),
        )
        resp.raise_for_status()
        return resp.json()

    def semantic_search(
        self,
        query: str,
        *,
        limit: int = 10,
        connection_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"query": query, "limit": limit}
        if connection_id:
            payload["connectionId"] = connection_id
        resp = self._client.post(
            f"{self._base_url}/api/semantic/search",
            json=payload,
            headers=self._headers(connection_id),
        )
        resp.raise_for_status()
        return resp.json()

    def fetch_metadata_catalog(
        self,
        *,
        connection_id: str,
        metadata_version: str | None = None,
    ) -> MetadataCatalog:
        raw = self.get_latest_metadata(connection_id=connection_id)
        version = metadata_version or str(raw.get("extractedAt") or "latest")
        return CatalogMapper.from_database_metadata(
            raw,
            connection_id=connection_id,
            metadata_version=version,
            exclude_internal_tables=True,
        )
