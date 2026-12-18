"""Convert verified metadata, KG context, and few-shot examples into SemanticChunks."""

from __future__ import annotations

from nl2sql.contracts.pipeline import ChunkType, FewShotExample, SemanticChunk
from nl2sql.contracts.upstream import (
    KnowledgeGraphContext,
    MetadataCatalog,
    TableMetadata,
)


def _format_table_chunk(table: TableMetadata, catalog: MetadataCatalog) -> str:
    lines = [f"Table: {table.qualified_name} ({table.table_type})"]
    if table.description:
        lines.append(f"Description: {table.description}")
    if table.synonyms:
        lines.append(f"Synonyms: {', '.join(table.synonyms)}")

    lines.append("Columns:")
    for col in table.columns:
        flags: list[str] = []
        if col.is_primary_key:
            flags.append("PK")
        if col.is_foreign_key:
            flags.append("FK")
        if not col.nullable:
            flags.append("NOT NULL")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        desc = f" - {col.description}" if col.description else ""
        syn = f" (synonyms: {', '.join(col.synonyms)})" if col.synonyms else ""
        samples = (
            f" (samples: {', '.join(repr(s) for s in col.sample_values[:3])})"
            if col.sample_values
            else ""
        )
        lines.append(f"  - {col.name}: {col.data_type}{flag_str}{desc}{syn}{samples}")

    related_fks = [
        fk
        for fk in catalog.foreign_keys
        if (fk.from_schema == table.schema_name and fk.from_table == table.table_name)
        or (fk.to_schema == table.schema_name and fk.to_table == table.table_name)
    ]
    if related_fks:
        lines.append("Foreign Keys:")
        for fk in related_fks:
            lines.append(
                f"  - {fk.from_schema}.{fk.from_table}.{fk.from_column} -> "
                f"{fk.to_schema}.{fk.to_table}.{fk.to_column}"
            )
    return "\n".join(lines)


def build_semantic_chunks(
    catalog: MetadataCatalog,
    kg_context: KnowledgeGraphContext | None = None,
    few_shot_examples: list[FewShotExample] | None = None,
) -> list[SemanticChunk]:
    """Build version-tagged semantic chunks from upstream metadata and KG context."""
    chunks: list[SemanticChunk] = []
    conn_id = catalog.connection_id
    version = catalog.metadata_version

    for table in catalog.tables:
        chunks.append(
            SemanticChunk(
                chunk_id=f"table:{table.qualified_name.lower()}",
                chunk_type=ChunkType.TABLE_SCHEMA,
                connection_id=conn_id,
                metadata_version=version,
                text=_format_table_chunk(table, catalog),
                payload={
                    "schema_name": table.schema_name,
                    "table_name": table.table_name,
                    "qualified_name": table.qualified_name,
                },
            )
        )

    if kg_context is not None:
        for metric in kg_context.metrics:
            parts = [f"Business Metric: {metric.name}", f"Definition: {metric.description}"]
            if metric.expression_hint:
                parts.append(f"Expression Hint: {metric.expression_hint}")
            if metric.related_tables:
                parts.append(f"Tables: {', '.join(metric.related_tables)}")
            if metric.related_columns:
                parts.append(f"Columns: {', '.join(metric.related_columns)}")
            if metric.synonyms:
                parts.append(f"Synonyms: {', '.join(metric.synonyms)}")
            chunks.append(
                SemanticChunk(
                    chunk_id=f"metric:{metric.name.lower()}",
                    chunk_type=ChunkType.BUSINESS_METRIC,
                    connection_id=conn_id,
                    metadata_version=version,
                    text="\n".join(parts),
                    payload={"metric_name": metric.name},
                )
            )

        for term, definition in kg_context.glossary_terms.items():
            chunks.append(
                SemanticChunk(
                    chunk_id=f"glossary:{term.lower()}",
                    chunk_type=ChunkType.GLOSSARY,
                    connection_id=conn_id,
                    metadata_version=version,
                    text=f"Glossary Term: {term}\nDefinition: {definition}",
                    payload={"term": term, "definition": definition},
                )
            )

        for idx, jp in enumerate(kg_context.verified_join_paths):
            chunks.append(
                SemanticChunk(
                    chunk_id=f"join:{jp.from_table.lower()}->{jp.to_table.lower()}:{idx}",
                    chunk_type=ChunkType.JOIN_PATH,
                    connection_id=conn_id,
                    metadata_version=version,
                    text=(
                        f"Verified Join Path: {jp.from_table} to {jp.to_table}\n"
                        f"Conditions: {'; '.join(jp.join_conditions)}"
                    ),
                    payload={
                        "from_table": jp.from_table,
                        "to_table": jp.to_table,
                        "join_conditions": jp.join_conditions,
                        "verified_by_metadata": jp.verified_by_metadata,
                    },
                )
            )

    for example in few_shot_examples or []:
        if example.dialect != catalog.dialect:
            continue
        lines = [
            f"Example Question: {example.question}",
            f"Dialect: {example.dialect.value}",
            f"SQL: {example.sql}",
        ]
        if example.tables_used:
            lines.append(f"Tables: {', '.join(example.tables_used)}")
        if example.notes:
            lines.append(f"Notes: {example.notes}")
        chunks.append(
            SemanticChunk(
                chunk_id=f"example:{example.example_id}",
                chunk_type=ChunkType.FEW_SHOT_EXAMPLE,
                connection_id=conn_id,
                metadata_version=version,
                text="\n".join(lines),
                payload={
                    "example_id": example.example_id,
                    "question": example.question,
                    "sql": example.sql,
                    "tables_used": example.tables_used,
                },
            )
        )

    return chunks
