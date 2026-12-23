"""Natural language understanding (intent classification & entity extraction)."""

from __future__ import annotations

from typing import TYPE_CHECKING
import re
from pydantic import BaseModel, Field

from nl2sql.contracts.upstream import ExtractedEntity, IntentType

if TYPE_CHECKING:
    from nl2sql.contracts.pipeline import ResolvedClarification

_TOP_LIMIT_RE = re.compile(r"\b(?:top|first|limit|highest|lowest)\s+(\d+)\b", re.IGNORECASE)
_TIME_RANGE_RE = re.compile(
    r"\b("
    r"last\s+\d+\s+(?:day|days|week|weeks|month|months|quarter|quarters|year|years)"
    r"|this\s+(?:week|month|quarter|year)"
    r"|last\s+(?:week|month|quarter|year)"
    r"|past\s+(?:week|month|quarter|year)"
    r"|monthly|quarterly|yearly|annually|daily|weekly"
    r"|ytd|qtd|mtd"
    r"|in\s+20\d{2}|during\s+20\d{2}|between\s+20\d{2}\s+and\s+20\d{2}"
    r")\b",
    re.IGNORECASE,
)
_QUOTED_VALUE_RE = re.compile(r"['\"]([^'\"]{1,64})['\"]")
_THRESHOLD_RE = re.compile(
    r"\b(?:greater\s+than|more\s+than|above|over|exceeding|at\s+least|less\s+than|below|under)\s+"
    r"(\$?\d+(?:,\d{3})*(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_EXPLICIT_DATE_RE = re.compile(
    r"\b(?:after|before|since|until|from|on)\s+"
    r"(\d{4}-\d{2}-\d{2}|\d{1,2}\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4})\b",
    re.IGNORECASE,
)
_GROUP_BY_RE = re.compile(
    r"\b(?:grouped\s+by|group\s+by|for\s+each|per|(?<!ordered\s)(?<!sorted\s)(?<!order\s)(?<!sort\s)by)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,48}?)"
    r"(?=\s+(?:ordered|sorted|order|sort|where|having|with|limit|top|in|during|between|after|before|since|from|until|and\s+where)\b|[.,;]|$)",
    re.IGNORECASE,
)
_SORT_BY_RE = re.compile(
    r"\b(?:ordered\s+by|sorted\s+by|order\s+by|sort\s+by)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,48}?)"
    r"(?:\s+(asc|ascending|desc|descending))?"
    r"(?=\s+(?:where|having|with|limit|top|grouped|group)\b|[.,;]|$)",
    re.IGNORECASE,
)
_AGG_METRIC_RE = re.compile(
    r"\b(total\s+number\s+of|number\s+of|count\s+of|sum\s+of|average\s+of|avg\s+of|total|average|avg|maximum|max|minimum|min|count)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,40}?)"
    r"(?=\s+(?:grouped|group|by|per|for|where|having|with|ordered|sorted|order|sort|limit|in|after|before|since|from|until)\b|[.,;]|$)",
    re.IGNORECASE,
)
_ENTITY_PHRASE_RE = re.compile(
    r"\b(?:number\s+of|total|all|for\s+each|each|from|for|list|show|find|get|display|fetch)\s+"
    r"(?:the\s+|all\s+)?([A-Za-z][A-Za-z0-9_]{2,32})\b",
    re.IGNORECASE,
)
_STOPWORDS = {
    "a", "an", "the", "of", "for", "in", "on", "at", "to", "from", "by", "with", "and", "or",
    "is", "are", "was", "were", "be", "show", "me", "list", "get", "find", "give", "what",
    "which", "who", "how", "many", "much", "all", "total", "sum", "average", "avg", "count",
    "max", "min", "top", "bottom", "highest", "lowest", "group", "grouped", "per", "each",
    "order", "ordered", "sort", "sorted", "limit", "where", "having", "than", "between",
    "compare", "versus", "vs", "trend", "over", "time", "report", "display", "fetch", "number",
    "asc", "ascending", "desc", "descending",
}

_KNOWN_STATUS_VALUES = {
    "active", "closed", "resolved", "open", "blocked", "pending", "approved", "rejected",
    "deposit", "withdrawal", "fraudulent", "late",
}
_METRIC_KEYWORDS = (
    "amount", "balance", "income", "salary", "score", "rate",
    "limit", "volume", "revenue", "exposure", "count", "percentage",
)


