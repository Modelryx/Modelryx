"""Hybrid interpretation merge (AI-07).

The model reads the whole question, but the deterministic parser is authoritative for the
critical constraints it can extract with high confidence: identifiers, material and material
presence, CAD feature presence and counts, geometry and mass (units), lifecycle, processing
status, revision, dates, approval and artifact coverage filters, BOM relationships and an
explicit result limit (docs/ai/engineering-search.md, "Target interpretation architecture").

Rules:

* The parser only enforces what the current question states. On a follow-up the model's
  complete request is the base, so a filter the user drops ("any material is fine") is not
  brought back from the previous request.
* A parser constraint the model left out is added to the model's request (the model output
  "supplements" the parser, never the other way round).
* A parser constraint the model read differently is replaced by the parser value and reported
  with a warning, so a conflict is never resolved silently.
* Constraints the parser did not find (paraphrases it cannot read) stay as the model wrote them.
* Parser warnings (unsupported features, contradictions, subjective words, missing context) are
  kept, and a feature the question contradicts is removed from the model output as well.
* Words the parser consumed into a critical filter, and the filler and entity words around
  them ("find", "has", "parts"), are removed from the model's residual full-text terms, so they
  cannot also restrict the text match. This runs even when the model agreed with the parser, so
  rewordings of one question give the same search.
* An entity word in the question ("parts", "components", "assemblies") sets the entity type,
  file formats are compared by their canonical name (STP is step), and "me" as an owner is the
  current user ($me), so these differences in spelling are not reported as conflicts.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from modelryx.engineering_search.catalog_loader import active_scenario_catalog
from modelryx.engineering_search.models import (
    GeometryFilters,
    NumericPredicate,
    SearchRequest,
)

_CATALOG = active_scenario_catalog()

# Single-value filters the parser extracts with high confidence, with the label used in
# conflict warnings.
_SCALAR_FIELDS: dict[str, str] = {
    "artifact_format": "file format",
    "owner": "owner",
    "material_presence": "material presence",
    "mass_kg": "mass",
    "lifecycle": "lifecycle",
    "status": "processing status",
    "revision": "revision",
    "created": "created date",
    "modified": "modified date",
    "approval_state": "approval state",
    "approval_assigned_to_me": "review assignment",
    "approval_due_before": "approval due date",
    "checkout_owner": "checked-out owner",
    "artifact_presence": "missing artifact",
    "artifact_missing": "missing artifact",
    "extraction_status": "extraction status",
    "has_warnings": "processing warnings",
}
_GEOMETRY_LABELS = {
    "width_mm": "width",
    "height_mm": "height",
    "length_mm": "length",
    "max_dimension_mm": "size",
    "thickness_mm": "thickness",
}
# Relative dates are computed from "now" by both readers, so seconds apart is the same filter.
_DATE_TOLERANCE = timedelta(days=1)
_CONTRADICTION = re.compile(r"^contradictory (\w+) presence was not applied")
_PARSER_ONLY_WARNINGS = ("follow-up applied to the previous validated search",)
# The parser has no negated value filters, so "not released" or "non-steel" reads as RELEASED or
# steel. Such a value is ambiguous for the parser and is left to the model.
_NEGATION = r"(?:not|no|non|never|except|excluding|other\s+than|isn't|aren't|isnt|arent)"
_STATE = _CATALOG.scenario("STATE")["configuration"]


def _critical_vocabulary() -> frozenset[str]:
    words: set[str] = {"material", "materials", "no", "without", "free"}
    material_values = _CATALOG.scenario("MAT-VALUE")["configuration"]["terms"]
    presence = _CATALOG.scenario("MAT-PRES")["configuration"]
    features = _CATALOG.scenario("FEAT-PRES")["configuration"]["supported_aliases"]
    state = _CATALOG.scenario("STATE")["configuration"]
    for phrase in (
        *material_values,
        *presence["missing_terms"],
        *presence["specified_terms"],
        *features,
        *state["lifecycle_aliases"],
        *state["processing_aliases"],
    ):
        words.update(phrase.casefold().split())
    return frozenset(words)


_CRITICAL_WORDS = _critical_vocabulary()
_FORMAT_ALIASES: dict[str, str] = _CATALOG.scenario("CAD-FORMAT")["configuration"]["format_aliases"]
_ENTITY_ALIASES: dict[str, str] = _CATALOG.scenario("ENT")["configuration"]["aliases"]
_ENTITY_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _ENTITY_ALIASES), key=len, reverse=True)) + r")\b"
)
_FEATURE_ALIASES: dict[str, str] = _CATALOG.scenario("FEAT-PRES")["configuration"][
    "supported_aliases"
]
_SELF_OWNER = {"me", "myself", "i", "$me", "current user", "the current user"}


def _filler_vocabulary() -> frozenset[str]:
    """Words that only frame a question and never belong in the full-text match."""
    features = _CATALOG.scenario("FEAT-PRES")["configuration"]
    words = set(
        "find show list get search all any every the a an that which who are is do does not one "
        "or more having containing including made of me my by owned created file files model "
        "models thick thickness thin thinner thicker".split()
    )
    for phrase in (
        *features["absent_prefixes"],
        *features["present_prefixes"],
        *_ENTITY_ALIASES,
        *_FORMAT_ALIASES,
    ):
        words.update(phrase.casefold().split())
    return frozenset(words)


_STRIPPABLE_WORDS = _CRITICAL_WORDS | _filler_vocabulary()


@dataclass
class MergeOutcome:
    request: SearchRequest
    warnings: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    supplemented: list[str] = field(default_factory=list)


def _empty(value: Any) -> bool:
    return value in (None, [], {}, False)


def _same_number(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return left is right
    return math.isclose(left, right, rel_tol=1e-6, abs_tol=1e-9)


def _same_predicate(left: NumericPredicate, right: NumericPredicate) -> bool:
    return all(
        _same_number(getattr(left, name), getattr(right, name))
        for name in NumericPredicate.model_fields
    )


def _as_aware(value: datetime) -> datetime:
    # Models often return dates without an offset while the parser's are UTC-aware;
    # read a missing offset as UTC so the two can be compared.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _same_date(left: Any, right: Any) -> bool:
    if isinstance(left, datetime) and isinstance(right, datetime):
        return abs(_as_aware(left) - _as_aware(right)) <= _DATE_TOLERANCE
    if isinstance(left, BaseModel) and isinstance(right, BaseModel):
        return all(
            _same_date(getattr(left, name), getattr(right, name))
            for name in type(left).model_fields
        )
    return left == right


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.strip().casefold() == right.strip().casefold()
    if isinstance(left, NumericPredicate) and isinstance(right, NumericPredicate):
        return _same_predicate(left, right)
    if isinstance(left, datetime) or hasattr(left, "after"):
        return _same_date(left, right)
    if hasattr(left, "model_dump") and hasattr(right, "model_dump"):
        return left.model_dump(mode="json") == right.model_dump(mode="json")
    return left == right


def _describe(value: Any) -> str:
    if hasattr(value, "model_dump"):
        data = value.model_dump(mode="json", exclude_none=True)
        if set(data) == {"family"}:
            return str(data["family"])
        return ", ".join(f"{key} {entry}" for key, entry in data.items())
    return str(value)


def _negated(query: str, phrases: list[str]) -> bool:
    lowered = query.casefold()
    return any(
        re.search(
            rf"\b{_NEGATION}(?:\s+|-)(?:[a-z']+\s+){{0,2}}{re.escape(phrase.casefold())}\b",
            lowered,
        )
        or re.search(rf"\bun{re.escape(phrase.casefold())}\b", lowered)
        for phrase in phrases
        if phrase
    )


def _ambiguous_fields(parser: SearchRequest, query: str) -> set[str]:
    filters = parser.filters
    ambiguous = set()
    if filters.material is not None and _negated(query, [filters.material.raw or ""]):
        ambiguous.add("material")
    for name, aliases in (
        ("lifecycle", _STATE["lifecycle_aliases"]),
        ("status", _STATE["processing_aliases"]),
    ):
        value = getattr(filters, name)
        if value and _negated(query, [alias for alias, code in aliases.items() if code == value]):
            ambiguous.add(name)
    return ambiguous


def _ambiguous_words(parser: SearchRequest, ambiguous: set[str]) -> set[str]:
    phrases: list[str] = []
    if "material" in ambiguous and parser.filters.material is not None:
        phrases.append(parser.filters.material.raw or "")
    for name, aliases in (
        ("lifecycle", _STATE["lifecycle_aliases"]),
        ("status", _STATE["processing_aliases"]),
    ):
        if name in ambiguous:
            value = getattr(parser.filters, name)
            phrases.extend(alias for alias, code in aliases.items() if code == value)
    return {word for phrase in phrases for word in phrase.casefold().split()}


class _Merger:
    def __init__(self, model: SearchRequest, parser: SearchRequest, ambiguous: set[str]):
        self.model = model.model_copy(deep=True)
        self.parser = parser
        self.ambiguous = ambiguous
        self.conflicts: list[str] = []
        self.supplemented: list[str] = []

    def keep(self, label: str, model_value: Any, parser_value: Any) -> None:
        if _empty(model_value):
            self.supplemented.append(label)
        elif not _same(model_value, parser_value):
            self.conflicts.append(
                f"AI reading of {label} ({_describe(model_value)}) conflicted with the question; "
                f"kept {_describe(parser_value)}"
            )

    def merge(self, query: str) -> SearchRequest:
        model_filters = self.model.filters
        parser_filters = self.parser.filters
        self._normalize_spelling()

        # An entity word in the question decides part / assembly / item when the question names
        # only one kind. The model's generic "item" is a less specific reading, not a conflict.
        named = {_ENTITY_ALIASES[word] for word in _ENTITY_PATTERN.findall(query.casefold())}
        if named == {self.parser.entity_type} and self.model.entity_type != (
            self.parser.entity_type
        ):
            if self.model.entity_type == "item":
                self.supplemented.append("entity type")
            else:
                self.conflicts.append(
                    f"AI reading of entity type ({self.model.entity_type}) conflicted with the "
                    f"question; kept {self.parser.entity_type}"
                )
            self.model.entity_type = self.parser.entity_type

        missing = [
            value for value in parser_filters.identifiers if value not in model_filters.identifiers
        ]
        if missing:
            self.supplemented.append("identifiers")
            model_filters.identifiers = [*model_filters.identifiers, *missing][:20]

        if parser_filters.material is not None and "material" not in self.ambiguous:
            self.keep("material", model_filters.material, parser_filters.material)
            model_filters.material = parser_filters.material
            if model_filters.material_presence == "missing":
                self.conflicts.append(
                    "AI reading of material presence (missing) conflicted with the named "
                    f"material; kept {_describe(parser_filters.material)}"
                )
                model_filters.material_presence = None

        for name, label in _SCALAR_FIELDS.items():
            parser_value = getattr(parser_filters, name)
            if _empty(parser_value) or name in self.ambiguous:
                continue
            self.keep(label, getattr(model_filters, name), parser_value)
            setattr(model_filters, name, parser_value)
        if parser_filters.material_presence == "missing" and model_filters.material is not None:
            self.conflicts.append(
                f"AI reading of material ({_describe(model_filters.material)}) conflicted with "
                "the question; kept material missing"
            )
            model_filters.material = None

        model_filters.feature_filters = self._merge_features(
            model_filters.feature_filters, parser_filters.feature_filters, "presence"
        )
        model_filters.feature_count_filters = self._merge_features(
            model_filters.feature_count_filters, parser_filters.feature_count_filters, "count"
        )

        if parser_filters.geometry is not None:
            geometry = (
                model_filters.geometry.model_copy(deep=True)
                if model_filters.geometry is not None
                else GeometryFilters()
            )
            for name in GeometryFilters.model_fields:
                parser_value = getattr(parser_filters.geometry, name)
                if parser_value is None:
                    continue
                self.keep(_GEOMETRY_LABELS.get(name, name), getattr(geometry, name), parser_value)
                setattr(geometry, name, parser_value)
            model_filters.geometry = geometry

        if self.parser.relationships:
            self.keep("relationship", self.model.relationships, self.parser.relationships)
            self.model.relationships = list(self.parser.relationships)
            self.model.entity_type = self.parser.entity_type
        if self.parser.similarity is not None:
            self.keep("similarity", self.model.similarity, self.parser.similarity)
            self.model.similarity = self.parser.similarity
        return self.model

    def _normalize_spelling(self) -> None:
        """Bring the model's file format and self-owner to the parser's canonical values."""
        filters = self.model.filters
        if isinstance(filters.artifact_format, str):
            value = filters.artifact_format.strip().casefold().lstrip(".")
            filters.artifact_format = _FORMAT_ALIASES.get(value, value)
        for name in ("owner", "checkout_owner"):
            value = getattr(filters, name)
            if isinstance(value, str) and value.strip().casefold() in _SELF_OWNER:
                setattr(filters, name, "$me")

    def _merge_features(self, model_rows: list, parser_rows: list, attribute: str) -> list:
        merged = list(model_rows)
        for parser_row in parser_rows:
            matches = [row for row in merged if row.feature == parser_row.feature]
            label = f"{parser_row.feature} {'presence' if attribute == 'presence' else 'count'}"
            if not matches:
                self.supplemented.append(label)
            elif any(not _same(getattr(row, attribute), getattr(parser_row, attribute))
                     for row in matches):
                wrong = next(
                    row for row in matches
                    if not _same(getattr(row, attribute), getattr(parser_row, attribute))
                )
                self.conflicts.append(
                    f"AI reading of {label} ({_describe(getattr(wrong, attribute))}) conflicted "
                    f"with the question; kept {_describe(getattr(parser_row, attribute))}"
                )
            merged = [row for row in merged if row.feature != parser_row.feature]
            merged.append(parser_row)
        return merged


def _residual_terms(
    terms: list[str], parser: SearchRequest, ambiguous: set[str], query: str
) -> list[str]:
    """Drop model text terms made only of words the parser read into filters or framing.

    A word counts when it is in the question, the parser did not leave it in its own residual
    terms, and it is critical or framing vocabulary; words of a negated value the parser could
    not read stay with the model. Words the model added (synonyms) are always kept.
    """
    query_words = set(re.findall(r"[a-z][a-z0-9_-]+", query.casefold()))
    parser_words = {word for term in parser.text.terms for word in term.casefold().split()}
    consumed = (query_words - parser_words) & _STRIPPABLE_WORDS
    # Any spelling of a feature the parser filters on ("hole" for "holes") is covered too.
    features = {row.feature for row in parser.filters.feature_filters} | {
        row.feature for row in parser.filters.feature_count_filters
    }
    consumed |= {alias for alias, feature in _FEATURE_ALIASES.items() if feature in features}
    consumed -= _ambiguous_words(parser, ambiguous)

    def removable(term: str) -> bool:
        words = term.casefold().split()
        return bool(words) and all(
            word in consumed or (len(word) == 1 and word in _STRIPPABLE_WORDS) for word in words
        )

    return [term for term in terms if not removable(term)]


def merge_interpretations(
    model: SearchRequest,
    parser: SearchRequest,
    parser_warnings: list[str],
    *,
    query: str,
) -> MergeOutcome:
    """Merge the parser's critical constraints for ``query`` into the model's request.

    ``parser`` must be the parser's reading of the current question alone (no follow-up base).
    """
    merger = _Merger(model, parser, _ambiguous_fields(parser, query))
    request = merger.merge(query)

    contradicted = {
        match.group(1)
        for warning in parser_warnings
        if (match := _CONTRADICTION.match(warning))
    }
    if contradicted:
        request.filters.feature_filters = [
            row for row in request.filters.feature_filters if row.feature not in contradicted
        ]

    # An explicit "top N" in the question wins; otherwise the caller's page size applies.
    # (The parser returns ``requested_limit`` when the question names no limit.)
    request.limit = parser.limit

    request.text.terms = _residual_terms(request.text.terms, parser, merger.ambiguous, query)

    request = SearchRequest.model_validate(request.model_dump(mode="python"))
    warnings = [
        warning for warning in parser_warnings if warning not in _PARSER_ONLY_WARNINGS
    ]
    return MergeOutcome(
        request=request,
        warnings=[*warnings, *merger.conflicts],
        conflicts=merger.conflicts,
        supplemented=merger.supplemented,
    )
