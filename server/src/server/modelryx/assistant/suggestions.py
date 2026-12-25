"""Guidance for questions the deterministic assistant cannot answer.

Instead of rejecting a question, the assistant answers with a short explanation and a few
supported phrasings that are close to what was asked. Every phrasing in the catalog is
routed by ``classify_intent`` (a test enforces this), so clicking one always works in the
context it is offered for.
"""

import re
from dataclasses import dataclass
from typing import Literal

from .models import AssistantContext

Needs = Literal["none", "any", "item", "part", "assembly", "selection"]

MAX_SUGGESTIONS = 4


@dataclass(frozen=True)
class Phrasing:
    text: str
    needs: Needs
    keywords: frozenset[str]


def _phrasing(text: str, needs: Needs, keywords: str) -> Phrasing:
    return Phrasing(text, needs, frozenset(keywords.split()))


# Ordered by usefulness: earlier entries win ties and fill the default list.
CATALOG: tuple[Phrasing, ...] = (
    _phrasing("Summarize this item", "item", "summary summarize describe overview about what item"),
    _phrasing("What material is this?", "item", "material alloy steel aluminum made metal"),
    _phrasing(
        "What changed from the previous revision?",
        "item",
        "change changed difference different compare previous last revision new",
    ),
    _phrasing("Show revision history", "item", "revision history version timeline list release"),
    _phrasing(
        "Which current assemblies use this revision?",
        "item",
        "where used parent assembly use using current",
    ),
    _phrasing(
        "Which released assemblies use this revision?",
        "item",
        "where used parent assembly use using released production",
    ),
    _phrasing(
        "What is affected if I change this revision?",
        "item",
        "impact affected affect change break happen ripple consequence modify update",
    ),
    _phrasing(
        "What components are in this assembly?",
        "assembly",
        "bom component child part list contain structure inside",
    ),
    _phrasing(
        "Export the parts list",
        "assembly",
        "export excel csv spreadsheet xlsx download save file bom list purchasing order",
    ),
    _phrasing("How many holes are in this assembly?", "assembly", "hole count many feature"),
    _phrasing("Does this part have holes?", "part", "hole feature have count many"),
    _phrasing("Does this part have threads?", "part", "thread tapped feature have"),
    _phrasing(
        "Find parts with a similar shape",
        "part",
        "shape shaped geometry form look looks similar same like outline proportion",
    ),
    _phrasing(
        "Which tolerances are on this part?",
        "part",
        "tolerance tolerances gdt datum datums pmi flatness position dimension dimensions "
        "annotation model",
    ),
    _phrasing(
        "Show the position tolerances",
        "item",
        "position tolerance tolerances gdt pmi show 3d model annotation annotations flatness",
    ),
    _phrasing(
        "Which views does the CAD file have?",
        "item",
        "views view cad file mbd pmi annotation annotations tolerances show open",
    ),
    _phrasing(
        "What tolerances are on the drawing?",
        "item",
        "drawing tolerance tolerances gdt datum pmi flatness dimension dimensions annotation",
    ),
    _phrasing(
        "Show the drawing notes",
        "item",
        "drawing notes note general instructions title block remarks",
    ),
    _phrasing("Find similar parts", "item", "similar alternative like same replace substitute"),
    _phrasing(
        "Find aluminum parts heavier than 2 kg",
        "any",
        "find search look weight heavy mass kg aluminum",
    ),
    _phrasing(
        "Check the latest validation result",
        "item",
        "validation validate fail failed error problem fix broken processing job",
    ),
    _phrasing(
        "Anything unusual about this part?",
        "item",
        "insight insights unusual odd duplicate check review notice look right material",
    ),
    _phrasing(
        "How do I fix this?",
        "item",
        "fix repair solve steps wrong broken error failed problem how",
    ),
    _phrasing(
        "Highlight modified components",
        "assembly",
        "highlight show modified changed component view",
    ),
    _phrasing("Isolate all bearings", "assembly", "isolate hide only view show bearing"),
    _phrasing(
        "Which parts are not released?",
        "assembly",
        "part released unreleased obsolete approved state status which",
    ),
    _phrasing("Color by release state", "assembly", "color colour paint state status view"),
    _phrasing(
        "Check for clashes",
        "assembly",
        "clash collision interference overlap touch intersect check collide fit",
    ),
    _phrasing(
        "Cut through the middle", "item", "cut section slice open inside view explode exploded"
    ),
    _phrasing("What is this selected component?", "selection", "selected selection this component"),
    _phrasing(
        "Where else is this selected component used?",
        "selection",
        "selected selection where used parent other",
    ),
    _phrasing("Find parts with holes", "none", "find search hole part feature"),
    _phrasing("Find parts with threads", "none", "find search thread part feature"),
    _phrasing("Find parts with pockets", "none", "find search pocket part feature"),
)

