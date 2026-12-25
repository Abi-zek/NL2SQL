"""Optional spaCy parsing and schema-independent semantic interpretation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from functools import lru_cache
import re
from typing import Any


class GrammarParserUnavailable(RuntimeError):
    """Raised when spaCy or the configured English pipeline cannot be loaded."""


class SemanticRole(str, Enum):
    ENTITY = "entity"
    ATTRIBUTE = "attribute"
    METRIC = "metric"
    GROUPING = "grouping"
    SORTING = "sorting"
    FILTER = "filter"
    FILTER_VALUE = "filter_value"
    RANKING = "ranking"
    TEMPORAL = "temporal"
    CANDIDATE = "candidate"


class AggregationOperator(str, Enum):
    COUNT = "COUNT"
    SUM = "SUM"
    AVG = "AVG"
    MAX = "MAX"
    MIN = "MIN"


class PrepositionRole(str, Enum):
    GROUPING = "grouping"
    SORTING = "sorting"
    AGENT = "agent"
    FILTER = "filter"
    OTHER = "other"


@dataclass(frozen=True)
class SemanticPhrase:
    """A phrase with its source text, normalized text, syntactic head, and spans."""

    text: str
    normalized: str
    role: SemanticRole
    start_token: int
    end_token: int
    start_char: int
    end_char: int
    head: str
    clause: str


@dataclass(frozen=True)
class AggregationFact:
    operation: AggregationOperator
    target: SemanticPhrase
    start_char: int
    end_char: int


@dataclass(frozen=True)
class SortingFact:
    target: SemanticPhrase
    direction: str | None
    direction_explicit: bool
    start_char: int
    end_char: int


@dataclass(frozen=True)
class FilterFact:
    phrase: SemanticPhrase
    attribute: SemanticPhrase | None
    value: SemanticPhrase | None
    operator: str | None


@dataclass(frozen=True)
class RankingFact:
    phrase: SemanticPhrase
    direction: str | None
    limit: int | None
    target: SemanticPhrase | None


@dataclass(frozen=True)
class PrepositionFact:
    preposition: str
    phrase: SemanticPhrase
    role: PrepositionRole
    head: str
    start_char: int
    end_char: int


@dataclass(frozen=True)
class AttributeOwnershipFact:
    """Grammatical evidence linking an attribute to its owning entity."""

    attribute: SemanticPhrase
    owner: SemanticPhrase
    evidence: str
    confidence: float


@dataclass(frozen=True)
class GrammarFacts:
    noun_phrases: tuple[SemanticPhrase, ...]
    business_entities: tuple[SemanticPhrase, ...]
    attributes: tuple[SemanticPhrase, ...]
    metrics: tuple[SemanticPhrase, ...]
    aggregations: tuple[AggregationFact, ...]
    grouping: tuple[SemanticPhrase, ...]
    sorting: tuple[SortingFact, ...]
    filters: tuple[FilterFact, ...]
    ranking: tuple[RankingFact, ...]
    temporal: tuple[SemanticPhrase, ...]
    candidates: tuple[SemanticPhrase, ...]
    prepositions: tuple[PrepositionFact, ...]
    ownership_hints: tuple[AttributeOwnershipFact, ...]
    universal_constraints: tuple[str, ...]
    negative_existence_constraints: tuple[str, ...]


_REQUEST_VERBS = {
    "show", "display", "list", "get", "find", "fetch",
    "provide", "give", "retrieve",
}
_ENTITY_ACTION_VERBS = _REQUEST_VERBS | {"rank", "take"}
_AGGREGATION_CUES = {
    "number": AggregationOperator.COUNT,
    "count": AggregationOperator.COUNT,
    "sum": AggregationOperator.SUM,
    "total": AggregationOperator.SUM,
    "totals": AggregationOperator.SUM,
    "average": AggregationOperator.AVG,
    "avg": AggregationOperator.AVG,
    "mean": AggregationOperator.AVG,
    "maximum": AggregationOperator.MAX,
    "max": AggregationOperator.MAX,
    "minimum": AggregationOperator.MIN,
    "min": AggregationOperator.MIN,
}
_RANKING_DIRECTIONS = {
    "highest": "desc",
    "lowest": "asc",
    "top": "desc",
    "bottom": "asc",
}
_DIRECTIONS = {
    "asc": "asc",
    "ascending": "asc",
    "desc": "desc",
    "descending": "desc",
}
_COMPARATORS = {
    ("greater", "than"): ">",
    ("more", "than"): ">",
    ("at", "least"): ">=",
    ("less", "than"): "<",
    ("above",): ">",
    ("over",): ">",
    ("below",): "<",
    ("under",): "<",
}
_PHRASE_OMIT = {
    "a", "an", "the", "each", "every", "all", "their", "his", "her", "its",
    "of", "by", "for", "with", "and",
}
_TIME_WORDS = {
    "day", "daily", "week", "weekly", "month", "monthly", "quarter",
    "quarterly", "year", "yearly", "annually", "today", "yesterday",
    "tomorrow", "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
}


def is_metric_word(word: str, metric_keywords: tuple[str, ...]) -> bool:
    words = word.lower().replace("_", " ").split()
    if not words:
        return False
    normalized = words[-1]
    return any(
        normalized == keyword.lower() or normalized == f"{keyword.lower()}s"
        for keyword in metric_keywords
    )


@lru_cache(maxsize=1)
def _english_pipeline() -> Any:
    try:
        import spacy
    except ImportError as exc:
        raise GrammarParserUnavailable(
            "spaCy is not installed; install the optional grammar-nlu dependencies."
        ) from exc

    try:
        nlp = spacy.load("en_core_web_sm", disable=["ner"])

        from spacy.symbols import ORTH
        nlp.tokenizer.add_special_case("id", [{ORTH: "id"}])
    except (ImportError, OSError, ValueError) as exc:
        raise GrammarParserUnavailable(
            "The compatible en_core_web_sm pipeline is not installed or could not be loaded."
        ) from exc

    required = {"tagger", "parser", "lemmatizer"}
    missing = required.difference(nlp.pipe_names)
    if missing:
        raise GrammarParserUnavailable(
            "The installed English pipeline lacks required components: "
            + ", ".join(sorted(missing))
        )
    return nlp


@lru_cache(maxsize=256)
def parse_english(text: str) -> Any:
    """Return a cached dependency parse from the optional English pipeline."""
    return _english_pipeline()(text)


def interpret_grammar(doc: Any, metric_keywords: tuple[str, ...]) -> GrammarFacts:
    """Derive typed, schema-independent semantic candidates from one dependency parse."""
    chunks = list(doc.noun_chunks)
    chunk_by_token: dict[int, Any] = {}
    for chunk in chunks:
        for token in chunk:
            chunk_by_token[token.i] = chunk

    def make_phrase(tokens: list[Any], role: SemanticRole, head: Any | None = None) -> SemanticPhrase | None:
        selected = [
            token for token in tokens
            if not token.is_punct
            and token.pos_ != "DET"
            and (role == SemanticRole.FILTER_VALUE or token.pos_ != "NUM")
            and token.lower_ not in _PHRASE_OMIT
            and token.tag_ != "POS"
            and (token.lemma_ or token.lower_).lower() not in _REQUEST_VERBS
            and not (token.pos_ == "VERB" and token.tag_ == "VBN")
        ]
        if not selected:
            return None
        root = head or next((token for token in selected if token.dep_ == "ROOT"), selected[-1])
        text = " ".join(token.text for token in selected)
        normalized = " ".join((token.lemma_ or token.lower_).lower() for token in selected)
        sent_root = selected[0].sent.root
        return SemanticPhrase(
            text=text,
            normalized=normalized,
            role=role,
            start_token=min(token.i for token in selected),
            end_token=max(token.i for token in selected) + 1,
            start_char=min(token.idx for token in selected),
            end_char=max(token.idx + len(token) for token in selected),
            head=(root.lemma_ or root.lower_).lower(),
            clause=(sent_root.lemma_ or sent_root.lower_).lower(),
        )

    def phrase_for(token: Any, role: SemanticRole) -> SemanticPhrase | None:
        chunk = chunk_by_token.get(token.i)
        if chunk is not None and token.dep_ == "conj":
            conjunct_tokens = [
                item for item in token.subtree
                if chunk.start <= item.i < chunk.end
            ]
            return make_phrase(conjunct_tokens, role, token)
        return make_phrase(
            list(chunk) if chunk is not None else [token],
            role,
            chunk.root if chunk is not None else token,
        )

    def add_phrase(target: list[SemanticPhrase], phrase: SemanticPhrase | None) -> None:
        if phrase is not None and not any(
            item.normalized == phrase.normalized and item.role == phrase.role
            for item in target
        ):
            target.append(phrase)

    def target_tokens(preposition: Any) -> list[Any]:
        targets = [
            child
            for child in preposition.children
            if child.dep_ in {"pobj", "obj", "dobj"}
        ]
        return [
            token
            for target in targets
            for token in (target, *target.conjuncts)
        ]

    def operation_for(token: Any) -> AggregationOperator | None:
        lemma = (token.lemma_ or token.lower_).lower()
        if lemma == "number" and any(
            child.dep_ in {"compound", "nmod"}
            and child.pos_ in {"NOUN", "PROPN"}
            for child in token.children
        ):
            return None
        return _AGGREGATION_CUES.get(lemma)

    def is_identifier_phrase(token: Any) -> bool:
        chunk = chunk_by_token.get(token.i)
        root = chunk.root if chunk is not None else token
        lemma = (root.lemma_ or root.lower_).lower()
        if lemma in {"name", "id", "code"}:
            return True
        return lemma == "number" and any(
            child.dep_ in {"compound", "nmod"}
            and child.pos_ in {"NOUN", "PROPN"}
            for child in root.children
        )

    def is_measure_related(token: Any) -> bool:
        lemma = (token.lemma_ or token.lower_).lower()
        if operation_for(token) is not None or is_metric_word(lemma, metric_keywords):
            return True
        token_chunk = chunk_by_token.get(token.i)
        for cue in doc:
            if operation_for(cue) is None:
                continue
            cue_chunk = chunk_by_token.get(cue.i)
            if token_chunk is not None and cue_chunk is token_chunk:
                return True
            for child in cue.children:
                if child.lower_ == "of" and any(
                    token is target or token in target.subtree
                    for target in target_tokens(child)
                ):
                    return True
        return False

    noun_phrases: list[SemanticPhrase] = []
    entities: list[SemanticPhrase] = []
    attributes: list[SemanticPhrase] = []
    metrics: list[SemanticPhrase] = []
    aggregations: list[AggregationFact] = []
    grouping: list[SemanticPhrase] = []
    sorting: list[SortingFact] = []
    filters: list[FilterFact] = []
    ranking: list[RankingFact] = []
    temporal: list[SemanticPhrase] = []
    prepositions: list[PrepositionFact] = []
    ownership_hints: list[AttributeOwnershipFact] = []
    universal_constraints: list[str] = []
    negative_existence_constraints: list[str] = []

    for chunk in chunks:
        phrase = make_phrase(list(chunk), SemanticRole.CANDIDATE, chunk.root)
        add_phrase(noun_phrases, phrase)

    for token in doc:
        if token.dep_ not in {"prep", "agent"}:
            continue
        prep = token.lower_
        head = token.head
        head_lemma = (head.lemma_ or head.lower_).lower()
        ranking_context = any(
            previous.lower_ in {"top", "first", "rank", "ranked"}
            for previous in doc[token.sent.start:token.i]
        )
        if head_lemma in {"group", "grouped"} or prep == "per":
            role = PrepositionRole.GROUPING
        elif head_lemma in {"sort", "order", "rank"}:
            role = PrepositionRole.SORTING
        elif (
            prep == "by"
            and head.pos_ == "VERB"
            and (head.tag_ == "VBN" or token.dep_ == "agent")
        ):
            role = PrepositionRole.AGENT
        elif prep == "by" and ranking_context:
            role = (
                PrepositionRole.OTHER
                if any(
                    is_measure_related(target)
                    for target in target_tokens(token)
                )
                else PrepositionRole.SORTING
            )
        elif prep == "by" and any(
            target.i + 1 < len(doc)
            and doc[target.i + 1].lower_ in _DIRECTIONS
            for target in target_tokens(token)
        ):
            role = PrepositionRole.SORTING
        elif (
            prep == "by"
            and head.pos_ in {"NOUN", "PROPN"}
            and is_measure_related(head)
        ):
            role = PrepositionRole.GROUPING
        elif prep == "with" and head_lemma == "along":
            role = PrepositionRole.OTHER
        elif prep == "with" and any(
            is_identifier_phrase(target) for target in target_tokens(token)
        ):
            role = PrepositionRole.OTHER
        elif prep in {"with", "having", "where"}:
            role = PrepositionRole.FILTER
        else:
            role = PrepositionRole.OTHER

        for target in target_tokens(token):
            phrase = phrase_for(target, {
                PrepositionRole.GROUPING: SemanticRole.GROUPING,
                PrepositionRole.SORTING: SemanticRole.SORTING,
                PrepositionRole.FILTER: SemanticRole.FILTER,
                PrepositionRole.AGENT: SemanticRole.ENTITY,
                PrepositionRole.OTHER: SemanticRole.CANDIDATE,
            }[role])
            if phrase is not None:
                prepositions.append(
                    PrepositionFact(
                        preposition=prep,
                        phrase=phrase,
                        role=role,
                        head=head_lemma,
                        start_char=token.idx,
                        end_char=token.idx + len(token),
                    )
                )
                if role == PrepositionRole.GROUPING:
                    add_phrase(grouping, phrase)
                    direction_index = phrase.end_token
                    if (
                        direction_index < len(doc)
                        and doc[direction_index].lower_ in _DIRECTIONS
                    ):
                        sort_target = replace(phrase, role=SemanticRole.SORTING)
                        sorting.append(
                            SortingFact(
                                target=sort_target,
                                direction=_DIRECTIONS[doc[direction_index].lower_],
                                direction_explicit=True,
                                start_char=token.idx,
                                end_char=doc[direction_index].idx + len(doc[direction_index]),
                            )
                        )
                elif role == PrepositionRole.FILTER:
                    for value_token in target.subtree:
                        if (
                            value_token.pos_ == "ADJ"
                            and value_token.dep_ in {"amod", "acomp"}
                            and value_token.lower_ not in {
                                "greater", "less", "more", "higher", "lower", "equal",
                            }
                        ):
                            value_phrase = make_phrase(
                                [value_token],
                                SemanticRole.FILTER_VALUE,
                                value_token,
                            )
                            noun_tokens = [
                                item
                                for item in target.subtree
                                if item.pos_ in {"NOUN", "PROPN"}
                                and item.i != value_token.i
                                and item.dep_ not in {"punct"}
                            ]
                            attribute_phrase = make_phrase(
                                noun_tokens,
                                SemanticRole.ATTRIBUTE,
                                target,
                            )
                            if attribute_phrase is not None:
                                add_phrase(
                                    entities,
                                    replace(
                                        attribute_phrase,
                                        role=SemanticRole.ENTITY,
                                    ),
                                )
                            if value_phrase is not None:
                                filters.append(
                                    FilterFact(
                                        phrase=value_phrase,
                                        attribute=attribute_phrase,
                                        value=value_phrase,
                                        operator="=",
                                    )
                                )
                elif role == PrepositionRole.AGENT:
                    if (
                        phrase is not None
                        and not is_metric_word(
                            phrase.normalized.split()[-1],
                            metric_keywords,
                        )
                    ):
                        add_phrase(entities, phrase)

    # Capture adjective conditions inside restrictive relative clauses,
    # e.g. "customers who made fraudulent transactions".
    for value_token in doc:
        if (
            value_token.pos_ != "ADJ"
            or value_token.dep_ != "amod"
        ):
            continue

        target = value_token.head
        if (
            target.dep_ not in {"dobj", "obj"}
            or target.head.dep_ != "relcl"
        ):
            continue

        value_phrase = make_phrase(
            [value_token],
            SemanticRole.FILTER_VALUE,
            value_token,
        )
        attribute_tokens = [
            child for child in target.children
            if child.dep_ == "compound"
            and child.pos_ in {"NOUN", "PROPN"}
        ]
        attribute_tokens.append(target)

        attribute_phrase = make_phrase(
            attribute_tokens,
            SemanticRole.ATTRIBUTE,
            target,
        )

        if attribute_phrase is not None:
            add_phrase(
                entities,
                replace(attribute_phrase, role=SemanticRole.ENTITY),
            )

        if value_phrase is not None and attribute_phrase is not None:
            filters.append(
                FilterFact(
                    phrase=value_phrase,
                    attribute=attribute_phrase,
                    value=value_phrase,
                    operator="=",
                )
            )

    aggregation_token_ids = {
        token.i for token in doc if operation_for(token) is not None
    }
    temporal_token_ids = {
        token.i
        for token in doc
        if token.lower_ in _TIME_WORDS
        or (token.lemma_ or token.lower_).lower() in _TIME_WORDS
    }

    for fact in prepositions:
        if fact.preposition == "of" and (
            fact.head in _AGGREGATION_CUES
            or fact.head in {"name", "id", "code"}
            or is_metric_word(fact.head, metric_keywords)
        ):
            add_phrase(entities, replace(fact.phrase, role=SemanticRole.ENTITY))

    def expand_participial_aggregation_target(
        target: SemanticPhrase,
    ) -> SemanticPhrase:
        """Include attached participles and their prepositional complements."""
        target_head = next(
            (
                token
                for token in doc
                if target.start_token <= token.i < target.end_token
                and (token.lemma_ or token.lower_).lower() == target.head
            ),
            None,
        )
        if target_head is None:
            return target

        participles = [
            child
            for child in target_head.children
            if child.pos_ == "VERB" and child.tag_ == "VBN"
        ]
        if not participles:
            return target

        included = [
            token
            for token in doc
            if target.start_token <= token.i < target.end_token
        ]

        for participle in participles:
            included.append(participle)
            for child in participle.children:
                if child.dep_ in {"prep", "agent"}:
                    included.extend(child.subtree)

        participle_ids = {token.i for token in participles}
        selected = [
            token
            for token in included
            if not token.is_punct
            and token.pos_ != "DET"
            and token.lower_ not in _PHRASE_OMIT
            and token.tag_ != "POS"
            and (token.lemma_ or token.lower_).lower() not in _REQUEST_VERBS
            and not (
                token.pos_ == "VERB"
                and token.tag_ == "VBN"
                and token.i not in participle_ids
            )
        ]
        selected = sorted(
            {token.i: token for token in selected}.values(),
            key=lambda token: token.i,
        )

        if not selected:
            return target

        return SemanticPhrase(
            text=" ".join(token.text for token in selected),
            normalized=" ".join(
                (token.lemma_ or token.lower_).lower()
                for token in selected
            ),
            role=target.role,
            start_token=min(token.i for token in selected),
            end_token=max(token.i for token in selected) + 1,
            start_char=min(token.idx for token in selected),
            end_char=max(token.idx + len(token) for token in selected),
            head=target.head,
            clause=target.clause,
        )

    def aggregation_target(cue: Any) -> SemanticPhrase | None:
        of_phrase = next(
            (
                child
                for child in cue.children
                if child.lower_ == "of" and child.dep_ in {"prep", "agent"}
            ),
            None,
        )
        if of_phrase is not None:
            targets = target_tokens(of_phrase)
            if targets:
                return phrase_for(targets[0], SemanticRole.CANDIDATE)

        dependent_targets = [
            child
            for child in cue.children
            if child.pos_ in {"NOUN", "PROPN"}
            and child.dep_ in {"compound", "nmod", "dobj", "obj", "attr"}
        ]
        if dependent_targets:
            target = dependent_targets[0]
            return phrase_for(target, SemanticRole.CANDIDATE)

        if (
            cue.head.pos_ in {"NOUN", "PROPN"}
            and cue.dep_ in {"amod", "compound", "nmod", "attr"}
        ):
            chunk = chunk_by_token.get(cue.i)
            if chunk is not None:
                remaining = [
                    token for token in chunk
                    if token.i != cue.i
                    and token.i not in aggregation_token_ids
                    and token.i not in temporal_token_ids
                ]
                target = make_phrase(
                    remaining,
                    SemanticRole.CANDIDATE,
                    chunk.root,
                )
            else:
                target = phrase_for(
                    cue.head,
                    SemanticRole.CANDIDATE,
                )

            if target is not None and target.head not in _AGGREGATION_CUES:
                return target

        chunk = chunk_by_token.get(cue.i)
        if chunk is not None:
            remaining = [
                token for token in chunk
                if token.i != cue.i
                and token.i not in aggregation_token_ids
                and token.i not in temporal_token_ids
            ]
            phrase = make_phrase(remaining, SemanticRole.CANDIDATE, chunk.root)
            if phrase is not None:
                return phrase
        return None

    for cue in doc:
        operation = operation_for(cue)
        if operation is None:
            continue
        if (
            cue.lemma_.lower() == "total"
            and (cue.head.lemma_ or cue.head.lower_).lower()
            in {"number", "count"}
        ):
            continue
        of_child = next((child for child in cue.children if child.lower_ == "of"), None)
        target = aggregation_target(cue)
        if target is None:
            continue

        if operation == AggregationOperator.SUM:
            target = expand_participial_aggregation_target(target)
        if all(word in _AGGREGATION_CUES for word in target.normalized.split()):
            continue
        start = min(cue.idx, target.start_char)
        end = max(cue.idx + len(cue), target.end_char)
        existing = next(
            (
                item for item in aggregations
                if item.target.normalized == target.normalized
                or (
                    item.start_char < end
                    and start < item.end_char
                    and item.target.start_char < target.end_char
                    and target.start_char < item.target.end_char
                )
            ),
            None,
        )
        if existing is None:
            aggregations.append(AggregationFact(operation, target, start, end))
        elif (
            operation == AggregationOperator.COUNT
            and existing.operation == AggregationOperator.SUM
            and (
                cue.lemma_.lower() in {"number", "count"}
                or cue.lower_ in {"number", "count"}
            )
            and existing.target.normalized == target.normalized
        ):
            aggregations[aggregations.index(existing)] = AggregationFact(
                operation,
                target,
                start,
                end,
            )
        if operation == AggregationOperator.COUNT:
            add_phrase(
                entities,
                make_phrase(
                    [
                        token
                        for token in doc
                        if target.start_token <= token.i < target.end_token
                    ],
                    SemanticRole.ENTITY,
                ),
            )
        elif of_child is not None:
            of_targets = target_tokens(of_child)
            if of_targets:
                add_phrase(entities, phrase_for(of_targets[0], SemanticRole.ENTITY))

    aggregation_target_token_ids = {
        token_index
        for fact in aggregations
        for token_index in range(
            fact.target.start_token,
            fact.target.end_token,
        )
    }

    prep_by_target: dict[int, list[PrepositionFact]] = {}
    for fact in prepositions:
        for token_index in range(fact.phrase.start_token, fact.phrase.end_token):
            prep_by_target.setdefault(token_index, []).append(fact)

    # Recover attribute ownership only from explicit dependency evidence.
    for attribute_token in doc:
        if attribute_token.pos_ not in {"NOUN", "PROPN"}:
            continue

        # Aggregation heads such as "number of X" and "count of X"
        # are not owned output attributes. Keep identifier phrases such
        # as "account number", for which operation_for() returns None.
        if operation_for(attribute_token) is not None:
            continue

        attribute_phrase = make_phrase(
            [attribute_token], SemanticRole.ATTRIBUTE, attribute_token
        )
        if attribute_phrase is None:
            continue

        owners: dict[str, tuple[SemanticPhrase, str, float]] = {}

        # Pattern 1: explicit nominal possessive, e.g. customer's state.
        for child in attribute_token.children:
            if (
                child.dep_ == "poss"
                and child.pos_ in {"NOUN", "PROPN"}
            ):
                owner_phrase = make_phrase(
                    [child], SemanticRole.ENTITY, child
                )
                if owner_phrase is not None:
                    owners[owner_phrase.normalized] = (
                        owner_phrase, "nominal_possessive", 0.99
                    )

        # Pattern 2: of-construction, e.g. state of the customer.
        for child in attribute_token.children:
            if child.dep_ != "prep" or child.lower_ != "of":
                continue
            for target in target_tokens(child):
                if target.pos_ not in {"NOUN", "PROPN"}:
                    continue
                owner_phrase = make_phrase(
                    [target], SemanticRole.ENTITY, target
                )
                if owner_phrase is not None:
                    owners[owner_phrase.normalized] = (
                        owner_phrase, "of_construction", 0.98
                    )

        # Pattern 3: possessive pronoun with a unique relative-clause
        # antecedent, e.g. customers who have accounts in their state.
        for child in attribute_token.children:
            if (
                child.dep_ != "poss"
                or child.pos_ != "PRON"
                or child.lower_ not in {"their", "his", "her", "its"}
            ):
                continue

            governing = attribute_token.head
            for _ in range(4):
                if governing.dep_ not in {"prep", "agent", "pobj", "dobj"}:
                    break
                governing = governing.head

            if governing.dep_ != "relcl":
                continue

            antecedent = governing.head
            if antecedent.pos_ not in {"NOUN", "PROPN"}:
                continue

            owner_phrase = make_phrase(
                [antecedent], SemanticRole.ENTITY, antecedent
            )
            if owner_phrase is not None:
                owners[owner_phrase.normalized] = (
                    owner_phrase,
                    "possessive_pronoun_antecedent",
                    0.95,
                )

        # Never guess when the syntax yields competing owners.
        if len(owners) == 1:
            owner_phrase, evidence, confidence = next(iter(owners.values()))
            add_phrase(attributes, attribute_phrase)

            ownership_hints.append(
                AttributeOwnershipFact(
                    attribute=attribute_phrase,
                    owner=owner_phrase,
                    evidence=evidence,
                    confidence=confidence,
                )
            )

    additive_output_token_ids: set[int] = set()
    for prep_token in doc:
        if (
            prep_token.dep_ != "prep"
            or prep_token.lower_ != "along"
        ):
            continue

        with_tokens = [
            child for child in prep_token.children
            if child.dep_ == "prep" and child.lower_ == "with"
        ]
        for with_token in with_tokens:
            additive_output_token_ids.update(
                target.i for target in target_tokens(with_token)
            )

        pending = [
            child for child in prep_token.children
            if child.dep_ == "conj"
            and child.pos_ in {"NOUN", "PROPN"}
        ]
        while pending:
            target = pending.pop()
            if target.i in additive_output_token_ids:
                continue
            additive_output_token_ids.add(target.i)
            pending.extend(
                child for child in target.conjuncts
                if child.pos_ in {"NOUN", "PROPN"}
            )

    for chunk in chunks:
        root = chunk.root
        phrase = phrase_for(root, SemanticRole.ENTITY)
        if phrase is None:
            continue
        lemma = (root.lemma_ or root.lower_).lower()
        governor = root.head
        if governor.dep_ in {"prep", "agent"}:
            governor = governor.head
        governor_lemma = (governor.lemma_ or governor.lower_).lower()
        root_preps = prep_by_target.get(root.i, [])

        is_attribute = is_identifier_phrase(root)
        is_metric = is_metric_word(lemma, metric_keywords)
        is_aggregation_head = operation_for(root) is not None
        is_predicate_attribute = (
            root.dep_ in {"nsubj", "nsubjpass"}
            and (root.head.lemma_ or root.head.lower_).lower() == "be"
        )
        has_nominal_modifier = any(
            child.dep_ in {"compound", "nmod"}
            and child.pos_ in {"NOUN", "PROPN"}
            for child in root.children
        )
        coordination_parent = root
        has_identifier_coordination_anchor = False
        has_possessive_coordination_anchor = False
        while coordination_parent.dep_ == "conj":
            coordination_parent = coordination_parent.head
            if is_identifier_phrase(coordination_parent):
                has_identifier_coordination_anchor = True
                break
            if any(
                child.dep_ == "poss"
                and child.pos_ == "PRON"
                and child.lower_ in {"their", "his", "her", "its", "my", "your", "our"}
                for child in coordination_parent.children
            ):
                has_possessive_coordination_anchor = True
                break

        has_own_determiner = any(
            child.dep_ in {"det", "poss"}
            for child in root.children
        )

        is_output_attribute = (
            not is_metric
            and not is_aggregation_head
            and (
                is_attribute
                or root.i in additive_output_token_ids
                or has_identifier_coordination_anchor
                or (
                    has_possessive_coordination_anchor
                    and not has_own_determiner
                )
            )
        )
        is_group_or_sort_target = any(
            fact.role in {PrepositionRole.GROUPING, PrepositionRole.SORTING}
            for fact in root_preps
        )
        is_filter_attribute = any(fact.role == PrepositionRole.FILTER for fact in root_preps)

        if is_metric and not is_group_or_sort_target and not is_filter_attribute:
            add_phrase(metrics, phrase_for(root, SemanticRole.METRIC))
        if (
            not is_output_attribute
            and not is_metric
            and not is_aggregation_head
            and not is_predicate_attribute
            and not is_group_or_sort_target
        ):
            if (
                root.i not in aggregation_target_token_ids
                and root.pos_ in {"NOUN", "PROPN"}
                and (
                    root.dep_ in {"nsubj", "nsubjpass"}
                    or (
                        root.dep_ in {"dobj", "obj"}
                        and governor_lemma in _ENTITY_ACTION_VERBS
                    )
                    or (
                        root.dep_ == "conj"
                        and any(child.dep_ == "det" for child in root.children)
                    )
                )
            ):
                add_phrase(entities, phrase)
            if any(
                item.target.normalized == phrase.normalized
                for item in aggregations
            ) and not any(
                item.target.start_token <= phrase.start_token
                and phrase.end_token <= item.target.end_token
                and phrase.normalized != item.target.normalized
                for item in aggregations
            ):
                add_phrase(entities, phrase)

        if is_output_attribute and not is_group_or_sort_target and not is_filter_attribute:
            add_phrase(attributes, phrase_for(root, SemanticRole.ATTRIBUTE))

        if (
            (is_output_attribute or is_metric or is_aggregation_head)
            and not is_group_or_sort_target
            and not is_filter_attribute
        ):
            for owner in root.children:
                if (
                    owner.dep_ == "poss"
                    and owner.pos_ in {"NOUN", "PROPN"}
                    and owner.i not in aggregation_target_token_ids
                ):
                    add_phrase(
                        entities,
                        make_phrase([owner], SemanticRole.ENTITY, owner),
                    )

    # Coordinated output fields may not have independent noun chunks.
    for token_id in sorted(additive_output_token_ids):
        root = doc[token_id]
        if root.pos_ not in {"NOUN", "PROPN"}:
            continue

        phrase_tokens = [
            child for child in root.children
            if child.dep_ == "compound"
            and child.pos_ in {"NOUN", "PROPN"}
        ]
        phrase_tokens.append(root)

        role = (
            SemanticRole.METRIC
            if is_metric_word(
                (root.lemma_ or root.lower_).lower(),
                metric_keywords,
            )
            else SemanticRole.ATTRIBUTE
        )
        add_phrase(
            metrics if role == SemanticRole.METRIC else attributes,
            make_phrase(phrase_tokens, role, root),
        )

    for each in doc:
        if each.lower_ != "each":
            continue
        is_for_each = (
            each.i > 0 and doc[each.i - 1].lower_ == "for"
        ) or (
            each.head.head.lower_ == "for"
            and each.head.pos_ in {"NOUN", "PROPN"}
        )
        if not is_for_each:
            continue
        target = each.head
        phrase = phrase_for(target, SemanticRole.ENTITY)
        add_phrase(entities, phrase)
        target_phrase = phrase_for(target, SemanticRole.GROUPING)
        measure_context_supports_grouping = (
            bool(aggregations)
            and target.sent == each.sent
            and target.i > each.i
        )
        if target_phrase is not None and measure_context_supports_grouping:
            add_phrase(
                grouping,
                target_phrase,
            )

    for token in doc:
        word = (token.lemma_ or token.lower_).lower()
        if token.lower_ not in _TIME_WORDS and word not in _TIME_WORDS:
            continue
        temporal_start = token.i
        if token.i >= 1 and doc[token.i - 1].like_num:
            temporal_start = token.i - 1
            if temporal_start >= 1 and doc[temporal_start - 1].lower_ in {
                "last", "past", "previous", "this", "next",
            }:
                temporal_start -= 1
        elif token.i >= 1 and doc[token.i - 1].lower_ in {
            "last", "past", "previous", "this", "next",
        }:
            temporal_start = token.i - 1
        temporal_tokens = list(doc[temporal_start : token.i + 1])
        add_phrase(temporal, make_phrase(temporal_tokens, SemanticRole.TEMPORAL, token))

    date_range_patterns = (
        r"\b(?:between|from)\s+\d{4}-\d{2}-\d{2}"
        r"\s+(?:and|to)\s+\d{4}-\d{2}-\d{2}\b",
        r"\b(?:between|from)\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}"
        r"\s+(?:and|to)\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}\b",
        r"\b(?:from|between)\s+(?:january|february|march|april|may|june|july|august|"
        r"september|october|november|december)\s+\d{4}"
        r"\s+(?:to|and)\s+(?:january|february|march|april|may|june|july|august|"
        r"september|october|november|december)\s+\d{4}\b",
    )
    for pattern in date_range_patterns:
        for match in re.finditer(pattern, doc.text, re.IGNORECASE):
            temporal_tokens = [
                token for token in doc
                if match.start() <= token.idx < match.end()
            ]
            add_phrase(
                temporal,
                make_phrase(temporal_tokens, SemanticRole.TEMPORAL),
            )

    for fact in prepositions:
        if fact.role == PrepositionRole.SORTING:
            direction = None
            explicit = False
            next_index = fact.phrase.end_token
            if next_index < len(doc):
                direction = _DIRECTIONS.get(doc[next_index].lower_)
                explicit = direction is not None
            sorting.append(
                SortingFact(
                    target=SemanticPhrase(
                        **{**fact.phrase.__dict__, "role": SemanticRole.SORTING}
                    ),
                    direction=direction,
                    direction_explicit=explicit,
                    start_char=fact.start_char,
                    end_char=fact.phrase.end_char,
                )
            )

    for token in doc:
        lemma = token.lower_
        normalized_lemma = (token.lemma_ or token.lower_).lower()
        ranking_word = lemma if lemma in _RANKING_DIRECTIONS else normalized_lemma
        if ranking_word not in _RANKING_DIRECTIONS and normalized_lemma not in {
            "top", "bottom", "first", "last", "rank",
        }:
            continue
        limit = None
        if token.i + 1 < len(doc) and doc[token.i + 1].like_num:
            try:
                limit = int(doc[token.i + 1].text)
            except ValueError:
                limit = None
        target_token = next(
            (
                item for item in doc
                if item.i > token.i and chunk_by_token.get(item.i) is not None
                and (item.lemma_ or item.lower_).lower() not in _AGGREGATION_CUES
            ),
            None,
        )
        target = phrase_for(target_token, SemanticRole.RANKING) if target_token is not None else None
        direction = _RANKING_DIRECTIONS.get(ranking_word)
        phrase = make_phrase([token], SemanticRole.RANKING, token)
        if phrase is None:
            continue
        ranking.append(RankingFact(phrase, direction, limit, target))
        if lemma in {"highest", "lowest"} and direction is not None and target is not None:
            sorting.append(
                SortingFact(
                    target=target,
                    direction=direction,
                    direction_explicit=True,
                    start_char=token.idx,
                    end_char=target.end_char,
                )
            )

    for token in doc:
        if token.lemma_.lower() == "be":
            subjects = [
                child for child in token.children
                if child.dep_ in {"nsubj", "nsubjpass"}
            ]
            values = [
                child for child in token.children
                if child.dep_ in {"attr", "acomp", "oprd"}
            ]
            is_whether_clause = any(
                child.lower_ == "whether" and child.dep_ == "mark"
                for child in token.children
            )

            for subject in subjects:
                for value in values:
                    if is_whether_clause:
                        # "whether the employee is active" requests
                        # the status attribute; it is not a row filter.
                        add_phrase(
                            attributes,
                            phrase_for(value, SemanticRole.ATTRIBUTE),
                        )
                        continue

                    attribute = phrase_for(subject, SemanticRole.ATTRIBUTE)
                    filter_value = phrase_for(value, SemanticRole.FILTER_VALUE)
                    if attribute is not None and filter_value is not None:
                        text_phrase = make_phrase(
                            [subject, token, value],
                            SemanticRole.FILTER,
                            subject,
                        )
                        if text_phrase is not None:
                            operator = (
                                "!="
                                if any(
                                    child.dep_ == "neg"
                                    for child in token.children
                                )
                                else "="
                            )
                            filters.append(
                                FilterFact(
                                    text_phrase,
                                    attribute,
                                    filter_value,
                                    operator,
                                )
                            )

        if token.lemma_.lower() != "equal":
            continue
        attribute_token = token.head
        if attribute_token.pos_ not in {"NOUN", "PROPN"}:
            continue
        value_candidates = []

        # Pattern 1: equal -> to -> value.
        value_candidates.extend(
            (value, prep)
            for prep in token.children
            if prep.lower_ == "to" and prep.dep_ == "prep"
            for value in prep.children
            if value.dep_ in {"pobj", "obj"}
        )

        # Pattern 2: "to" attaches to the value.
        value_candidates.extend(
            (prep.head, prep)
            for prep in doc
            if prep.lower_ == "to" and prep.dep_ == "aux"
            and prep.i == token.i + 1
            and prep.head.i > prep.i
        )

        attribute = phrase_for(attribute_token, SemanticRole.ATTRIBUTE)

        for value, prep in value_candidates:
            value_tokens = [item for item in value.subtree if item.i != prep.i]
            filter_value = make_phrase(
                value_tokens, SemanticRole.FILTER_VALUE, value
            )
            if attribute is None or filter_value is None:
                continue

            text_phrase = make_phrase(
                [
                    *list(attribute_token.subtree),
                    token,
                    prep,
                    *value_tokens,
                ],
                SemanticRole.FILTER,
                attribute_token,
            )
            if text_phrase is not None:
                operator = (
                    "!="
                    if any(child.dep_ == "neg" for child in token.children)
                    else "="
                )
                filters.append(
                    FilterFact(text_phrase, attribute, filter_value, operator)
                )

    for token in doc:
        if not token.like_num:
            continue
        comparator = None
        comparator_start = token.i
        comparator_matches = (
            (("greater", "than", "or", "equal", "to"), ">="),
            (("less", "than", "or", "equal", "to"), "<="),
            (("greater", "than"), ">"),
            (("more", "than"), ">"),
            (("at", "least"), ">="),
            (("less", "than"), "<"),
            (("above",), ">"),
            (("over",), ">"),
            (("below",), "<"),
            (("under",), "<"),
        )
        for words, operator in comparator_matches:
            width = len(words)
            if token.i < width:
                continue
            preceding_words = tuple(
                doc[index].lower_
                for index in range(token.i - width, token.i)
            )
            if preceding_words == words:
                comparator = operator
                comparator_start = token.i - width
                break
        if comparator is None:
            continue
        ancestor_attributes = [
            ancestor
            for ancestor in token.ancestors
            if ancestor.i < comparator_start
            and ancestor.pos_ in {"NOUN", "PROPN", "VERB"}
            and ancestor.dep_ not in {"ROOT", "aux", "auxpass"}
        ]

        if ancestor_attributes:
            attribute_head = ancestor_attributes[0]
            attribute_tokens = [
                item
                for item in attribute_head.subtree
                if item.i < comparator_start
                and item.pos_ in {"NOUN", "PROPN", "ADJ", "VERB"}
            ]
            attribute = make_phrase(
                attribute_tokens or [attribute_head],
                SemanticRole.ATTRIBUTE,
                attribute_head,
            )
        else:
            preceding_chunks = [
                chunk for chunk in chunks
                if chunk.end <= comparator_start
            ]
            if not preceding_chunks:
                continue

            attribute_chunk = max(preceding_chunks, key=lambda chunk: chunk.end)
            attribute_head = attribute_chunk.root
            attribute_tokens = list(attribute_chunk)
            attribute = make_phrase(
                list(attribute_chunk),
                SemanticRole.ATTRIBUTE,
                attribute_chunk.root,
            )
        value = make_phrase([token], SemanticRole.FILTER_VALUE, token)
        if attribute is None or value is None:
            continue
        phrase = make_phrase(
            [
                *attribute_tokens,
                *list(doc[comparator_start:token.i]),
                token,
            ],
            SemanticRole.FILTER,
            attribute_head,
        )
        if phrase is not None:
            filters.append(FilterFact(phrase, attribute, value, comparator))

    # Universal quantification is independent of SQL GROUP BY.
    # Capture "at every branch" (or "every branch") as its own constraint.
    for token in doc:
        if (
            token.lower_ != "every"
            or token.dep_ != "det"
            or token.head.pos_ not in {"NOUN", "PROPN"}
        ):
            continue

        target = token.head
        chunk = chunk_by_token.get(target.i)
        end_char = chunk.end_char if chunk is not None else target.idx + len(target)

        start_char = token.idx
        if target.head.dep_ in {"prep", "agent"}:
            start_char = target.head.idx

        constraint = doc.text[start_char:end_char].strip()
        if constraint and constraint.lower() not in {
            item.lower() for item in universal_constraints
        }:
            universal_constraints.append(constraint)

    # "Never <verb> <object>" expresses absence of matching rows,
    # not an ordinary inequality filter.
    for token in doc:
        if token.lower_ != "never" or token.dep_ != "neg":
            continue

        verb = token.head
        object_tokens = [
            child for child in verb.children
            if child.dep_ in {"dobj", "obj", "attr"}
            and child.pos_ in {"NOUN", "PROPN"}
        ]

        if object_tokens:
            object_token = object_tokens[0]
            chunk = chunk_by_token.get(object_token.i)
            end_char = (
                chunk.end_char
                if chunk is not None
                else object_token.idx + len(object_token)
            )
        else:
            subtree = list(verb.subtree)
            end_char = max(
                item.idx + len(item) for item in subtree
            ) if subtree else verb.idx + len(verb)

        constraint = doc.text[token.idx:end_char].strip()
        if constraint and constraint.lower() not in {
            item.lower() for item in negative_existence_constraints
        }:
            negative_existence_constraints.append(constraint)

    candidates: list[SemanticPhrase] = []
    for phrase in [
        *entities,
        *attributes,
        *metrics,
        *grouping,
        *(item.target for item in aggregations),
        *(item.attribute for item in filters if item.attribute is not None),
    ]:
        add_phrase(candidates, phrase)

    return GrammarFacts(
        noun_phrases=tuple(noun_phrases),
        business_entities=tuple(entities),
        attributes=tuple(attributes),
        metrics=tuple(metrics),
        aggregations=tuple(aggregations),
        grouping=tuple(grouping),
        sorting=tuple(sorting),
        filters=tuple(filters),
        ranking=tuple(ranking),
        temporal=tuple(temporal),
        candidates=tuple(candidates),
        prepositions=tuple(prepositions),
        ownership_hints=tuple(ownership_hints),
        universal_constraints=tuple(universal_constraints),
        negative_existence_constraints=tuple(negative_existence_constraints),
    )
