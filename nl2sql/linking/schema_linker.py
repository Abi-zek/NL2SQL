"""Hybrid schema linker combining catalog lexical match, vector retrieval, semantic search, and KG join paths."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
from typing import Any

from nl2sql.clients.metadata_client import CatalogMapper, MetadataServiceClient
from nl2sql.contracts.pipeline import ChunkType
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
            parts.add(tok[:-1])
        elif tok.endswith("s") and len(tok) > 3:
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


class HybridSchemaLinker:
    """Links natural-language questions to verified catalog objects using hybrid RRF ranking."""

    def __init__(
        self,
        *,
        nlu_extractor: NLUExtractor | None = None,
        retriever: SemanticContextRetriever | None = None,
        metadata_client: MetadataServiceClient | None = None,
        table_name_to_id: dict[str, int] | None = None,
        max_candidates: int = 24,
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
        analysis = nlu_analysis or self._nlu.extract(question, catalog=catalog)
        q_tokens = _normalize_tokens(question)
        normalized_question = " ".join(_TOKEN_RE.findall(question.lower()))
        id_map = {k.lower(): v for k, v in (table_name_to_id or self._table_name_to_id).items()}

        # 1. Physical catalog lexical matching (tables, columns, synonyms)
        lexical_hits = self._lexical_match(catalog, q_tokens, analysis, normalized_question=normalized_question)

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
                sem_payload = self._metadata_client.semantic_search(
                    question,
                    limit=top_k,
                    connection_id=catalog.connection_id,
                )
                semantic_hits, kg_context = CatalogMapper.map_semantic_search_response(question, sem_payload)
            except Exception:
                # Fall back cleanly to local physical catalog + vector hits.
                pass

        # 4. Fuse ranked lists via Reciprocal Rank Fusion
        fused = self._fuse_rrf(lexical_hits, vector_hits, semantic_hits)

        # Verify every fused candidate against the active (RBAC-filtered) MetadataCatalog
        table_lookup = catalog.table_lookup()
        col_map = catalog.column_names_by_table()
        all_verified: list[LinkedCandidate] = []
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
            all_verified.append(
                cand.model_copy(
                    update={
                        "schema_name": tbl.schema_name,
                        "table_name": tbl.table_name,
                        "confidence": round(min(1.0, max(0.0, entry.best_raw_conf)), 4),
                    }
                )
            )

        # Keep verified tables first and prioritize columns belonging to matched tables
        # so noisy hits from unrelated tables do not crowd out requested tables/joins.
        verified_tables = [c for c in all_verified if c.object_type == "table"]
        matched_table_keys = {f"{t.schema_name}.{t.table_name}".lower() for t in verified_tables}
        primary_cols = [
            c for c in all_verified
            if c.object_type == "column" and f"{c.schema_name}.{c.table_name}".lower() in matched_table_keys
        ]
        secondary_cols = [
            c for c in all_verified
            if c.object_type == "column" and f"{c.schema_name}.{c.table_name}".lower() not in matched_table_keys
        ]
        verified_candidates = (verified_tables + primary_cols + secondary_cols)[: self._max_candidates]

        # 5. Resolve join paths across linked tables (Java Neo4j first, FK BFS fallback)
        linked_tables = self._unique_tables(verified_candidates)
        join_paths = self._resolve_join_paths(linked_tables, catalog, id_map)
        if join_paths:
            kg_context = kg_context.model_copy(update={"verified_join_paths": join_paths})
            # Ensure intermediate bridge tables from multi-hop join paths are included
            # so downstream retrieval and SQL generation can traverse them (e.g., cards
            # bridging card_transactions -> cards -> customers).
            existing_table_keys = {t.lower() for t in linked_tables}
            for jp in join_paths:
                for cond in jp.join_conditions:
                    for ref in re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*)\.[a-zA-Z_][a-zA-Z0-9_]*", cond):
                        ref_key = ref.lower()
                        if ref_key in existing_table_keys:
                            continue
                        tbl = table_lookup.get(ref_key)
                        if tbl is not None:
                            existing_table_keys.add(ref_key)
                            verified_candidates.append(
                                LinkedCandidate(
                                    entity_text=tbl.table_name,
                                    object_type="table",
                                    schema_name=tbl.schema_name,
                                    table_name=tbl.table_name,
                                    confidence=0.80,
                                    source="knowledge_graph",
                                )
                            )

        # 6. Identify unresolved metric terms that did not link cleanly
        unresolved_terms = self._find_unresolved_metrics(analysis, verified_candidates, kg_context)
        overall_conf = self._compute_overall_confidence(verified_candidates, unresolved_terms)

        return SchemaLinkingResult(
            intent=analysis.intent,
            entities=analysis.entities,
            linked_candidates=verified_candidates,
            unresolved_terms=unresolved_terms,
            kg_context=kg_context,
            overall_confidence=overall_conf,
        )

    @staticmethod
    def _lexical_match(
        catalog: MetadataCatalog,
        q_tokens: set[str],
        analysis: NLUAnalysis,
        *,
        normalized_question: str = "",
    ) -> list[LinkedCandidate]:
        scored: list[LinkedCandidate] = []
        generic_cols = {"id", "name", "type", "status", "active_flag", "bank_id", "del_flg"}
        q_phrase = normalized_question or " ".join(sorted(q_tokens))
        for tbl in catalog.tables:
            table_text = " ".join([tbl.table_name, tbl.description, *tbl.synonyms])
            t_score = _overlap_score(q_tokens, table_text)
            tbl_name_tokens = _normalize_tokens(tbl.table_name)
            if tbl_name_tokens & q_tokens:
                t_score = max(t_score, 0.72)
            # Boost exact table name or ordered multi-word synonym match
            if tbl.table_name.lower() in q_tokens or any(
                s.lower() in q_phrase for s in tbl.synonyms if len(s) > 2
            ):
                t_score = max(t_score, 0.88)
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

            parent_boost = 0.22 if t_score >= 0.70 else (0.10 if t_score >= 0.45 else 0.0)
            for col in tbl.columns:
                col_tokens = _normalize_tokens(col.name)
                col_syn_tokens = set()
                for s in col.synonyms:
                    col_syn_tokens.update(_normalize_tokens(s))
                sample_tokens = set()
                for sv in col.sample_values:
                    sample_tokens.update(_normalize_tokens(str(sv)))

                has_exact_syn_phrase = any(
                    len(s) > 2 and s.lower() in q_phrase for s in col.synonyms
                )
                has_name_or_syn = bool((col_tokens & q_tokens) or (col_syn_tokens & q_tokens) or has_exact_syn_phrase)
                has_sample = bool(sample_tokens & q_tokens)
                if not has_name_or_syn and not has_sample:
                    continue

                if col.name.lower() in generic_cols and len(col_tokens & q_tokens) <= 1 and not has_sample and not has_exact_syn_phrase:
                    c_score = 0.42
                else:
                    col_text = " ".join([col.name, *col.synonyms, *(str(sv) for sv in col.sample_values)])
                    c_score = _overlap_score(q_tokens, col_text)
                    if col_tokens and col_tokens.issubset(q_tokens):
                        c_score = max(c_score, 0.85)
                    if has_exact_syn_phrase:
                        c_score = max(c_score, 0.86)
                    if has_sample and parent_boost > 0:
                        c_score = max(c_score, 0.72)

                # Disambiguate columns using parent table context from the natural language query
                c_score = min(0.99, c_score + parent_boost)
                if c_score >= 0.45:
                    scored.append(
                        LinkedCandidate(
                            entity_text=col.name.replace("_", " "),
                            object_type="column",
                            schema_name=tbl.schema_name,
                            table_name=tbl.table_name,
                            column_name=col.name,
                            confidence=round(c_score, 4),
                            source="metadata",
                        )
                    )

        scored.sort(key=lambda c: c.confidence, reverse=True)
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
        # Deterministic BFS shortest-path resolution over verified catalog ForeignKeyRelations.
        return find_fk_join_paths(linked_tables, catalog)

    @staticmethod
    def _find_unresolved_metrics(
        analysis: NLUAnalysis,
        verified: list[LinkedCandidate],
        kg_context: KnowledgeGraphContext,
    ) -> list[str]:
        if not analysis.entities and not analysis.candidate_terms:
            return []
        matched_tokens: set[str] = set()
        for c in verified:
            matched_tokens.update(_normalize_tokens(c.entity_text))
            matched_tokens.update(_normalize_tokens(c.table_name))
            if c.column_name:
                matched_tokens.update(_normalize_tokens(c.column_name))
        for m in kg_context.metrics:
            matched_tokens.update(_normalize_tokens(m.name))
        for term in kg_context.glossary_terms:
            matched_tokens.update(_normalize_tokens(term))

        unresolved: list[str] = []
        seen_unresolved: set[str] = set()
        for ent in analysis.entities:
            if ent.entity_type != "metric":
                continue
            ent_tokens = _normalize_tokens(ent.text)
            if ent_tokens and not (ent_tokens & matched_tokens):
                low = ent.text.lower()
                if low not in seen_unresolved:
                    seen_unresolved.add(low)
                    unresolved.append(ent.text)

        # Also flag unlinked multi-word candidate business phrases (e.g., "account holders")
        # so requested projections/entities are not silently dropped downstream.
        non_metric_tokens: set[str] = set()
        for ent in analysis.entities:
            if ent.entity_type in {"filter_value", "time_range", "limit", "sort"}:
                non_metric_tokens.update(_normalize_tokens(ent.text))

        for term in analysis.candidate_terms:
            if " " not in term:
                continue
            term_tokens = _normalize_tokens(term)
            if not term_tokens:
                continue
            if term_tokens & matched_tokens or term_tokens & non_metric_tokens:
                continue
            if any(term_tokens & _normalize_tokens(u) for u in unresolved):
                continue
            low = term.lower()
            if low not in seen_unresolved:
                seen_unresolved.add(low)
                unresolved.append(term)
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
        if pair in connected_pairs or anchor == goal or anchor not in adj or goal not in adj:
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