_SYNONYMS = {
    "parts": "part",
    "components": "component",
    "children": "child",
    "subcomponents": "component",
    "revisions": "revision",
    "rev": "revision",
    "revs": "revision",
    "versions": "version",
    "assemblies": "assembly",
    "materials": "material",
    "holes": "hole",
    "threads": "thread",
    "threading": "thread",
    "threaded": "thread",
    "tapped": "thread",
    "pockets": "pocket",
    "bearings": "bearing",
    "weigh": "weight",
    "weighs": "weight",
    "heavier": "heavy",
    "differ": "different",
    "differences": "difference",
    "changes": "change",
    "modify": "modified",
    "parents": "parent",
    "errors": "error",
    "failing": "fail",
    "failure": "fail",
    "problems": "problem",
    "alternatives": "alternative",
    "uses": "use",
    "aluminium": "aluminum",
    "contains": "contain",
}

_STOP_WORDS = frozenset(
    "a an and are be can could do does for from i in is it its me my of on or please "
    "tell than that the there these this to was we what when which who why will with "
    "would you".split()
)

_WRITE_VERBS = re.compile(
    r"\b(delete|remove|erase|edit|modify|update|rename|create|add|move|copy|approve|reject|"
    r"release|obsolete|upload|reprocess|set|assign|lock|unlock)\b",
    re.I,
)
# Questions that start with these are almost always requests to act, not to read.
_WRITE_START = re.compile(
    rf"^\s*(?:please\s+|can you\s+|could you\s+)?{_WRITE_VERBS.pattern}", re.I
)


def is_change_request(message: str) -> bool:
    """True for questions that ask the read-only assistant to act on records."""
    return bool(_WRITE_START.search(message))


# Requests the L4 proposal tools can prepare: an item's name, description or category, or a
# draft change request, or a review request.
_ACTION_REQUEST = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:"
    r"(?:set|change|update|fix|correct|rename|edit)\b.*\b(?:name|description|category)\b"
    r"|rename\b"
    r"|(?:open|create|raise|file|start|draft)\s+(?:a\s+|an\s+|the\s+)?(?:new\s+|draft\s+)?"
    r"(?:engineering\s+)?(?:change(?:\s+request|\s+order)?|eco|ecr)\b"
    r"|(?:submit|send|put)\b.*\bfor\s+(?:a\s+)?(?:review|approval)\b"
    r"|request\s+(?:a\s+|an\s+)?(?:review|approval)\b"
    # CAD edits (L4): "Change the pad length to 12 mm", "make the hole diameter 12".
    r"|(?:set|change|make|increase|decrease|reduce|enlarge|resize|edit|update|widen|lengthen)"
    r"\b.*\b(?:length|depth|width|height|diameter|radius|thickness|dimension|material)\b)",
    re.I,
)


def is_action_request(message: str) -> bool:
    """True for a request the assistant can prepare as a controlled action (L4)."""
    return bool(_ACTION_REQUEST.search(message))


def _tokens(message: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", message.casefold())
    return {_SYNONYMS.get(word, word) for word in words} - _STOP_WORDS


def _available(phrasing: Phrasing, context: AssistantContext | None) -> bool:
    has_item = bool(context and context.item)
    is_assembly = bool(context and context.assembly)
    has_selection = bool(
        context
        and (
            (context.assembly and context.assembly.selected_occurrence_id)
            or (context.selection and context.selection.object_ids)
        )
    )
    if phrasing.needs == "none":
        return not has_item
    if phrasing.needs == "any":
        return True
    if phrasing.needs == "item":
        return has_item
    if phrasing.needs == "part":
        return has_item and not is_assembly
    if phrasing.needs == "assembly":
        return has_item and is_assembly
    return has_item and has_selection


def suggest_phrasings(
    message: str, context: AssistantContext | None, *, limit: int = MAX_SUGGESTIONS
) -> list[str]:
    """Return supported phrasings ranked by word overlap with the question."""
    tokens = _tokens(message)
    candidates = [row for row in CATALOG if _available(row, context)]
    scored = [
        (len(tokens & (row.keywords | _tokens(row.text))), index, row)
        for index, row in enumerate(candidates)
    ]
    matched = sorted((entry for entry in scored if entry[0] > 0), key=lambda e: (-e[0], e[1]))
    chosen = [row.text for _, _, row in matched[:limit]]
    for row in candidates:
        if len(chosen) >= limit:
            break
        if row.text not in chosen:
            chosen.append(row.text)
    return chosen


def guidance_answer(message: str, reason: str | None = None) -> str:
    """Explain why the question could not be answered and what to try next."""
    if reason:
        lead = reason.rstrip(".") + "."
    elif _WRITE_START.search(message):
        lead = (
            "I can't make changes. The assistant only reads Modelryx data, so records, files "
            "and CAD models stay as they are."
        )
    else:
        lead = "I can't answer that question yet in this workspace."
    return f"{lead} Try one of these questions instead:"


def guidance_result(message: str, context: AssistantContext | None, reason: str | None = None):
    """A normal assistant answer that explains the limit and offers clickable phrasings."""
    from .service import ToolResult

    suggestions = suggest_phrasings(message, context)
    return ToolResult(
        guidance_answer(message, reason),
        [],
        [],
        {"reason": reason or "unsupported_question", "suggestions": suggestions},
        suggestions,
    )
