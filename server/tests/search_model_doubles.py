"""Stand-in chat models for AI search interpretation tests (AI-07).

Each double starts from the parser's reading of the question, so results are reproducible
without a provider key, then applies the slips seen from real models:

* ``echo_model`` returns the parser's request unchanged (a model that agrees with the parser).
* ``lossy_model`` drops "no material", reads "without holes" as "with holes", drops exact
  feature counts, mass and lifecycle, ignores inch conversion, drops identifiers and material
  grades, and leaves the words it ignored in the residual full-text terms.
"""

from __future__ import annotations

import re
from typing import Any

from modelryx.engineering_search.interpreter import deterministic_interpret
from modelryx.engineering_search.models import AISearchRequest


def _parser_reading(query: str) -> dict[str, Any]:
    request, _, _ = deterministic_interpret(AISearchRequest(query=query))
    return request.model_dump(mode="json")


def echo_model(query: str) -> dict[str, Any]:
    return _parser_reading(query)


def lossy_model(query: str) -> dict[str, Any]:
    request = _parser_reading(query)
    filters = request["filters"]
    terms: list[str] = request["text"]["terms"]

    def leave_words(*words: str) -> None:
        for word in words:
            if word not in terms and re.search(rf"\b{re.escape(word)}\b", query.casefold()):
                terms.append(word)

    if filters.get("material_presence") == "missing":
        filters["material_presence"] = None
        leave_words("material")
    if filters.get("material") and filters["material"].get("grade"):
        filters["material"] = {"family": filters["material"]["family"]}
    for row in filters.get("feature_filters") or []:
        if row["presence"] == "absent":
            row["presence"] = "present"
    if filters.get("feature_count_filters"):
        filters["feature_count_filters"] = []
    if filters.get("mass_kg"):
        filters["mass_kg"] = None
    if filters.get("lifecycle"):
        leave_words(filters["lifecycle"].casefold())
        filters["lifecycle"] = None
    geometry = filters.get("geometry")
    if geometry and re.search(r"\b(?:in|inch|inches)\b", query, re.IGNORECASE):
        for predicate in geometry.values():
            for operator, value in (predicate or {}).items():
                if value is not None:
                    predicate[operator] = round(value / 25.4, 6)
    if filters.get("identifiers"):
        filters["identifiers"] = []
    request["text"]["terms"] = terms[:20]
    return request
