"""Hybrid schema linker combining catalog lexical match, vector retrieval, semantic search, and KG join paths."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
from typing import Any

from nl2sql.clients.metadata_client import CatalogMapper, MetadataServiceClient
from nl2sql.contracts.pipeline import (
    ChunkType,
    ClarificationAnswer,
    ClarificationQuestion,
    ResolvedClarification,
)
from nl2sql.contracts.upstream import (
    JoinPath,
    KnowledgeGraphContext,
    LinkedCandidate,
    MetadataCatalog,
    SchemaLinkingResult,
)
from nl2sql.nlu.extractor import NLUAnalysis, NLUExtractor
from nl2sql.retrieval.retriever import SemanticContextRetriever

_RRF_K = 60.0
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _normalize_tokens(text: str) -> set[str]:
    parts: set[str] = set()
    for tok in _TOKEN_RE.findall(text.lower()):
        parts.add(tok)
        if "_" in tok:
            parts.update(p for p in tok.split("_") if p)
        if tok.endswith("ies") and len(tok) > 4:
            parts.add(tok[:-3] + "y")
        elif tok.endswith("es") and len(tok) > 4:
            parts.add(tok[:-2])
        if tok.endswith("s") and len(tok) > 3:
            parts.add(tok[:-1])
    return parts


def _overlap_score(query_tokens: set[str], target_text: str) -> float:
    if not query_tokens:
        return 0.0
    target_tokens = _normalize_tokens(target_text)
    if not target_tokens:
        return 0.0
    common = query_tokens & target_tokens
    if not common:
        return 0.0
    return len(common) / max(1, min(len(query_tokens), len(target_tokens)))


@dataclass
class _RankedLink:
    candidate: LinkedCandidate
    rrf: float = 0.0
    best_raw_conf: float = 0.0


def _canonical_word(word: str) -> str:
    word = word.lower()
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("es") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and len(word) > 3:
        return word[:-1]
    return word


def _identifier_parts(text: str) -> set[str]:
    """Return meaningful identifier components in singular form."""
    return {
        _canonical_word(part)
        for token in _TOKEN_RE.findall(text.lower())
        for part in token.split("_")
        if part
    }


def _phrase_parts(text: str) -> set[str]:
    """Extract phrase components, excluding aggregation wrappers."""
    cleaned = re.sub(
        r"\b(sum|avg|average|count|min|max)\s*\(",
        "",
        text.lower(),
    ).replace(")", "")
    return _identifier_parts(cleaned)


class HybridSchemaLinker:
    """Links natural-language questions to verified catalog objects using hybrid RRF ranking."""

    def __init__(
        self,
        *,
        nlu_extractor: NLUExtractor | None = None,
        retriever: SemanticContextRetriever | None = None,
        metadata_client: MetadataServiceClient | None = None,
        table_name_to_id: dict[str, int] | None = None,
        max_candidates: int = 32,
        min_confidence: float = 0.35,
    ) -> None:
        self._nlu = nlu_extractor or NLUExtractor()
        self._retriever = retriever
        self._metadata_client = metadata_client
        self._table_name_to_id = {k.lower(): v for k, v in (table_name_to_id or {}).items()}
        self._max_candidates = max_candidates
        self._min_confidence = min_confidence

    def link(
        self,
        question: str,
        catalog: MetadataCatalog,
        *,
        nlu_analysis: NLUAnalysis | None = None,
        table_name_to_id: dict[str, int] | None = None,
        top_k: int = 8,
    ) -> SchemaLinkingResult:
        """Produce a verified SchemaLinkingResult grounded in catalog, semantics, and KG."""
        analysis = nlu_analysis or self._nlu.extract(question)
        q_tokens = _normalize_tokens(question)
        id_map = {k.lower(): v for k, v in (table_name_to_id or self._table_name_to_id).items()}

        # 1. Physical catalog lexical matching (tables, columns, synonyms)
        lexical_hits = self._lexical_match(catalog, q_tokens, analysis)

        # 2. Vector retrieval over physical schema chunks (optional)
        vector_hits: list[LinkedCandidate] = []
        if self._retriever is not None:
            empty_link = SchemaLinkingResult(intent=analysis.intent, entities=analysis.entities)
            retrieved = self._retriever.retrieve(question, catalog, empty_link, top_k=top_k)
            for hit in retrieved.chunks:
                if hit.chunk.chunk_type != ChunkType.TABLE_SCHEMA:
                    continue
                schema_name = str(hit.chunk.payload.get("schema_name") or "public")
                table_name = str(hit.chunk.payload.get("table_name") or "")
                if not table_name:
                    continue
                vector_hits.append(
                    LinkedCandidate(
                        entity_text=table_name,
                        object_type="table",
                        schema_name=schema_name,
                        table_name=table_name,
                        confidence=round(max(0.0, min(1.0, float(hit.score))), 4),
                        source="metadata",
                    )
                )

        # 3. Teammate Java semantic search (graceful degradation if offline)
        semantic_hits: list[LinkedCandidate] = []
        kg_context = KnowledgeGraphContext()
        if self._metadata_client is not None:
            try:
                sem_payload = self._metadata_client.semantic_search(question, limit=top_k)
                semantic_hits, kg_context = CatalogMapper.map_semantic_search_response(question, sem_payload)
            except Exception:
                # Fall back cleanly to local physical catalog + vector hits.
                pass

        # Keep semantic columns only when grounded in terms requested by the user.
        # Semantic table candidates remain available for retrieval and join discovery.
        requested_tokens: set[str] = set()
        for term in [
            *analysis.candidate_terms,
            *analysis.dimensions,
            *analysis.metrics,
            *analysis.filters,
            *analysis.grouping,
            *analysis.sorting,
        ]:
            requested_tokens.update(_normalize_tokens(term))

        semantic_hits = [
            candidate
            for candidate in semantic_hits
            if candidate.object_type != "column"
            or bool(
                (
                    _normalize_tokens(candidate.entity_text)
                    | _normalize_tokens(candidate.column_name or "")
                )
                & requested_tokens
            )
        ]

        # 4. Fuse ranked lists via Reciprocal Rank Fusion
        fused = self._fuse_rrf(lexical_hits, vector_hits, semantic_hits)

        # Verify every fused candidate against the active (RBAC-filtered) MetadataCatalog
        table_lookup = catalog.table_lookup()
        col_map = catalog.column_names_by_table()
        verified_candidates: list[LinkedCandidate] = []
        for entry in fused:
            cand = entry.candidate
            tkey = f"{cand.schema_name.lower()}.{cand.table_name.lower()}"
            tbl = table_lookup.get(tkey) or table_lookup.get(cand.table_name.lower())
            if tbl is None:
                continue
            if cand.column_name:
                valid_cols = col_map.get(tbl.qualified_name.lower(), set())
                if cand.column_name.lower() not in valid_cols:
                    continue
            if entry.best_raw_conf < self._min_confidence:
                continue
            verified_candidates.append(
                cand.model_copy(
                    update={
                        "schema_name": tbl.schema_name,
                        "table_name": tbl.table_name,
                        "confidence": round(min(1.0, max(0.0, entry.best_raw_conf)), 4),
                    }
                )
            )

        # 5. Resolve join paths across linked tables (Java Neo4j first, FK BFS fallback)
        linked_tables = self._unique_tables(verified_candidates)
        join_paths = self._resolve_join_paths(linked_tables, catalog, id_map)
        if join_paths:
            kg_context = kg_context.model_copy(update={"verified_join_paths": join_paths})

        # 6. Identify unresolved metric terms that did not link cleanly
        unresolved_terms = self._find_unresolved_metrics(analysis, verified_candidates, kg_context, catalog=catalog)
        overall_conf = self._compute_overall_confidence(verified_candidates, unresolved_terms)

        return SchemaLinkingResult(
            intent=analysis.intent,
            entities=analysis.entities,
            linked_candidates=verified_candidates,
            unresolved_terms=unresolved_terms,
            kg_context=kg_context,
            overall_confidence=overall_conf,
        )

    def apply_clarifications(
        self,
        question: str,
        catalog: MetadataCatalog,
        linking_result: SchemaLinkingResult,
        clarifications: list[ClarificationAnswer],
        clarification_questions: list[ClarificationQuestion],
        *,
        nlu_analysis: NLUAnalysis | None = None,
        table_name_to_id: dict[str, int] | None = None,
    ) -> tuple[SchemaLinkingResult, list[ResolvedClarification], NLUAnalysis]:
        """Apply validated clarification answers once and recompute join paths consistently."""
        from nl2sql.pipeline.ambiguity import AmbiguityDetector

        base_nlu = nlu_analysis or self._nlu.extract(question)
        updated_linking, resolved_records, updated_nlu = AmbiguityDetector.apply_clarifications(
            catalog,
            linking_result,
            clarifications,
            clarification_questions,
            nlu_analysis=base_nlu,
        )
        effective_nlu = updated_nlu or base_nlu
        id_map = {k.lower(): v for k, v in (table_name_to_id or self._table_name_to_id).items()}
        linked_tables = self._unique_tables(updated_linking.linked_candidates)
        updated_joins = self._resolve_join_paths(linked_tables, catalog, id_map)
        updated_linking = updated_linking.model_copy(
            update={
                "entities": effective_nlu.entities,
                "kg_context": updated_linking.kg_context.model_copy(
                    update={"verified_join_paths": updated_joins}
                ),
            }
        )
        return updated_linking, resolved_records, effective_nlu

    @staticmethod
    def _lexical_match(
        catalog: MetadataCatalog,
        q_tokens: set[str],
        analysis: NLUAnalysis,
    ) -> list[LinkedCandidate]:
        scored: list[LinkedCandidate] = []

        query_parts = {
            _canonical_word(token)
            for token in q_tokens
        }

        business_parts: set[str] = set()
        for ent in analysis.business_entities:
            business_parts.update(_identifier_parts(ent))

        # Identify explicitly requested tables using complete names
        # or complete synonym phrases.
        explicit_tables: set[str] = set()

        for tbl in catalog.tables:
            name_parts = _identifier_parts(tbl.table_name)

            name_match = (
                bool(name_parts)
                and name_parts.issubset(query_parts | business_parts)
            )

            synonym_match = any(
                bool(syn_parts)
                and syn_parts.issubset(query_parts)
                for syn_parts in (
                    _identifier_parts(syn)
                    for syn in tbl.synonyms
                )
            )

            if name_match or synonym_match:
                explicit_tables.add(tbl.qualified_name.lower())

        explicit_table_columns = {
            col.name.lower()
            for tbl in catalog.tables
            if tbl.qualified_name.lower() in explicit_tables
            for col in tbl.columns
        }
        direct_fk_neighbors: set[str] = set()
        if explicit_tables:
            for fk in catalog.foreign_keys:
                src = f"{fk.from_schema}.{fk.from_table}".lower()
                tgt = f"{fk.to_schema}.{fk.to_table}".lower()
                if src in explicit_tables and tgt not in explicit_tables:
                    direct_fk_neighbors.add(tgt)
                elif tgt in explicit_tables and src not in explicit_tables:
                    direct_fk_neighbors.add(src)

        # Find qualified metric phrases with exact physical column matches.
        matched_metric_columns: set[frozenset[str]] = set()

        for metric in analysis.metrics:
            metric_parts = _phrase_parts(metric)

            if len(metric_parts) < 2:
                continue

            for tbl in catalog.tables:
                for col in tbl.columns:
                    if _identifier_parts(col.name) == metric_parts:
                        matched_metric_columns.add(
                            frozenset(metric_parts)
                        )

        matched_metric_heads = set().union(
            *matched_metric_columns
        ) if matched_metric_columns else set()

        for tbl in catalog.tables:
            table_text = " ".join(
                [tbl.table_name, tbl.description, *tbl.synonyms]
            )

            t_score = _overlap_score(q_tokens, table_text)
            tbl_name_tokens = _normalize_tokens(tbl.table_name)
            tbl_name_parts = _identifier_parts(tbl.table_name)

            is_explicit_table = (
                tbl.qualified_name.lower() in explicit_tables
            )

            # A partial match must not promote compound table names.
            partial_compound_match = (
                len(tbl_name_parts) > 1
                and bool(tbl_name_parts & query_parts)
                and not tbl_name_parts.issubset(
                    query_parts | business_parts
                )
            )

            if partial_compound_match and not is_explicit_table:
                t_score = 0.0
            elif is_explicit_table:
                t_score = max(t_score, 0.85)
            elif tbl_name_tokens & q_tokens:
                t_score = max(t_score, 0.72)

            if t_score >= 0.45:
                scored.append(
                    LinkedCandidate(
                        entity_text=tbl.table_name,
                        object_type="table",
                        schema_name=tbl.schema_name,
                        table_name=tbl.table_name,
                        confidence=round(min(0.98, t_score), 4),
                        source="metadata",
                    )
                )

            for col in tbl.columns:
                if (
                    explicit_tables
                    and not is_explicit_table
                    and col.name.lower() in explicit_table_columns
                ):
                    continue

                col_tokens = _normalize_tokens(col.name)
                col_parts = _identifier_parts(col.name)

                if not (col_tokens & q_tokens) and not any(
                    _normalize_tokens(s) & q_tokens
                    for s in col.synonyms
                ):
                    continue

                if (
                    col.name.lower() in {"id", "name", "type"}
                    and len(col_tokens & q_tokens) == 1
                ):
                    c_score = 0.42
                else:
                    c_score = _overlap_score(
                        q_tokens,
                        " ".join([col.name, *col.synonyms]),
                    )

                    if col_tokens and col_tokens.issubset(q_tokens):
                        c_score = max(c_score, 0.90)

                if is_explicit_table:
                    c_score = min(0.99, c_score + 0.08)
                elif explicit_tables:
                    if tbl.qualified_name.lower() in direct_fk_neighbors:
                        c_score = max(0.35, c_score - 0.08)
                    else:
                        c_score = max(0.35, c_score - 0.22)

                # Suppress generic columns when a qualified metric
                # has an exact matching physical column elsewhere.
                if (
                    matched_metric_heads
                    and col_parts & matched_metric_heads
                    and col_parts not in matched_metric_columns
                    and not is_explicit_table
                ):
                    continue

                if c_score >= 0.45:
                    scored.append(
                        LinkedCandidate(
                            entity_text=col.name.replace("_", " "),
                            object_type="column",
                            schema_name=tbl.schema_name,
                            table_name=tbl.table_name,
                            column_name=col.name,
                            confidence=round(min(0.99, c_score), 4),
                            source="metadata",
                        )
                    )

        scored.sort(
            key=lambda c: c.confidence,
            reverse=True,
        )

        return scored

    @staticmethod
    def _fuse_rrf(*ranked_lists: list[LinkedCandidate]) -> list[_RankedLink]:
        merged: dict[tuple[str, str, str, str], _RankedLink] = {}
        for hits in ranked_lists:
            for rank, cand in enumerate(hits, start=1):
                key = (
                    cand.object_type,
                    cand.schema_name.lower(),
                    cand.table_name.lower(),
                    (cand.column_name or "").lower(),
                )
                inc = 1.0 / (_RRF_K + rank)
                if key not in merged:
                    merged[key] = _RankedLink(candidate=cand, rrf=inc, best_raw_conf=cand.confidence)
                else:
                    entry = merged[key]
                    entry.rrf += inc
                    if cand.confidence > entry.best_raw_conf:
                        entry.best_raw_conf = cand.confidence
                        # Prefer knowledge_graph/glossary provenance if scores tie closely
                        if cand.source in {"knowledge_graph", "glossary"}:
                            entry.candidate = cand
        return sorted(merged.values(), key=lambda e: (e.rrf, e.best_raw_conf), reverse=True)

    @staticmethod
    def _unique_tables(candidates: list[LinkedCandidate]) -> list[str]:
        tables: list[str] = []
        seen: set[str] = set()
        for c in candidates:
            qname = f"{c.schema_name}.{c.table_name}"
            key = qname.lower()
            if key not in seen:
                seen.add(key)
                tables.append(qname)
        return tables

    def _resolve_join_paths(
        self,
        linked_tables: list[str],
        catalog: MetadataCatalog,
        table_name_to_id: dict[str, int],
    ) -> list[JoinPath]:
        if len(linked_tables) < 2:
            return []

        schema_map = {t.table_name.lower(): t.schema_name for t in catalog.tables}

        # Try Neo4j graph service first when IDs and client are available.
        if self._metadata_client is not None and table_name_to_id:
            ids: list[int] = []
            for qname in linked_tables:
                bare = qname.split(".")[-1].lower()
                tid = table_name_to_id.get(qname.lower()) or table_name_to_id.get(bare)
                if tid is not None and tid not in ids:
                    ids.append(tid)
            if len(ids) >= 2:
                try:
                    raw_paths = self._metadata_client.get_graph_join_paths(ids, max_depth=4)
                    mapped = CatalogMapper.map_graph_join_paths(raw_paths, table_schema_map=schema_map)
                    if mapped:
                        return mapped
                except Exception:
                    pass

        # Deterministic BFS shortest-path fallback over verified catalog ForeignKeyRelations.
        return find_fk_join_paths(linked_tables, catalog)

    @staticmethod
    def _find_unresolved_metrics(
        analysis: NLUAnalysis,
        verified: list[LinkedCandidate],
        kg_context: KnowledgeGraphContext,
        *,
        catalog: MetadataCatalog | None = None,
    ) -> list[str]:
        if not analysis.entities:
            return []
        matched_tokens: set[str] = set()
        linked_table_keys: set[str] = set()
        for c in verified:
            linked_table_keys.add(f"{c.schema_name.lower()}.{c.table_name.lower()}")
            matched_tokens.update(_normalize_tokens(c.entity_text))
            matched_tokens.update(_normalize_tokens(c.table_name))
            if c.column_name:
                matched_tokens.update(_normalize_tokens(c.column_name))
        if catalog is not None:
            for tbl in catalog.tables:
                matched_tokens.update(_normalize_tokens(tbl.table_name))
                matched_tokens.update(_normalize_tokens(tbl.description))
                for syn in tbl.synonyms:
                    matched_tokens.update(_normalize_tokens(syn))
                for col in tbl.columns:
                    matched_tokens.update(_normalize_tokens(col.name))
                    matched_tokens.update(_normalize_tokens(col.description))
                    for syn in col.synonyms:
                        matched_tokens.update(_normalize_tokens(syn))
                    for sv in col.sample_values:
                        matched_tokens.update(_normalize_tokens(str(sv)))
        for m in kg_context.metrics:
            matched_tokens.update(_normalize_tokens(m.name))
            for synonym in m.synonyms:
                matched_tokens.update(_normalize_tokens(synonym))
        for term in kg_context.glossary_terms:
            matched_tokens.update(_normalize_tokens(term))

        # Common financial/analytical synonyms grounded when underlying measure columns exist
        if "amount" in matched_tokens or "balance" in matched_tokens:
            matched_tokens.update({"spending", "spend", "volume", "exposure", "value"})
        if "transaction_type" in matched_tokens or "transactions" in matched_tokens or "transaction" in matched_tokens:
            matched_tokens.update({"withdrawal", "withdrawals", "deposit", "deposits"})
        if any(t in matched_tokens for t in ("date", "timestamp", "time", "hours", "days", "created_at", "resolved_at")):
            matched_tokens.update({"time", "duration", "days", "hours"})
        if "is_fraud" in matched_tokens or "fraud" in matched_tokens:
            matched_tokens.update({"fraud", "fraudulent", "legitimate"})

        calc_words = {
            "sum", "count", "avg", "average", "min", "max", "minimum", "maximum",
            "total", "percentage", "pct", "percent", "growth", "difference", "diff",
            "deviation", "stddev", "ratio", "share", "contribution", "its", "per",
            "each", "all", "overall", "combined", "cumulative", "remaining",
            "outstanding", "number", "rank", "ranking", "top", "bottom", "change",
            "rate",
        }

        unresolved: list[str] = []
        for ent in analysis.entities:
            if ent.entity_type != "metric":
                continue
            cleaned_text = re.sub(r"^(?:SUM|COUNT|AVG|MIN|MAX)\s*\((.*)\)$", r"\1", ent.text.strip(), flags=re.IGNORECASE)
            ent_tokens = _normalize_tokens(cleaned_text)
            domain_tokens = ent_tokens - calc_words
            if not domain_tokens:
                # Pure calculation expression (e.g. "its percentage", "growth percentage")
                continue
            if not (domain_tokens & matched_tokens):
                unresolved.append(ent.text)
        return unresolved

    @staticmethod
    def _compute_overall_confidence(
        verified: list[LinkedCandidate],
        unresolved_terms: list[str],
    ) -> float:
        if not verified:
            return 0.0
        top_scores = [c.confidence for c in verified[:3]]
        avg_top = sum(top_scores) / len(top_scores)
        penalty = min(0.45, 0.2 * len(unresolved_terms))
        return round(max(0.0, min(1.0, avg_top - penalty)), 4)


def find_fk_join_paths(linked_tables: list[str], catalog: MetadataCatalog, *, max_depth: int = 4) -> list[JoinPath]:
    """Find shortest verified foreign-key join paths connecting linked_tables via BFS."""
    if len(linked_tables) < 2:
        return []

    adj: dict[str, list[tuple[str, str]]] = {}
    canonical_name: dict[str, str] = {t.qualified_name.lower(): t.qualified_name for t in catalog.tables}

    for fk in catalog.foreign_keys:
        src = f"{fk.from_schema}.{fk.from_table}"
        tgt = f"{fk.to_schema}.{fk.to_table}"
        src_k, tgt_k = src.lower(), tgt.lower()
        canonical_name.setdefault(src_k, src)
        canonical_name.setdefault(tgt_k, tgt)
        cond = f"{src}.{fk.from_column} = {tgt}.{fk.to_column}"
        adj.setdefault(src_k, []).append((tgt_k, cond))
        adj.setdefault(tgt_k, []).append((src_k, cond))

    paths: list[JoinPath] = []
    seen: set[tuple[str, str, tuple[str, ...]]] = set()
    targets = [t.lower() for t in linked_tables]
    target_set = set(targets)

    # 1. Prefer direct 1-hop FK edges between any two linked tables.
    connected_pairs: set[tuple[str, str]] = set()
    for src_k in targets:
        for nxt, cond in adj.get(src_k, []):
            if nxt in target_set and nxt != src_k:
                pair = (min(src_k, nxt), max(src_k, nxt))
                if pair in connected_pairs:
                    continue
                connected_pairs.add(pair)
                sig = (src_k, nxt, (cond,))
                if sig not in seen:
                    seen.add(sig)
                    paths.append(
                        JoinPath(
                            from_table=canonical_name.get(src_k, src_k),
                            to_table=canonical_name.get(nxt, nxt),
                            join_conditions=[cond],
                            verified_by_metadata=True,
                        )
                    )

    # 2. For any linked table not directly connected to targets[0], find shortest BFS path.
    anchor = targets[0]
    for goal in targets[1:]:
        pair = (min(anchor, goal), max(anchor, goal))

        # Do not add an alternative BFS route when another linked table
        # already connects the anchor and goal through direct FK edges.
        connected_through_linked_table = any(
            intermediate not in {anchor, goal}
            and (
                min(anchor, intermediate),
                max(anchor, intermediate),
            ) in connected_pairs
            and (
                min(intermediate, goal),
                max(intermediate, goal),
            ) in connected_pairs
            for intermediate in targets
        )

        if (
            pair in connected_pairs
            or connected_through_linked_table
            or anchor == goal
            or anchor not in adj
            or goal not in adj
        ):
            continue
        queue: deque[tuple[str, list[str]]] = deque([(anchor, [])])
        visited: set[str] = {anchor}
        found: list[str] | None = None
        while queue:
            node, conds = queue.popleft()
            if len(conds) >= max_depth:
                continue
            for nxt, cond in adj.get(node, []):
                if nxt in visited:
                    continue
                new_conds = [*conds, cond]
                if nxt == goal:
                    found = new_conds
                    break
                visited.add(nxt)
                queue.append((nxt, new_conds))
            if found is not None:
                break
        if found:
            sig = (anchor, goal, tuple(found))
            if sig not in seen:
                seen.add(sig)
                paths.append(
                    JoinPath(
                        from_table=canonical_name.get(anchor, anchor),
                        to_table=canonical_name.get(goal, goal),
                        join_conditions=found,
                        verified_by_metadata=True,
                    )
                )

    return paths
