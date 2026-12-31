"""Natural language understanding (intent classification & entity extraction)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from pydantic import BaseModel, Field

from nl2sql.contracts.upstream import ExtractedEntity, IntentType

if TYPE_CHECKING:
    from nl2sql.contracts.upstream import MetadataCatalog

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
_STOPWORDS = {
    "a", "an", "the", "of", "for", "in", "on", "at", "to", "from", "by", "with", "and", "or",
    "is", "are", "was", "were", "be", "been", "being", "am",
    "have", "has", "had", "do", "does", "did",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    "show", "me", "list", "get", "find", "give", "given", "what", "which", "who", "whom",
    "how", "many", "much", "all", "total", "sum", "average", "avg", "count",
    "max", "min", "top", "bottom", "highest", "lowest", "group", "grouped", "per", "each",
    "order", "ordered", "sort", "sorted", "limit", "where", "having", "than", "between",
    "compare", "versus", "vs", "trend", "over", "time", "report", "display", "fetch", "number",
    "select", "along", "their", "its", "whose", "including", "include", "plus", "also", "as", "well",
    "i", "we", "you", "he", "she", "they", "them", "us", "him", "her",
    "my", "our", "your", "his", "this", "that", "these", "those", "there", "here", "it",
    "more", "most", "less", "least", "only", "just", "very", "some", "any", "every", "both",
    "no", "not", "never", "ever", "without", "within", "across", "through", "into", "onto",
    "about", "around", "against", "toward", "towards", "upon", "since", "until", "while",
    "when", "if", "then", "else", "but", "yet", "so", "because", "even", "still", "already",
    "separately", "respectively", "either", "neither",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "take", "taken", "took", "taking", "make", "made", "making",
    "hold", "held", "holding", "issue", "issued", "create", "created",
    "own", "owned", "belong", "belonging", "associate", "associated",
    "correspond", "corresponding", "relate", "related", "link", "linked",
    "assign", "assigned", "maintain", "maintained", "manage", "managed",
    "responsible", "recent", "latest", "calculate", "compute", "retrieve",
    "provide", "identify", "contain", "containing", "detail", "details",
    "information", "record", "records", "value", "values", "field", "fields",
}

_KNOWN_STATUS_VALUES = {
    "active", "closed", "resolved", "open", "blocked", "pending", "approved", "rejected",
    "deposit", "withdrawal", "fraudulent", "late",
}


class NLUAnalysis(BaseModel):
    """Structured output of NLU extraction before schema linking."""

    intent: IntentType = IntentType.UNKNOWN
    entities: list[ExtractedEntity] = Field(default_factory=list)
    candidate_terms: list[str] = Field(default_factory=list)
    limit_value: int | None = None
    has_timeframe: bool = False


class NLUExtractor:
    """Deterministic intent classifier and entity extractor (model-agnostic baseline)."""

    def extract(self, question: str, catalog: "MetadataCatalog | None" = None) -> NLUAnalysis:
        text = question.strip()
        lower = text.lower()
        entities: list[ExtractedEntity] = []
        seen_entity_keys: set[tuple[str, str]] = set()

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
            add_entity(
                ExtractedEntity(
                    text=limit_match.group(1),
                    entity_type="limit",
                    normalized_value=str(limit_value),
                )
            )
            add_entity(
                ExtractedEntity(
                    text=limit_match.group(0).split()[0],
                    entity_type="sort",
                    normalized_value="asc" if "lowest" in limit_match.group(0).lower() else "desc",
                )
            )

        # 3. Temporal expressions
        has_timeframe = False
        for tm in _TIME_RANGE_RE.finditer(text):
            has_timeframe = True
            phrase = tm.group(1).strip()
            add_entity(
                ExtractedEntity(
                    text=phrase,
                    entity_type="time_range",
                    normalized_value=phrase.lower(),
                )
            )

        # 4. Quoted literals & numeric thresholds
        for qm in _QUOTED_VALUE_RE.finditer(text):
            val = qm.group(1).strip()
            add_entity(ExtractedEntity(text=val, entity_type="filter_value", normalized_value=val))

        for thm in _THRESHOLD_RE.finditer(text):
            raw_num = thm.group(1).replace("$", "").replace(",", "")
            add_entity(
                ExtractedEntity(
                    text=thm.group(0).strip(),
                    entity_type="filter_value",
                    normalized_value=raw_num,
                )
            )

        # 5. Domain status/filter keywords (baseline + catalog sample_values)
        catalog_values: set[str] = set()
        if catalog is not None:
            for tbl in catalog.tables:
                for col in tbl.columns:
                    for sv in col.sample_values:
                        s_low = str(sv).strip().lower()
                        if 1 < len(s_low) <= 32:
                            catalog_values.add(s_low)

        tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]*", text)
        for tok in tokens:
            if tok.lower() in _KNOWN_STATUS_VALUES or tok.lower() in catalog_values:
                add_entity(
                    ExtractedEntity(
                        text=tok,
                        entity_type="filter_value",
                        normalized_value=tok,
                    )
                )

        # 6. Candidate business/schema terms (unigrams & adjacent bigrams without stopwords)
        candidate_terms = self._extract_candidate_terms(tokens)
        for term in candidate_terms:
            if any(k in term for k in ("amount", "balance", "income", "salary", "score", "rate", "limit", "volume", "revenue", "exposure", "count")):
                add_entity(ExtractedEntity(text=term, entity_type="metric", normalized_value=term))

        return NLUAnalysis(
            intent=intent,
            entities=entities,
            candidate_terms=candidate_terms,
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
        if any(p in lower for p in ("show", "list", "get", "find", "display", "fetch", "give", "select ")):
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