class NLUAnalysis(BaseModel):
    """Structured output of NLU extraction before schema linking."""

    intent: IntentType = IntentType.UNKNOWN
    entities: list[ExtractedEntity] = Field(default_factory=list)
    candidate_terms: list[str] = Field(default_factory=list)
    business_entities: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    grouping: list[str] = Field(default_factory=list)
    sorting: list[str] = Field(default_factory=list)
    time_constraints: list[str] = Field(default_factory=list)
    explicit_requirements: list[str] = Field(default_factory=list)
    limit_value: int | None = None
    has_timeframe: bool = False


class NLUExtractor:
    """Deterministic intent classifier and entity extractor (model-agnostic baseline)."""

    def extract(self, question: str) -> NLUAnalysis:
        text = question.strip()
        lower = text.lower()
        entities: list[ExtractedEntity] = []
        seen_entity_keys: set[tuple[str, str]] = set()
        business_entities: list[str] = []
        dimensions: list[str] = []
        metrics: list[str] = []
        filters: list[str] = []
        grouping: list[str] = []
        sorting: list[str] = []
        time_constraints: list[str] = []
        explicit_requirements: list[str] = []

        def add_unique(target: list[str], value: str) -> None:
            clean = " ".join(value.strip().split())
            if clean and clean.lower() not in {v.lower() for v in target}:
                target.append(clean)

        def add_entity(ent: ExtractedEntity) -> None:
            key = (ent.entity_type, ent.text.lower())
            if key not in seen_entity_keys:
                seen_entity_keys.add(key)
                entities.append(ent)

        # 1. Intent classification (ordered by specificity)
        intent = self._classify_intent(lower)

        # 2. Top-N / limit extraction
        limit_value: int | None = None
        limit_match = _TOP_LIMIT_RE.search(text)
        if limit_match:
            limit_value = int(limit_match.group(1))
            add_unique(explicit_requirements, f"limit {limit_value}")
            add_entity(
                ExtractedEntity(
                    text=limit_match.group(1),
                    entity_type="limit",
                    normalized_value=str(limit_value),
                )
            )
            direction = "asc" if "lowest" in limit_match.group(0).lower() else "desc"
            add_unique(sorting, f"{limit_match.group(0).split()[0]} ({direction})")
            add_entity(
                ExtractedEntity(
                    text=limit_match.group(0).split()[0],
                    entity_type="sort",
                    normalized_value=direction,
                )
            )

        # 3. Temporal expressions & explicit date constraints
        has_timeframe = False
        for tm in _TIME_RANGE_RE.finditer(text):
            has_timeframe = True
            phrase = tm.group(1).strip()
            add_unique(time_constraints, phrase)
            add_entity(
                ExtractedEntity(
                    text=phrase,
                    entity_type="time_range",
                    normalized_value=phrase.lower(),
                )
            )
        for dm in _EXPLICIT_DATE_RE.finditer(text):
            has_timeframe = True
            phrase = dm.group(0).strip()
            add_unique(time_constraints, phrase)
            add_unique(filters, phrase)
            add_entity(
                ExtractedEntity(
                    text=dm.group(1).strip(),
                    entity_type="time_range",
                    normalized_value=dm.group(1).strip(),
                )
            )

        # 4. Quoted literals & numeric thresholds
        for qm in _QUOTED_VALUE_RE.finditer(text):
            val = qm.group(1).strip()
            add_unique(filters, val)
            add_entity(ExtractedEntity(text=val, entity_type="filter_value", normalized_value=val))

        for thm in _THRESHOLD_RE.finditer(text):
            raw_num = thm.group(1).replace("$", "").replace(",", "")
            add_unique(filters, thm.group(0).strip())
            add_entity(
                ExtractedEntity(
                    text=thm.group(0).strip(),
                    entity_type="filter_value",
                    normalized_value=raw_num,
                )
            )

        # 5. Domain status/filter keywords (preserve case cue when present)
        tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]*", text)
        for tok in tokens:
            if tok.lower() in _KNOWN_STATUS_VALUES:
                add_unique(filters, tok)
                add_entity(
                    ExtractedEntity(
                        text=tok,
                        entity_type="filter_value",
                        normalized_value=tok,
                    )
                )

        # 6. Grouping & dimensions (e.g. "grouped by city", "by branch state")
        for gm in _GROUP_BY_RE.finditer(text):
            raw_dim = gm.group(1).strip()
            for part in re.split(r"\s*,\s*|\s+and\s+", raw_dim):
                clean_dim = " ".join(
                    t for t in part.strip().split() if t.lower() not in {"the", "a", "an", "each"}
                )
                if not clean_dim or clean_dim.lower() in _STOPWORDS:
                    continue
                if clean_dim.lower() in {"month", "year", "week", "day", "quarter"}:
                    add_unique(time_constraints, f"by {clean_dim.lower()}")
                add_unique(dimensions, clean_dim)
                add_unique(grouping, clean_dim)
                add_unique(explicit_requirements, f"group by {clean_dim}")
                add_entity(
                    ExtractedEntity(
                        text=clean_dim,
                        entity_type="dimension",
                        normalized_value=clean_dim.lower(),
                    )
                )

        # 7. Explicit sorting (e.g. "ordered by customer count descending")
        for sm in _SORT_BY_RE.finditer(text):
            sort_expr = sm.group(1).strip()
            raw_dir = (sm.group(2) or "asc").lower()
            norm_dir = "desc" if raw_dir.startswith("desc") else "asc"
            add_unique(sorting, f"{sort_expr} {norm_dir}")
            add_unique(explicit_requirements, f"order by {sort_expr} {norm_dir}")
            add_entity(
                ExtractedEntity(
                    text=sort_expr,
                    entity_type="sort",
                    normalized_value=norm_dir,
                )
            )

        # 8. Aggregation metrics (e.g. "total number of customers")
        for am in _AGG_METRIC_RE.finditer(text):
            agg_op = " ".join(am.group(1).lower().split())
            target = " ".join(t for t in am.group(2).strip().split() if t.lower() not in {"the", "a", "an"})
            if not target or target.lower() in _STOPWORDS:
                continue
            metric_phrase = f"{agg_op} {target}"
            add_unique(metrics, metric_phrase)
            add_entity(
                ExtractedEntity(
                    text=metric_phrase,
                    entity_type="metric",
                    normalized_value=metric_phrase.lower(),
                )
            )
            # If the aggregation target is a business entity (e.g. "total number of customers"), record it
            target_tokens = [t for t in target.split() if t.lower() not in _STOPWORDS]
            if target_tokens and not any(k in target.lower() for k in _METRIC_KEYWORDS):
                ent_name = target_tokens[-1]
                add_unique(business_entities, ent_name)
                add_entity(
                    ExtractedEntity(
                        text=ent_name,
                        entity_type="table",
                        normalized_value=ent_name.lower(),
                    )
                )

        # 9. Business entities from noun phrases
        for em in _ENTITY_PHRASE_RE.finditer(text):
            cand = em.group(1).strip()
            if cand.lower() in _STOPWORDS or cand.lower() in _KNOWN_STATUS_VALUES:
                continue
            if any(k in cand.lower() for k in _METRIC_KEYWORDS):
                continue
            add_unique(business_entities, cand)
            add_entity(
                ExtractedEntity(
                    text=cand,
                    entity_type="table",
                    normalized_value=cand.lower(),
                )
            )

        # 10. Candidate business/schema terms (unigrams & adjacent bigrams without stopwords)
        candidate_terms = self._extract_candidate_terms(tokens)
        for term in candidate_terms:
            if any(k in term for k in _METRIC_KEYWORDS):
                add_unique(metrics, term)
                add_entity(ExtractedEntity(text=term, entity_type="metric", normalized_value=term))

        # 11. Metadata-neutral attribute phrases.  Preserve requested dimensions/attributes
        # and owning business nouns without assuming that a particular table or column exists.
        for match in re.finditer(
            r"\b([A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*)?)\s+(id|code)\b",
            text,
            re.IGNORECASE,
        ):
            attribute = " ".join(match.group(0).strip().split())
            owner_candidate = match.group(1).strip().lower()
            add_unique(dimensions, attribute)
            add_unique(explicit_requirements, f"requested attribute: {attribute}")
            add_entity(
                ExtractedEntity(
                    text=attribute,
                    entity_type="dimension",
                    normalized_value=attribute.lower(),
                )
            )
            if owner_candidate not in _STOPWORDS:
                add_unique(business_entities, owner_candidate)
                add_entity(
                    ExtractedEntity(
                        text=owner_candidate,
                        entity_type="table",
                        normalized_value=owner_candidate.lower(),
                    )
                )

        return NLUAnalysis(
            intent=intent,
            entities=entities,
            candidate_terms=candidate_terms,
            business_entities=business_entities,
            dimensions=dimensions,
            metrics=metrics,
            filters=filters,
            grouping=grouping,
            sorting=sorting,
            time_constraints=time_constraints,
            explicit_requirements=explicit_requirements,
            limit_value=limit_value,
            has_timeframe=has_timeframe,
        )

    @staticmethod
    def _classify_intent(lower: str) -> IntentType:
        if any(p in lower for p in ("monthly", "quarterly", "yearly", "daily", "weekly", "trend", "over time", "by month", "by year")):
            return IntentType.TREND
        if any(p in lower for p in ("compare", " versus ", " vs ", "difference between")):
            return IntentType.COMPARISON
        if _TOP_LIMIT_RE.search(lower) or any(p in lower for p in ("highest", "lowest", "bottom ", "rank ", "most ", "least ")):
            return IntentType.RANKING
        if any(p in lower for p in ("grouped by", "group by", " per ", " by ", "for each", "breakdown")):
            return IntentType.GROUPING
        if any(p in lower for p in ("total", "sum", "average", "avg", "count", "how many", "maximum", "minimum")):
            return IntentType.AGGREGATION
        if any(p in lower for p in ("where", "greater than", "less than", "more than", "above", "below", "between", "only ")):
            return IntentType.FILTERING
        if any(p in lower for p in ("show", "list", "get", "find", "display", "fetch", "give")):
            return IntentType.RETRIEVAL
        return IntentType.UNKNOWN

    @staticmethod
    def _extract_candidate_terms(tokens: list[str]) -> list[str]:
        terms: list[str] = []
        seen: set[str] = set()
        filtered = [t.lower() for t in tokens if t.lower() not in _STOPWORDS and len(t) > 1]

        for i in range(len(filtered) - 1):
            bigram = f"{filtered[i]} {filtered[i + 1]}"
            if bigram not in seen:
                seen.add(bigram)
                terms.append(bigram)

        for tok in filtered:
            if tok not in seen:
                seen.add(tok)
                terms.append(tok)

        return terms

    @staticmethod
    def apply_clarification_constraints(
        analysis: NLUAnalysis,
        resolved_clarifications: list[ResolvedClarification],
    ) -> NLUAnalysis:
        """Integrate resolved clarification constraints into structured NLUAnalysis without losing original constraints."""
        if not resolved_clarifications:
            return analysis

        entities = list(analysis.entities)
        seen_entity_keys = {(e.entity_type, e.text.lower()) for e in entities}
        business_entities = list(analysis.business_entities)
        dimensions = list(analysis.dimensions)
        metrics = list(analysis.metrics)
        filters = list(analysis.filters)
        grouping = list(analysis.grouping)
        sorting = list(analysis.sorting)
        time_constraints = list(analysis.time_constraints)
        explicit_requirements = list(analysis.explicit_requirements)
        has_timeframe = analysis.has_timeframe

        def add_unique(target: list[str], value: str) -> None:
            clean = " ".join(value.strip().split())
            if clean and clean.lower() not in {v.lower() for v in target}:
                target.append(clean)

        def add_entity(ent: ExtractedEntity) -> None:
            key = (ent.entity_type, ent.text.lower())
            if key not in seen_entity_keys:
                seen_entity_keys.add(key)
                entities.append(ent)

        for rc in resolved_clarifications:
            if not rc.is_resolved:
                continue
            constraint = rc.applied_constraint.strip()
            if constraint.startswith("time_range:"):
                val = constraint.split(":", 1)[1].strip()
                if val:
                    has_timeframe = True
                    add_unique(time_constraints, val)
                    add_unique(explicit_requirements, f"timeframe: {val}")
                    add_entity(ExtractedEntity(text=val, entity_type="time_range", normalized_value=val.lower()))
            elif constraint.startswith("aggregation:"):
                val = constraint.split(":", 1)[1].strip()
                if val:
                    add_unique(explicit_requirements, f"aggregation: {val}")
            elif constraint.startswith("metric:"):
                val = constraint.split(":", 1)[1].strip()
                if val:
                    add_unique(metrics, val)
                    add_unique(explicit_requirements, f"metric '{rc.term or val}': {val}")
                    add_entity(ExtractedEntity(text=val, entity_type="metric", normalized_value=val.lower()))
            elif constraint.startswith("scope:"):
                val = constraint.split(":", 1)[1].strip()
                if val:
                    add_unique(explicit_requirements, f"clarified scope: {val}")

            for tbl in rc.resolved_tables:
                bare_tbl = tbl.split(".")[-1]
                add_unique(business_entities, bare_tbl)
                add_entity(ExtractedEntity(text=tbl, entity_type="table", normalized_value=tbl.lower()))

            for col in rc.resolved_columns:
                add_entity(ExtractedEntity(text=col, entity_type="column", normalized_value=col.lower()))
                add_unique(explicit_requirements, f"resolved '{rc.term or col}': {col}")

        return analysis.model_copy(
            update={
                "entities": entities,
                "business_entities": business_entities,
                "dimensions": dimensions,
                "metrics": metrics,
                "filters": filters,
                "grouping": grouping,
                "sorting": sorting,
                "time_constraints": time_constraints,
                "explicit_requirements": explicit_requirements,
                "has_timeframe": has_timeframe,
            }
        )
