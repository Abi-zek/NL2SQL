"""Natural language understanding (intent classification & entity extraction)."""

from __future__ import annotations

import logging
import re
from threading import Lock
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from nl2sql.contracts.upstream import ExtractedEntity, IntentType
from nl2sql.nlu.grammar import (
    AggregationOperator,
    GrammarFacts,
    GrammarParserUnavailable,
    PrepositionRole,
    SemanticPhrase,
    interpret_grammar,
    is_metric_word,
    parse_english,
)

if TYPE_CHECKING:
    from nl2sql.contracts.pipeline import ResolvedClarification

_TOP_LIMIT_RE = re.compile(r"\b(?:top|bottom|first|last|limit)\s+(\d+)\b", re.IGNORECASE)
_TIME_RANGE_RE = re.compile(
    r"\b("
    r"(?:last|past|previous|this|next)\s+\d+\s+(?:day|days|week|weeks|month|months|quarter|quarters|year|years)"
    r"|this\s+(?:week|month|quarter|year)"
    r"|last\s+(?:week|month|quarter|year)"
    r"|past\s+(?:week|month|quarter|year)"
    r"|previous\s+(?:week|month|quarter|year)"
    r"|monthly|quarterly|yearly|annually|daily|weekly"
    r"|ytd|qtd|mtd"
    r"|in\s+20\d{2}|during\s+20\d{2}"
    r"|between\s+(?:20\d{2}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+\s+20\d{2}|20\d{2})"
    r"\s+and\s+(?:20\d{2}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+\s+20\d{2}|20\d{2})"
    r"|from\s+(?:20\d{2}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+\s+20\d{2}|20\d{2})"
    r"\s+to\s+(?:20\d{2}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]+\s+20\d{2}|20\d{2})"
    r"|(?:january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+20\d{2}\s+(?:to|through|-)\s+"
    r"(?:january|february|march|april|may|june|july|august|september|october|"
    r"november|december)\s+20\d{2}"
    r"|20\d{2}\s+(?:to|through|-)\s+20\d{2}"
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
    r"\b(?:grouped\s+by|group\s+by|per)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,48}?)"
    r"(?=\s+(?:ordered|sorted|order|sort|asc|ascending|desc|descending|where|having|with|limit|top|in|during|between|after|before|since|from|until|and\s+where)\b|[.,;]|$)",
    re.IGNORECASE,
)
_SORT_BY_RE = re.compile(
    r"\b(?:ordered\s+by|sorted\s+by|order\s+by|sort\s+by)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,48}?)"
    r"(?:\s+(asc|ascending|desc|descending))?"
    r"(?=\s+(?:where|having|with|limit|top|grouped|group)\b|[.,;]|$)",
    re.IGNORECASE,
)
_BARE_SORT_BY_RE = re.compile(
    r"\bby\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,48}?)"
    r"\s+(asc|ascending|desc|descending)\b"
    r"(?:\s+(?:where|having|with|limit|top|grouped|group)\b|[.,;]|$)",
    re.IGNORECASE,
)
_AGG_METRIC_RE = re.compile(
    r"\b(total\s+number\s+of|number\s+of|count\s+of|sum\s+of|average\s+of|avg\s+of|total|totals|average|avg|maximum|max|minimum|min|count)\s+"
    r"([A-Za-z][A-Za-z0-9_ ]{1,40}?)"
    r"(?=\s+(?:grouped|group|by|per|for|where|having|with|ordered|sorted|order|sort|limit|in|after|before|since|from|until)\b|[.,;]|$)",
    re.IGNORECASE,
)
_ENTITY_PHRASE_RE = re.compile(
    r"\b(?:number\s+of|total|all|for\s+each|from|for|list|show|shows|find|get|display|fetch)\s+"
    r"(?:(?:the|all|each)\s+)?([A-Za-z][A-Za-z0-9_]{2,32})\b",
    re.IGNORECASE,
)
_STOPWORDS = {
    "a", "an", "the", "of", "for", "in", "on", "at", "to", "from", "by", "with", "and", "or",
    "is", "are", "was", "were", "be", "show", "shows", "me", "list", "get", "find", "give", "what",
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
_ATTRIBUTE_RE = re.compile(
    r"(?<![\'?])\b([A-Za-z][A-Za-z0-9_]*(?:\s+[A-Za-z][A-Za-z0-9_]*)?)\s+(id|code|name)\b",
    re.IGNORECASE,
)
_FALLBACK_LOGGER = logging.getLogger(__name__)
_FALLBACK_LOG_LOCK = Lock()
_FALLBACK_LOGGED = False


class NLUAttributeOwnershipHint(BaseModel):
    """Grammatical evidence identifying the owner of an attribute."""

    attribute: str
    owner: str
    evidence: str
    confidence: float = Field(ge=0.0, le=1.0)


class NLUAnalysis(BaseModel):
    """Structured output of NLU extraction before schema linking."""

    intent: IntentType = IntentType.UNKNOWN
    entities: list[ExtractedEntity] = Field(default_factory=list)
    candidate_terms: list[str] = Field(default_factory=list)
    business_entities: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    ownership_hints: list[NLUAttributeOwnershipHint] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    grouping: list[str] = Field(default_factory=list)
    sorting: list[str] = Field(default_factory=list)
    time_constraints: list[str] = Field(default_factory=list)
    explicit_requirements: list[str] = Field(default_factory=list)
    universal_constraints: list[str] = Field(default_factory=list)
    negative_existence_constraints: list[str] = Field(default_factory=list)
    limit_value: int | None = None
    has_timeframe: bool = False


class NLUExtractor:
    """Merge grammar-derived semantics with deterministic extraction."""

    def __init__(self, *, require_grammar: bool = False) -> None:
        self.require_grammar = require_grammar

    def extract(self, question: str) -> NLUAnalysis:
        try:
            facts = interpret_grammar(parse_english(question.strip()), _METRIC_KEYWORDS)
        except GrammarParserUnavailable as exc:
            if self.require_grammar:
                raise
            self._warn_fallback_once(str(exc))
            return self._extract_regex(question)

        analysis = self._extract_regex(question, facts)
        return self._merge_grammar_analysis(question, analysis, facts)

    @staticmethod
    def _warn_fallback_once(message: str) -> None:
        global _FALLBACK_LOGGED
        with _FALLBACK_LOG_LOCK:
            if _FALLBACK_LOGGED:
                return
            _FALLBACK_LOGGED = True
        _FALLBACK_LOGGER.warning(
            "%s Using deterministic rule-based NLU extraction.", message
        )

    @staticmethod
    def _same_phrase(left: str, right: str) -> bool:
        def normalize(value: str) -> tuple[str, ...]:
            words = re.findall(r"[a-z0-9_]+", value.lower())
            normalized = []
            for word in words:
                if word.endswith("ies") and len(word) > 4:
                    word = f"{word[:-3]}y"
                elif word.endswith(("ches", "shes", "sses", "xes", "zes")):
                    word = word[:-2]
                elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
                    word = word[:-1]
                normalized.append(word)
            return tuple(normalized)

        return normalize(left) == normalize(right)

    @staticmethod
    def _overlaps(start: int, end: int, other_start: int, other_end: int) -> bool:
        return start < other_end and other_start < end

    @staticmethod
    def _regex_aggregation_operator(prefix: str) -> AggregationOperator:
        prefix = " ".join(prefix.lower().split())
        if "number" in prefix or "count" in prefix:
            return AggregationOperator.COUNT
        if "average" in prefix or "avg" in prefix:
            return AggregationOperator.AVG
        if "maximum" in prefix or re.search(r"\bmax\b", prefix):
            return AggregationOperator.MAX
        if "minimum" in prefix or re.search(r"\bmin\b", prefix):
            return AggregationOperator.MIN
        return AggregationOperator.SUM

    def _merge_grammar_analysis(
        self,
        question: str,
        base: NLUAnalysis,
        facts: GrammarFacts,
    ) -> NLUAnalysis:
        text = question.strip()
        lower = text.lower()
        entities = [
            entity for entity in base.entities
            if entity.entity_type in {"filter_value", "time_range", "limit"}
        ]
        business_entities: list[str] = []
        dimensions: list[str] = []
        metrics: list[str] = []
        grammar_filters: list[tuple[str, str, str]] = []
        grammar_filter_values: list[str] = []
        for fact in facts.filters:
            if (
                fact.attribute is not None
                and fact.operator is not None
                and fact.value is not None
            ):
                attribute = " ".join(
                    re.findall(r"[a-z0-9_]+", fact.attribute.normalized)
                )
                value = " ".join(
                    re.findall(r"[a-z0-9_]+", fact.value.normalized)
                )
                operator = fact.operator
                grammar_filters.append((attribute, operator, value))
                grammar_filter_values.append(value)

        def normalized_filter_key(expression: str) -> tuple[str, str, str] | None:
            operators = {
                ">=": ">=", "<=": "<=", "!=": "!=", ">": ">", "<": "<", "=": "=",
                "greater than": ">", "more than": ">", "above": ">", "over": ">",
                "less than": "<", "below": "<", "under": "<", "at least": ">=",
            }
            operator_alternatives = []
            for item in sorted(operators, key=len, reverse=True):
                if re.fullmatch(r"[!<>=]+", item):
                    operator_alternatives.append(re.escape(item))
                else:
                    operator_alternatives.append(
                        r"(?<!\w)" + re.escape(item) + r"(?!\w)"
                    )
            operator_pattern = "|".join(operator_alternatives)
            match = re.match(
                r"^\s*(.*?)\s*(" + operator_pattern + r")\s*(.*?)\s*$",
                expression,
                re.IGNORECASE,
            )
            if match is None:
                return None
            attribute = " ".join(
                re.findall(r"[a-z0-9_]+", match.group(1).lower())
            )
            operator_text = match.group(2).lower()
            operator = operators[operator_text]
            value = " ".join(
                re.findall(r"[a-z0-9_]+", match.group(3).lower())
            )
            if not attribute or not value:
                return None
            return attribute, operator, value

        filters: list[str] = []
        for value in base.filters:
            standalone_value = value.strip().lower()
            if (
                standalone_value
                and standalone_value in grammar_filter_values
                and not normalized_filter_key(value)
            ):
                continue
            if not any(
                normalized_filter_key(value) == grammar_key
                for grammar_key in grammar_filters
            ):
                clean = " ".join(value.strip().split())
                if clean and clean.lower() not in {item.lower() for item in filters}:
                    filters.append(clean)
        grouping: list[str] = []
        universal_constraints = list(facts.universal_constraints)
        negative_existence_constraints = list(
            facts.negative_existence_constraints
        )
        time_constraints = list(base.time_constraints)
        explicit_requirements = [
            item for item in base.explicit_requirements
            if item.lower().startswith("limit ")
        ]
        def add_unique(target: list[str], value: str) -> None:
            clean = " ".join(value.strip().split())
            if clean and not any(self._same_phrase(clean, existing) for existing in target):
                target.append(clean)

        def add_entity(
            value: str,
            entity_type: str,
            normalized_value: str | None = None,
        ) -> None:
            clean = " ".join(value.strip().split())
            normalized = normalized_value
            if normalized is None and entity_type != "sort":
                normalized = clean.lower()
            if not clean:
                return
            if not any(
                entity.entity_type == entity_type
                and self._same_phrase(
                    entity.normalized_value or entity.text,
                    normalized or clean,
                )
                for entity in entities
            ):
                entities.append(
                    ExtractedEntity(
                        text=clean,
                        entity_type=entity_type,
                        normalized_value=normalized,
                    )
                )

        def has_semantic_overlap(
            start: int,
            end: int,
            phrases: tuple[SemanticPhrase, ...],
        ) -> bool:
            return any(
                self._overlaps(start, end, phrase.start_char, phrase.end_char)
                for phrase in phrases
            )

        def overlaps_non_request_role(start: int, end: int) -> bool:
            return any(
                fact.role in {
                    PrepositionRole.AGENT,
                    PrepositionRole.FILTER,
                    PrepositionRole.GROUPING,
                    PrepositionRole.SORTING,
                }
                and self._overlaps(
                    start,
                    end,
                    fact.phrase.start_char,
                    fact.phrase.end_char,
                )
                for fact in facts.prepositions
            )

        sort_clause_starts = [
            match.start()
            for match in re.finditer(
                r"\b(?:sorted|ordered|order|sort)\s+by\b",
                text,
                re.IGNORECASE,
            )
        ]
        bare_sort_clause = re.search(
            r"\bby\s+[A-Za-z][A-Za-z0-9_ ]{1,48}\s+(?:asc|ascending|desc|descending)\b",
            text,
            re.IGNORECASE,
        )
        if bare_sort_clause is not None:
            sort_clause_starts.append(bare_sort_clause.start())

        independently_requested_attributes: list[str] = [
            phrase.text for phrase in facts.attributes
            if not sort_clause_starts or phrase.start_char < min(sort_clause_starts)
        ]
        for match in _ATTRIBUTE_RE.finditer(text):
            if not sort_clause_starts or match.start() < min(sort_clause_starts):
                add_unique(
                    independently_requested_attributes,
                    " ".join(
                        word for word in match.group(0).split()
                        if word.lower() not in {
                            "each", "every", "the", "a", "an",
                            "his", "her", "their", "its",
                        }
                    ),
                )

        # Grammar entities augment the regex candidates; neither source chooses a schema object.
        for phrase in facts.business_entities:
            add_unique(business_entities, phrase.text)
        for ranking in facts.ranking:
            if ranking.target is not None:
                add_unique(business_entities, ranking.target.text)
        for candidate in _ENTITY_PHRASE_RE.finditer(text):
            value = candidate.group(1).strip()
            if value.lower() in _STOPWORDS or value.lower() in _KNOWN_STATUS_VALUES:
                continue
            if value.lower() in {"their", "his", "her", "its", "my", "your", "our"}:
                continue
            if has_semantic_overlap(
                candidate.start(1),
                candidate.end(1),
                (*facts.metrics, *facts.attributes),
            ):
                continue
            if any(
                fact.role in {PrepositionRole.AGENT, PrepositionRole.SORTING}
                and self._overlaps(
                    candidate.start(1),
                    candidate.end(1),
                    fact.phrase.start_char,
                    fact.phrase.end_char,
                )
                for fact in facts.prepositions
            ):
                continue
            add_unique(business_entities, value)

        # Remove attribute-like regex matches that are grammatically sorting/agent/filter phrases.
        sort_facts = list(facts.sorting)
        for match in _ATTRIBUTE_RE.finditer(text):
            span = (match.start(), match.end())
            obstructed = any(
                fact.role in {
                    PrepositionRole.SORTING,
                    PrepositionRole.AGENT,
                    PrepositionRole.FILTER,
                }
                and self._overlaps(*span, fact.phrase.start_char, fact.phrase.end_char)
                for fact in facts.prepositions
            )
            obstructed = obstructed or any(
                self._overlaps(*span, fact.start_char, fact.end_char)
                for fact in sort_facts
            )
            if obstructed:
                continue
            attribute = " ".join(
                word for word in match.group(0).split()
                if word.lower() not in {
                    "each", "every", "the", "a", "an", "his", "her", "their", "its"
                }
            )
            owner = " ".join(
                word for word in match.group(1).split()
                if word.lower() not in {
                    "each", "every", "the", "a", "an", "his", "her", "their", "its"
                }
            )
            if not attribute or not owner:
                continue
            add_unique(dimensions, attribute)
            add_unique(business_entities, owner)
            add_unique(explicit_requirements, f"requested attribute: {attribute}")
            add_entity(attribute, "dimension")
            add_entity(owner, "table")

        # Preserve explicit ownership as a combined attribute phrase.
        # Avoid also emitting the unqualified attribute (e.g. "name").
        owned_attribute_heads = set()
        for hint in facts.ownership_hints:
            attribute = hint.attribute.text.strip()
            owner = hint.owner.text.strip()
            if not attribute or not owner:
                continue

            owned_attribute_heads.add(attribute.lower())
            owned_phrase = f"{owner} {attribute}"

            add_unique(dimensions, owned_phrase)
            add_unique(explicit_requirements, f"requested attribute: {owned_phrase}")
            add_entity(owned_phrase, "dimension", owned_phrase.lower())
            add_unique(business_entities, owner)
            add_entity(owner, "table")

        for phrase in facts.attributes:
            if phrase.text.strip().lower() in owned_attribute_heads:
                continue
            add_unique(dimensions, phrase.text)
            add_unique(explicit_requirements, f"requested attribute: {phrase.text}")
            add_entity(phrase.text, "dimension", phrase.normalized)

        # Only explicit group/per wording is recovered without dependency evidence.
        for phrase in facts.grouping:
            add_unique(grouping, phrase.text)
        for match in _GROUP_BY_RE.finditer(text):
            raw = match.group(1).strip()
            for part in re.split(r"\s*,\s*|\s+and\s+", raw):
                cleaned = " ".join(
                    word for word in part.split()
                    if word.lower() not in {"the", "a", "an", "each"}
                )
                if cleaned and cleaned.lower() not in _STOPWORDS:
                    add_unique(grouping, cleaned)
        for value in grouping:
            add_unique(dimensions, value)
            add_unique(explicit_requirements, f"group by {value}")
            add_entity(value, "dimension")

        # Merge grammar and regex aggregations by source span and operation.
        aggregations: list[tuple[AggregationOperator, str, int, int]] = []
        for fact in facts.aggregations:
            aggregations.append(
                (fact.operation, fact.target.text, fact.start_char, fact.end_char)
            )
        for match in _AGG_METRIC_RE.finditer(text):
            target = " ".join(
                word for word in match.group(2).strip().split()
                if word.lower() not in {"the", "a", "an"}
            )
            if not target:
                continue
            operation = self._regex_aggregation_operator(match.group(1))
            if any(
                self._overlaps(match.start(), match.end(), start, end)
                for _, _, start, end in aggregations
            ):
                continue
            aggregations.append((operation, target, match.start(), match.end()))

        normalized_aggregations: list[tuple[AggregationOperator, str, int, int]] = []
        for operation, target, start, end in aggregations:
            overlapping_index = next(
                (
                    index
                    for index, (_, existing_target, existing_start, existing_end)
                    in enumerate(normalized_aggregations)
                    if self._same_phrase(target, existing_target)
                    and self._overlaps(start, end, existing_start, existing_end)
                ),
                None,
            )
            if overlapping_index is None:
                normalized_aggregations.append((operation, target, start, end))
                continue

            existing_operation, _, existing_start, existing_end = (
                normalized_aggregations[overlapping_index]
            )
            if (
                operation == AggregationOperator.COUNT
                and existing_operation == AggregationOperator.SUM
                and re.search(
                    r"\b(?:number|count)\b",
                    text[
                        min(start, existing_start):
                        max(end, existing_end)
                    ],
                    re.IGNORECASE,
                )
            ):
                normalized_aggregations[overlapping_index] = (
                    AggregationOperator.COUNT,
                    target,
                    min(start, existing_start),
                    max(end, existing_end),
                )
            elif operation == existing_operation:
                continue
            elif operation != existing_operation:
                normalized_aggregations.append((operation, target, start, end))

        aggregate_targets: list[str] = []
        emitted_aggregations: list[tuple[AggregationOperator, str]] = []
        for operation, target, _, _ in normalized_aggregations:
            emitted_aggregations.append((operation, target))
            aggregate_targets.append(target)
            metric = f"{operation.value}({target})"
            add_unique(metrics, metric)
            add_entity(metric, "metric", metric.lower())

            # A capitalized modifier inside an aggregate target can represent
            # a categorical value (e.g. "Deposit amount"), not a table.
            value_modifier = re.match(
                r"^([A-Z][a-z][A-Za-z0-9_]*)\s+.+$",
                target,
            )
            if value_modifier:
                value = value_modifier.group(1)
                add_entity(value, "filter_value", value)

            if operation == AggregationOperator.COUNT:
                # A count target is a business concept, not necessarily a table.
                add_unique(business_entities, target)

        # Retain lexical metric candidates, but do not infer them from arbitrary
        # substrings or keep a second unaggregated copy of an aggregate target.
        for phrase in facts.metrics:
            if any(
                fact.role in {
                    PrepositionRole.FILTER,
                    PrepositionRole.GROUPING,
                    PrepositionRole.SORTING,
                }
                and self._overlaps(
                    phrase.start_char,
                    phrase.end_char,
                    fact.phrase.start_char,
                    fact.phrase.end_char,
                )
                for fact in facts.prepositions
            ):
                continue
            if any(
                self._overlaps(
                    phrase.start_char,
                    phrase.end_char,
                    start,
                    end,
                )
                for _, _, start, end in aggregations
            ):
                continue
            if any(
                fact.attribute is not None
                and self._overlaps(
                    phrase.start_char,
                    phrase.end_char,
                    fact.attribute.start_char,
                    fact.attribute.end_char,
                )
                for fact in facts.filters
            ):
                continue
            if any(self._same_phrase(phrase.text, target) for target in aggregate_targets):
                continue
            add_unique(metrics, phrase.text)
        regex_terms = self._extract_candidate_terms(
            re.findall(r"[A-Za-z][A-Za-z0-9_]*", text)
        )
        for term in regex_terms:
            words = term.split()
            if len(words) < 2 or not is_metric_word(words[-1], _METRIC_KEYWORDS):
                continue
            term_pattern = re.compile(
                r"\b" + r"\s+".join(re.escape(word) for word in words) + r"\b",
                re.IGNORECASE,
            )
            occurrences = list(term_pattern.finditer(text))
            if occurrences and all(
                overlaps_non_request_role(match.start(), match.end())
                for match in occurrences
            ):
                continue
            if any(
                fact.attribute is not None
                and self._same_phrase(words[-1], fact.attribute.text.split()[-1])
                for fact in facts.filters
            ):
                continue
            if any(self._same_phrase(term, target) for target in aggregate_targets):
                continue
            if facts.metrics and not any(
                self._same_phrase(term, phrase.text) for phrase in facts.metrics
            ):
                # Regex recovery is retained when it names a meaningful multiword
                # metric not already represented by a grammar candidate.
                add_unique(metrics, term)
            elif not facts.metrics:
                add_unique(metrics, term)

        for metric in metrics:
            add_entity(metric, "metric", metric.lower())

        # Sorting direction remains unspecified unless grammar or regex states it.
        merged_sorts: dict[str, tuple[str, str | None, bool, int, int]] = {}

        def add_sort(
            target: str,
            direction: str | None,
            explicit: bool,
            start: int,
            end: int,
        ) -> None:
            key = re.sub(r"\s+", " ", target.strip().lower())
            if not key:
                return
            current = merged_sorts.get(key)
            if current is None or (explicit and not current[2]):
                merged_sorts[key] = (target.strip(), direction, explicit, start, end)

        ranking_targets = [
            fact.target.text for fact in facts.ranking
            if fact.target is not None
        ]
        has_explicit_sort_clause = bool(sort_clause_starts)
        for fact in facts.sorting:
            if (
                has_explicit_sort_clause
                and any(
                    self._same_phrase(fact.target.text, ranking_target)
                    for ranking_target in ranking_targets
                )
            ):
                continue
            add_sort(
                fact.target.text,
                fact.direction,
                fact.direction_explicit,
                fact.start_char,
                fact.end_char,
            )
        for match in _SORT_BY_RE.finditer(text):
            raw_direction = (match.group(2) or "").lower()
            direction = (
                "desc" if raw_direction.startswith("desc")
                else "asc" if raw_direction.startswith("asc")
                else None
            )
            add_sort(
                match.group(1),
                direction,
                bool(raw_direction),
                match.start(1),
                match.end(1),
            )
        for match in _BARE_SORT_BY_RE.finditer(text):
            raw_direction = (match.group(2) or "").lower()
            direction = (
                "desc" if raw_direction.startswith("desc")
                else "asc" if raw_direction.startswith("asc")
                else None
            )
            add_sort(
                match.group(1),
                direction,
                bool(raw_direction),
                match.start(1),
                match.end(1),
            )
        for target, direction, explicit, _, _ in merged_sorts.values():
            value = f"{target} {direction}" if explicit and direction else target
            add_unique(base.sorting, value)
            add_unique(explicit_requirements, f"order by {value}")
            add_entity(target, "sort", direction if explicit else None)

        # Keep the original value-oriented regex filters and add grammar relations.
        for fact in facts.filters:
            if fact.value is not None:
                add_entity(fact.value.text, "filter_value", fact.value.normalized)
            if fact.attribute is not None and fact.value is not None:
                expression = f"{fact.attribute.text} {fact.operator or '='} {fact.value.text}"
                normalized_expression = normalized_filter_key(expression)
                if normalized_expression is None or not any(
                    normalized_filter_key(existing) == normalized_expression
                    for existing in filters
                ):
                    add_unique(filters, expression)
            elif fact.value is not None:
                add_unique(filters, fact.value.text)

        for phrase in facts.temporal:
            add_unique(time_constraints, phrase.text)
            add_entity(phrase.text, "time_range", phrase.normalized)

        # Reconcile schema candidates from final semantic roles only.
        # COUNT targets describe what is being counted; they are not
        # necessarily physical tables.
        count_targets = [
            target
            for operation, target, _, _ in normalized_aggregations
            if operation == AggregationOperator.COUNT
        ]
        for value in business_entities:
            if any(self._same_phrase(value, target) for target in count_targets):
                continue
            add_entity(value, "table")
        for value in dimensions:
            add_entity(value, "dimension")

        # Rebuild sort entities and discard dimensions that only occur as sort keys.
        entities = [
            entity for entity in entities
            if entity.entity_type != "sort"
            and not (
                entity.entity_type == "dimension"
                and (
                    any(
                        self._same_phrase(entity.text, target)
                        for target, *_ in merged_sorts.values()
                    )
                    and not any(
                        self._same_phrase(entity.text, independent)
                        for independent in independently_requested_attributes
                    )
                    or any(
                        fact.role in {
                            PrepositionRole.AGENT,
                            PrepositionRole.SORTING,
                            PrepositionRole.FILTER,
                        }
                        and self._same_phrase(entity.text, fact.phrase.text)
                        for fact in facts.prepositions
                    )
                )
            )
        ]
        dimensions = [
            value for value in dimensions
            if not (
                any(self._same_phrase(value, target) for target, *_ in merged_sorts.values())
                and not any(
                    self._same_phrase(value, independent)
                    for independent in independently_requested_attributes
                )
            )
        ]
        for target, direction, explicit, _, _ in merged_sorts.values():
            add_entity(target, "sort", direction if explicit else None)

        # Rebuild grouping requirements from the resolved grouping role.
        explicit_requirements = [
            item for item in explicit_requirements
            if not item.lower().startswith("group by ")
        ]
        for value in grouping:
            add_unique(explicit_requirements, f"group by {value}")

        candidate_terms = []
        for value in [*business_entities, *dimensions]:
            add_unique(candidate_terms, value)
        for metric in metrics:
            aggregate_target = re.fullmatch(
                r"(?:COUNT|SUM|AVG|MAX|MIN)\((.+)\)",
                metric,
                re.IGNORECASE,
            )
            add_unique(
                candidate_terms,
                aggregate_target.group(1) if aggregate_target else metric,
            )
        for fact in facts.filters:
            if fact.attribute is not None:
                add_unique(candidate_terms, fact.attribute.text)

        rankings = bool(facts.ranking) or bool(_TOP_LIMIT_RE.search(text))
        has_aggregation = bool(aggregations)
        has_filters = bool(filters)
        intent = self._classify_intent(
            lower,
            facts,
            has_grouping=bool(grouping),
            has_aggregation=has_aggregation,
            has_filter=has_filters,
            has_ranking=rankings,
        )
        return base.model_copy(
            update={
                "intent": intent,
                "entities": entities,
                "candidate_terms": candidate_terms,
                "business_entities": business_entities,
                "dimensions": dimensions,
                "ownership_hints": [
                    NLUAttributeOwnershipHint(
                        attribute=fact.attribute.text,
                        owner=fact.owner.text,
                        evidence=fact.evidence,
                        confidence=fact.confidence,
                    )
                    for fact in facts.ownership_hints
                ],
                "metrics": metrics,
                "filters": filters,
                "grouping": grouping,
                "universal_constraints": universal_constraints,
                "negative_existence_constraints": negative_existence_constraints,
                "sorting": list(dict.fromkeys(
                    f"{target} {direction}" if explicit and direction else target
                    for target, direction, explicit, _, _ in merged_sorts.values()
                )),
                "time_constraints": time_constraints,
                "explicit_requirements": explicit_requirements,
                "has_timeframe": bool(time_constraints),
            }
        )

    def _extract_regex(
        self,
        question: str,
        facts: GrammarFacts | None = None,
    ) -> NLUAnalysis:
        text = question.strip()
        lower = text.lower()
        entities: list[ExtractedEntity] = []
        seen_entity_keys: set[tuple[str, str]] = set()
        business_entities: list[str] = []
        dimensions: list[str] = []
        metrics: list[str] = []
        filters: list[str] = []
        filter_attributes: list[str] = []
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

        def is_whether_predicate(position: int) -> bool:
            prefix = text[:position]
            clause_start = max(
                prefix.rfind(","),
                prefix.rfind(";"),
                prefix.lower().rfind(" and "),
                prefix.lower().rfind(" or "),
            )
            return bool(re.search(
                r"\bwhether\b",
                prefix[clause_start + 1:],
                re.IGNORECASE,
            ))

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
            predicate_prefix = re.split(
                r"[,;]|\b(?:and|or|where|with|having)\b",
                text[:qm.start()],
                flags=re.IGNORECASE,
            )[-1]
            predicate = re.search(
                r"([A-Za-z][A-Za-z0-9_ ]{0,32}?)\s*(?:=|is|are|equals?)\s*$",
                predicate_prefix,
                re.IGNORECASE,
            )
            if predicate is not None:
                attribute_words = [
                    word for word in predicate.group(1).split()
                    if word.lower() not in _STOPWORDS
                ]
                attribute = " ".join(attribute_words[-2:])
                if attribute and attribute.lower() not in _STOPWORDS:
                    add_unique(filters, f"{attribute} = {val}")
                    add_unique(filter_attributes, attribute)
                    add_entity(
                        ExtractedEntity(
                            text=val,
                            entity_type="filter_value",
                            normalized_value=val,
                        )
                    )

        for thm in _THRESHOLD_RE.finditer(text):
            raw_num = thm.group(1).replace("$", "").replace(",", "")
            prefix = re.split(
                r"[,;]|\b(?:and|or|where|with|having)\b",
                text[:thm.start()],
                flags=re.IGNORECASE,
            )[-1]
            attribute_words = [
                word for word in re.findall(r"[A-Za-z][A-Za-z0-9_]*", prefix)
                if word.lower() not in _STOPWORDS
                and word.lower() not in {
                    "greater", "more", "above", "over", "exceeding",
                    "least", "less", "below", "under", "than",
                }
            ]
            if attribute_words:
                attribute = " ".join(attribute_words[-2:])
                operator_match = re.search(
                    r"(greater\s+than|more\s+than|above|over|exceeding|at\s+least|less\s+than|below|under)",
                    thm.group(0),
                    re.IGNORECASE,
                )
                operator = operator_match.group(1) if operator_match else ">"
                add_unique(filters, f"{attribute} {operator} {raw_num}")
                add_unique(filter_attributes, attribute)
                add_entity(
                    ExtractedEntity(
                        text=raw_num,
                        entity_type="filter_value",
                        normalized_value=raw_num,
                    )
                )

        # 5. Domain status/filter keywords (preserve case cue when present)
        tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]*", text)
        for copula_match in re.finditer(
            r"\b(?:whose\s+)?([A-Za-z][A-Za-z0-9_]*)\s+(?:is|are|=)\s+"
            r"([A-Za-z][A-Za-z0-9_]*)\b",
            text,
            re.IGNORECASE,
        ):
            attribute = copula_match.group(1).strip()
            value = copula_match.group(2).strip()
            if is_whether_predicate(copula_match.start()):
                continue

            if facts is not None and any(
                fact.attribute is not None
                and fact.value is not None
                and self._overlaps(
                    copula_match.start(1),
                    copula_match.end(1),
                    fact.attribute.start_char,
                    fact.attribute.end_char,
                )
                and self._overlaps(
                    copula_match.start(2),
                    copula_match.end(2),
                    fact.value.start_char,
                    fact.value.end_char,
                )
                for fact in facts.filters
            ):
                continue

            if (
                attribute.lower() not in _STOPWORDS
                and value.lower() not in _STOPWORDS
                and value.lower() not in {"not", "never"}
            ):
                add_unique(filters, f"{attribute} = {value}")
                add_unique(filter_attributes, attribute)
                add_entity(
                    ExtractedEntity(
                        text=value,
                        entity_type="filter_value",
                        normalized_value=value.lower(),
                    )
                )

        for status_match in re.finditer(r"\b[A-Za-z][A-Za-z0-9_]*\b", text):
            tok = status_match.group(0)

            if is_whether_predicate(status_match.start()):
                continue

            if facts is not None and any(
                fact.value is not None
                and self._overlaps(
                    status_match.start(),
                    status_match.end(),
                    fact.value.start_char,
                    fact.value.end_char,
                )
                for fact in facts.filters
            ):
                continue

            if tok.lower() not in _KNOWN_STATUS_VALUES:
                continue
            left = text[:status_match.start()]
            right = text[status_match.end():]
            predicate_context = re.search(
                r"\b(?:where|with|whose|having|only)\b[^,;]*$",
                left,
                re.IGNORECASE,
            )
            copula_context = re.search(
                r"\b[A-Za-z][A-Za-z0-9_]*\s+(?:is|are|=)\s*$",
                left,
                re.IGNORECASE,
            )
            has_related_noun = bool(
                re.search(r"\b[A-Za-z][A-Za-z0-9_]*\b", right)
            )
            if predicate_context and has_related_noun or copula_context:
                if copula_context:
                    attribute_words = [
                        word
                        for word in re.findall(
                            r"[A-Za-z][A-Za-z0-9_]*",
                            copula_context.group(0),
                        )
                        if word.lower() not in _STOPWORDS
                    ]
                    expression = (
                        f"{' '.join(attribute_words)} = {tok}"
                        if attribute_words
                        else tok
                    )
                    if attribute_words:
                        add_unique(filter_attributes, " ".join(attribute_words))
                else:
                    related_words = re.findall(
                        r"[A-Za-z][A-Za-z0-9_]*",
                        right,
                    )
                    attribute = next(
                        (
                            word for word in related_words
                            if word.lower() not in _STOPWORDS
                        ),
                        None,
                    )
                    expression = f"{attribute} = {tok}" if attribute else tok
                    if attribute:
                        add_unique(filter_attributes, attribute)
                add_unique(filters, expression)
                add_entity(
                    ExtractedEntity(
                        text=tok,
                        entity_type="filter_value",
                        normalized_value=tok,
                    )
                )

        # 6. Recover only explicit grouping language in the parser fallback.
        grouping_spans: list[tuple[int, int]] = []
        for for_each_match in re.finditer(
            r"\bfor\s+each\s+([A-Za-z][A-Za-z0-9_ ]*?)"
            r"(?=[.,;]|$)",
            text,
            re.IGNORECASE,
        ):
            if _AGG_METRIC_RE.search(text):
                raw_dim = for_each_match.group(1).strip()
                clean_dim = " ".join(
                    token for token in raw_dim.split()
                    if token.lower() not in {"the", "a", "an", "each"}
                )
                if clean_dim and clean_dim.lower() not in _STOPWORDS:
                    add_unique(grouping, clean_dim)
                    add_unique(dimensions, clean_dim)
                    add_unique(explicit_requirements, f"group by {clean_dim}")
                    add_entity(
                        ExtractedEntity(
                            text=clean_dim,
                            entity_type="dimension",
                            normalized_value=clean_dim.lower(),
                        )
                    )
        for group_match in _GROUP_BY_RE.finditer(text):
            grouping_spans.append(group_match.span(1))
            raw_dim = group_match.group(1).strip()
            for part in re.split(r"\s*,\s*|\s+and\s+", raw_dim):
                clean_dim = " ".join(
                    token for token in part.strip().split()
                    if token.lower() not in {"the", "a", "an", "each"}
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
                direction = re.match(
                    r"\s+(asc|ascending|desc|descending)\b",
                    text[group_match.end(1):],
                    re.IGNORECASE,
                )
                if direction:
                    normalized_direction = (
                        "desc" if direction.group(1).lower().startswith("desc") else "asc"
                    )
                    sort_value = f"{clean_dim} {normalized_direction}"
                    add_unique(sorting, sort_value)
                    add_unique(explicit_requirements, f"order by {sort_value}")
                    add_entity(
                        ExtractedEntity(
                            text=clean_dim,
                            entity_type="sort",
                            normalized_value=normalized_direction,
                        )
                    )

        # 7. Explicit sorting (e.g. "ordered by customer count descending")
        sorting_spans: list[tuple[int, int]] = []
        for sm in _SORT_BY_RE.finditer(text):
            sort_expr = sm.group(1).strip()
            sorting_spans.append(sm.span(1))
            raw_dir = (sm.group(2) or "").lower()
            norm_dir = (
                "desc" if raw_dir.startswith("desc")
                else "asc" if raw_dir.startswith("asc")
                else None
            )
            sort_value = f"{sort_expr} {norm_dir}" if norm_dir else sort_expr
            add_unique(sorting, sort_value)
            add_unique(explicit_requirements, f"order by {sort_value}")
            add_entity(
                ExtractedEntity(
                    text=sort_expr,
                    entity_type="sort",
                    normalized_value=norm_dir,
                )
            )
        for bare in _BARE_SORT_BY_RE.finditer(text):
            sort_expr = bare.group(1).strip()
            sorting_spans.append(bare.span(1))
            raw_dir = bare.group(2).lower()
            norm_dir = "desc" if raw_dir.startswith("desc") else "asc"
            sort_value = f"{sort_expr} {norm_dir}"
            add_unique(sorting, sort_value)
            add_unique(explicit_requirements, f"order by {sort_value}")
            add_entity(
                ExtractedEntity(
                    text=sort_expr,
                    entity_type="sort",
                    normalized_value=norm_dir,
                )
            )

        explicit_sort_present = bool(sorting_spans)
        if not explicit_sort_present:
            for ranking_match in re.finditer(
                r"\b(highest|lowest)\b(?:\s+\d+\b)?\s+"
                r"([A-Za-z][A-Za-z0-9_ ]*?)"
                r"(?=\s+(?:taken|by|sorted|ordered|where|having|with|grouped|group|[.,;])\b|[.,;]|$)",
                text,
                re.IGNORECASE,
            ):
                cue = ranking_match.group(1).lower()
                target = " ".join(
                    word for word in ranking_match.group(2).strip().split()
                    if word.lower() not in _STOPWORDS
                )
                if not target:
                    continue
                direction = "desc" if cue == "highest" else "asc"
                sort_value = f"{target} {direction}"
                add_unique(sorting, sort_value)
                add_unique(explicit_requirements, f"order by {sort_value}")
                add_entity(
                    ExtractedEntity(
                        text=target,
                        entity_type="sort",
                        normalized_value=direction,
                    )
                )
        # 8. Aggregation metrics (e.g. "total number of customers")
        for am in _AGG_METRIC_RE.finditer(text):
            agg_op = " ".join(am.group(1).lower().split())
            target = " ".join(t for t in am.group(2).strip().split() if t.lower() not in {"the", "a", "an"})
            target_words = target.split()
            if (
                target_words
                and target_words[-1].lower().endswith(("ed", "en", "wn"))
            ):
                target = " ".join(target_words[:-1]).strip()
            if not target or target.lower() in _STOPWORDS:
                continue
            operation = self._regex_aggregation_operator(agg_op)
            metric_phrase = f"{operation.value}({target})"
            add_unique(metrics, metric_phrase)
            add_entity(
                ExtractedEntity(
                    text=metric_phrase,
                    entity_type="metric",
                    normalized_value=metric_phrase.lower(),
                )
            )
            target_tokens = [t for t in target.split() if t.lower() not in _STOPWORDS]
            entity_tokens = [
                token for token in target_tokens
                if not token.lower().endswith("ed")
            ]
            if entity_tokens and not any(
                is_metric_word(token, _METRIC_KEYWORDS) for token in target_tokens
            ):
                ent_name = entity_tokens[-1]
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
            if any(is_metric_word(token, _METRIC_KEYWORDS) for token in cand.split()):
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
        lexical_candidate_terms = self._extract_candidate_terms(tokens)
        metric_terms = [
            term for term in lexical_candidate_terms
            if is_metric_word(term.lower().split()[-1], _METRIC_KEYWORDS)
        ]
        aggregate_targets = [
            match.group(2).strip()
            for match in _AGG_METRIC_RE.finditer(text)
        ]
        for term in metric_terms:
            normalized_term = term.lower()
            term_pattern = re.compile(
                r"\b" + r"\s+".join(
                    re.escape(word) for word in normalized_term.split()
                ) + r"\b",
                re.IGNORECASE,
            )
            term_spans = [match.span() for match in term_pattern.finditer(text)]
            if term_spans and all(
                any(
                    self._overlaps(start, end, span_start, span_end)
                    for span_start, span_end in [*sorting_spans, *grouping_spans]
                )
                for start, end in term_spans
            ):
                continue
            if any(self._same_phrase(normalized_term, value) for value in filter_attributes):
                continue
            if any(self._same_phrase(normalized_term, target) for target in aggregate_targets):
                continue
            if any(
                normalized_term != other.lower() and normalized_term in other.lower()
                for other in metric_terms
            ):
                continue
            add_unique(metrics, term)
            add_entity(ExtractedEntity(text=term, entity_type="metric", normalized_value=normalized_term))

        # 11. Metadata-neutral attribute phrases.  Preserve requested dimensions/attributes
        # and owning business nouns without assuming that a particular table or column exists.
        for match in _ATTRIBUTE_RE.finditer(text):
            if any(match.start() < end and start < match.end() for start, end in sorting_spans):
                continue
            attribute = " ".join(
                token for token in match.group(0).strip().split()
                if token.lower() not in {
                    "each", "every", "the", "a", "an", "his", "her", "their", "its"
                }
            )
            owner_candidate = " ".join(
                token for token in match.group(1).strip().split()
                if token.lower() not in {
                    "each", "every", "the", "a", "an", "his", "her", "their", "its"
                }
            ).lower()
            add_unique(dimensions, attribute)
            add_unique(explicit_requirements, f"requested attribute: {attribute}")
            add_entity(
                ExtractedEntity(
                    text=attribute,
                    entity_type="dimension",
                    normalized_value=attribute.lower(),
                )
            )
            if owner_candidate and owner_candidate not in _STOPWORDS:
                add_unique(business_entities, owner_candidate)
                add_entity(
                    ExtractedEntity(
                        text=owner_candidate,
                        entity_type="table",
                        normalized_value=owner_candidate.lower(),
                    )
                )

        intent = self._classify_intent(
            lower,
            has_grouping=bool(grouping),
            has_aggregation=bool(_AGG_METRIC_RE.search(text)),
            has_filter=bool(filters),
            has_ranking=bool(limit_value is not None)
            or any(term in lower for term in ("highest", "lowest", "rank ", "most ", "least ")),
        )
        candidate_terms: list[str] = []
        for value in [*business_entities, *dimensions, *filter_attributes]:
            add_unique(candidate_terms, value)
        for metric in metrics:
            aggregate_target = re.fullmatch(
                r"(?:COUNT|SUM|AVG|MAX|MIN)\((.+)\)",
                metric,
                re.IGNORECASE,
            )
            add_unique(
                candidate_terms,
                aggregate_target.group(1) if aggregate_target else metric,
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
    def _classify_intent(
        lower: str,
        grammar_facts: GrammarFacts | None = None,
        *,
        has_grouping: bool | None = None,
        has_aggregation: bool | None = None,
        has_filter: bool | None = None,
        has_ranking: bool | None = None,
    ) -> IntentType:
        if any(p in lower for p in ("monthly", "quarterly", "yearly", "daily", "weekly", "trend", "over time", "by month", "by year")):
            return IntentType.TREND
        if any(p in lower for p in ("compare", " versus ", " vs ", "difference between")):
            return IntentType.COMPARISON
        ranking_evidence = (
            has_ranking
            if has_ranking is not None
            else bool(grammar_facts and grammar_facts.ranking)
            or bool(_TOP_LIMIT_RE.search(lower))
            or any(
                phrase in lower
                for phrase in ("highest", "lowest", "bottom ", "rank ", "most ", "least ")
            )
        )
        if ranking_evidence:
            return IntentType.RANKING
        grouping_evidence = (
            has_grouping
            if has_grouping is not None
            else bool(grammar_facts and grammar_facts.grouping)
            or any(
                phrase in lower
                for phrase in ("grouped by", "group by", " per ", "breakdown")
            )
        )
        if grouping_evidence:
            return IntentType.GROUPING
        aggregation_evidence = (
            has_aggregation
            if has_aggregation is not None
            else bool(grammar_facts and grammar_facts.aggregations)
            or any(
                phrase in lower
                for phrase in ("total", "sum", "average", "avg", "count", "how many", "maximum", "minimum")
            )
        )
        if aggregation_evidence:
            return IntentType.AGGREGATION
        filter_evidence = (
            has_filter
            if has_filter is not None
            else bool(grammar_facts and grammar_facts.filters)
            or any(
                phrase in lower
                for phrase in (
                    "greater than", "less than", "more than", "above", "below",
                    "at least", "between",
                )
            )
        )
        if filter_evidence:
            return IntentType.FILTERING
        if any(p in lower for p in ("show", "shows", "list", "get", "find", "display", "fetch", "give")):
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
