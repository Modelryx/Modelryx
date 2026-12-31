"""Classification suggestions (C3): a likely class and attribute values for an item.

Rules work without an AI provider: class names and codes found in the item's name,
description, category and part number, plus the classes of similarly named items that are
already classified. Attribute values come from the same text (an "M6x20" name gives a
thread size and a length) and from the CAD metadata (material, mass).

When a chat provider is configured, the model may refine the result: it picks one of the
classes it is shown (the rule candidates first, and the rest of a small tree) and fills
attribute values; an answer naming any other class is ignored. Every value, from
rules or model, goes through the same validation as a manual entry, and a suggestion is only
a proposal: nothing is stored until a designer accepts it.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from modelryx.core.access import (
    imported_item_condition,
    item_scope_condition,
    readable_state_condition,
)
from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal
from modelryx.core.roles import ADMINISTER
from modelryx.models import (
    Item,
    ItemClassification,
    MetadataExtraction,
    PartClass,
    PartClassAttribute,
    Revision,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.classification import ClassificationError, ClassTree, normalize_value

logger = logging.getLogger("modelryx.classification")

Confidence = Literal["high", "medium", "low"]
ModelStatus = Literal["used", "not_configured", "disabled", "unavailable", "skipped"]

MIN_SCORE = 0.3
MAX_CANDIDATES = 5
MODEL_CANDIDATES = 8
# A tree up to this size is shown to the model whole (rule candidates first), so it can
# place items the rules miss ("ISO 4762 M6x20", "6205-2RS"). Larger trees: candidates only.
MODEL_WHOLE_TREE = 60
NEIGHBOUR_LIMIT = 5000
NEIGHBOUR_MIN_SIMILARITY = 0.5
STOP_WORDS = {
    "and",
    "for",
    "the",
    "with",
    "part",
    "parts",
    "assembly",
    "item",
    "new",
    "rev",
    "mm",
    "inch",
}
WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
# M6, M6x20, M6 x 20, M8×1.25×30 (pitch is skipped).
METRIC = re.compile(
    r"\bM(\d+(?:\.\d+)?)(?:\s*[x×]\s*(\d+(?:\.\d+)?))?(?:\s*[x×]\s*(\d+(?:\.\d+)?))?\b",
    re.IGNORECASE,
)
LENGTH_KEYS = {"length", "len", "l", "nominal_length"}
DIAMETER_KEYS = {"diameter", "dia", "d", "size", "thread", "thread_size", "nominal_diameter"}
MATERIAL_KEYS = {"material", "material_name"}
MASS_KEYS = {"mass", "weight", "mass_kg", "weight_kg"}

SYSTEM_PROMPT = """You classify engineering parts for a PDM system.
You get one item (number, name, description, category, CAD metadata) and candidate classes,
each with its attributes; the first ones matched the item's words. Choose the single most
specific class that fits by its code, or null when none fits. Use engineering knowledge:
standard numbers (ISO 4762, DIN 912), designations (6205-2RS) and synonyms (bolt, cap screw).
Fill attribute values only when the item data states them; never guess. Use the attribute's
unit and, for list attributes, one of the allowed values exactly.
Give each value a short reason that names where it came from."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["class_code", "confidence", "reason", "values"],
    "properties": {
        "class_code": {"type": ["string", "null"]},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "reason": {"type": "string"},
        "values": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "value", "reason"],
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
    },
}
SCHEMA_NAME = "modelryx_classification_suggestion"


@dataclass
class ClassCandidate:
    part_class: PartClass
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class ValueSuggestion:
    key: str
    label: str
    value: Any
    source: str


@dataclass
class Suggestion:
    item: Item
    candidates: list[ClassCandidate]
    class_id: uuid.UUID | None
    confidence: Confidence | None
    values: list[ValueSuggestion]
    method: Literal["rules", "model"] = "rules"
    model_status: ModelStatus = "skipped"
    reason: str = ""


@dataclass
class ItemFacts:
    """What the suggestion may look at: the item's text and its current CAD metadata."""

    item: Item
    text: str
    words: set[str]
    material: str | None = None
    mass_kg: float | None = None
    metadata_summary: dict[str, Any] = field(default_factory=dict)


def singular(word: str) -> str:
    if len(word) > 3 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words_of(text: str | None) -> list[str]:
    """Case-folded words with simple plurals dropped, splitting "M6x20" into "m6", "20"."""
    if not text:
        return []
    spaced = re.sub(r"(?<=\d)[x×](?=\d)", " ", text.casefold())
    return [singular(word) for word in WORD.findall(spaced)]


def _meaningful(words: list[str]) -> set[str]:
    return {word for word in words if len(word) >= 3 and word not in STOP_WORDS}


def _current_extraction(db: Session, revision: Revision | None) -> MetadataExtraction | None:
    if revision is None or not revision.current_metadata_extraction_id:
        return None
    extraction = db.get(MetadataExtraction, revision.current_metadata_extraction_id)
    if extraction is None or extraction.status not in {"READY", "PARTIAL"}:
        return None
    if extraction.snapshot_id is not None and extraction.snapshot_id != latest_content_snapshot_id(
        db, revision.id
    ):
        return None
    return extraction


def item_facts(db: Session, item: Item, revision: Revision | None) -> ItemFacts:
    parts = [item.part_number, item.name, item.description, item.category]
    if revision is not None and revision.description:
        parts.append(revision.description)
    text = " ".join(part for part in parts if part)
    facts = ItemFacts(item=item, text=text, words=set(words_of(text)))
    extraction = _current_extraction(db, revision)
    if extraction is not None:
        material = (extraction.material or "").strip()
        facts.material = material or None
        facts.mass_kg = extraction.mass_kg
        summary = {
            "material": facts.material,
            "mass_kg": extraction.mass_kg,
            "bounding_box_mm": [
                round(extraction.bbox_x_mm or 0, 3),
                round(extraction.bbox_y_mm or 0, 3),
                round(extraction.bbox_z_mm or 0, 3),
            ],
            "hole_diameter_min_mm": extraction.hole_diameter_min_mm,
            "hole_diameter_max_mm": extraction.hole_diameter_max_mm,
        }
        facts.metadata_summary = {key: value for key, value in summary.items() if value}
    return facts


def _phrase_in(phrase: list[str], words: list[str]) -> bool:
    size = len(phrase)
    return bool(size) and any(words[i : i + size] == phrase for i in range(len(words) - size + 1))


def name_alternatives(name: str) -> list[str]:
    """A class name and the other names it gives in brackets, split at "/":
    "Socket head cap screw (ISO 4762 / DIN 912)" is also "ISO 4762" and "DIN 912"."""
    main = name.split("(", 1)[0].strip()
    inside = [
        part.strip()
        for group in re.findall(r"\(([^)]*)\)", name)
        for part in group.split("/")
        if part.strip()
    ]
    return [text for text in [main or name, *inside] if text]


def _score_text(tree: ClassTree, part_class: PartClass, facts: ItemFacts) -> ClassCandidate:
    words = words_of(facts.text)
    name_words = words_of(part_class.name)
    candidate = ClassCandidate(part_class, 0.0)
    phrases = [(text, words_of(text)) for text in name_alternatives(part_class.name)]
    matched_phrases = [(text, phrase) for text, phrase in phrases if _phrase_in(phrase, words)]
    if matched_phrases:
        text, phrase = max(matched_phrases, key=lambda entry: len(entry[1]))
        candidate.score += 0.6 + 0.05 * min(len(phrase) - 1, 3)
        candidate.reasons.append(f'"{text}" appears in the item text')
    else:
        meaningful = _meaningful(name_words)
        matched = meaningful & facts.words
        if meaningful and matched:
            candidate.score += 0.35 * len(matched) / len(meaningful)
            candidate.reasons.append(
                "item text shares " + ", ".join(f'"{word}"' for word in sorted(matched))
            )
    code_words = words_of(part_class.code)
    if len(part_class.code) >= 3 and _phrase_in(code_words, words):
        candidate.score += 0.3
        candidate.reasons.append(f"class code {part_class.code} appears in the item text")
    if facts.item.category and words_of(facts.item.category) in [phrase for _, phrase in phrases]:
        candidate.score += 0.25
        candidate.reasons.append(f'category is "{facts.item.category}"')
    # A matching parent supports its subclasses a little, so "Socket head" under "Screw"
    # wins over a "Socket head" class elsewhere for "socket head screw".
    for ancestor in tree.path(part_class.id)[:-1]:
        if any(_phrase_in(words_of(text), words) for text in name_alternatives(ancestor.name)):
            candidate.score += 0.1
            candidate.reasons.append(f'parent class "{ancestor.name}" appears in the item text')
    return candidate


def classified_neighbours(db: Session, principal: Principal) -> list[tuple[str, str, uuid.UUID]]:
    """Readable classified items, most recently classified first: (part number, name, class)."""
    conditions = [
        Item.status == "ACTIVE",
        item_scope_condition(db, principal),
    ]
    query = (
        select(Item.part_number, Item.name, ItemClassification.class_id)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .order_by(ItemClassification.updated_at.desc())
        .limit(NEIGHBOUR_LIMIT)
    )
    if not principal.can(ADMINISTER):
        user = user_for_principal(db, principal)
        query = query.outerjoin(Revision, Revision.id == Item.current_revision_id)
        conditions.append(or_(readable_state_condition(), Item.created_by == user.id))
    return [tuple(row) for row in db.execute(query.where(*conditions))]


def _neighbour_votes(
    neighbours: list[tuple[str, str, uuid.UUID]], facts: ItemFacts
) -> dict[uuid.UUID, tuple[float, str]]:
    mine = _meaningful(words_of(facts.item.name))
    votes: dict[uuid.UUID, tuple[float, str]] = {}
    if not mine:
        return votes
    for part_number, name, class_id in neighbours:
        theirs = _meaningful(words_of(name))
        if not theirs:
            continue
        similarity = len(mine & theirs) / len(mine | theirs)
        if similarity < NEIGHBOUR_MIN_SIMILARITY:
            continue
        best = votes.get(class_id)
        if best is None or similarity > best[0]:
            votes[class_id] = (similarity, part_number)
    return votes


def rank_classes(
    tree: ClassTree,
    facts: ItemFacts,
    neighbours: list[tuple[str, str, uuid.UUID]] = (),
) -> list[ClassCandidate]:
    """Active classes that match ``facts``, best first. ``neighbours`` are classified items
    (part number, name, class id) the person may read."""
    active = [row for row in tree.classes.values() if tree.effectively_active(row.id)]
    candidates = {row.id: _score_text(tree, row, facts) for row in active}
    for class_id, (similarity, part_number) in _neighbour_votes(list(neighbours), facts).items():
        candidate = candidates.get(class_id)
        if candidate is None:
            continue  # the neighbour's class is retired now
        candidate.score += 0.45 * similarity
        candidate.reasons.append(f"similarly named {part_number} is in this class")
    ranked = [row for row in candidates.values() if row.score >= MIN_SCORE]
    for row in ranked:
        row.score = round(min(row.score, 1.0), 3)
    # Deeper classes first on a tie: they say more about the part.
    ranked.sort(
        key=lambda row: (-row.score, -len(tree.path(row.part_class.id)), row.part_class.code)
    )
    return ranked


def confidence_of(candidates: list[ClassCandidate]) -> Confidence | None:
    if not candidates:
        return None
    top = candidates[0].score
    margin = top - (candidates[1].score if len(candidates) > 1 else 0.0)
    if top >= 0.75 and margin >= 0.2:
        return "high"
    if top >= 0.5 and margin >= 0.1:
        return "medium"
    return "low"


def attribute_names(attribute: PartClassAttribute) -> set[str]:
    return {attribute.key.casefold(), "_".join(words_of(attribute.label))}


def _validated(attribute: PartClassAttribute, value: Any) -> Any:
    try:
        return normalize_value(attribute, value)
    except ClassificationError:
        return None


def _value_from_text(attribute: PartClassAttribute, facts: ItemFacts) -> tuple[Any, str] | None:
    names = attribute_names(attribute)
    if attribute.data_type == "ENUM":
        found = [
            allowed
            for allowed in attribute.allowed_values or []
            if _phrase_in(words_of(allowed), words_of(facts.text))
        ]
        if len(found) == 1:
            return found[0], f'"{found[0]}" appears in the item text'
        return None
    if attribute.data_type not in ("NUMBER", "INTEGER"):
        return None
    metric = METRIC.search(facts.text)
    if metric and names & DIAMETER_KEYS:
        return metric.group(1), f'thread size from "{metric.group(0)}"'
    if metric and names & LENGTH_KEYS:
        length = metric.group(3) or metric.group(2)
        if length:
            return length, f'length from "{metric.group(0)}"'
    label = re.escape(attribute.label)
    labelled = re.search(
        rf"\b(?:{label}|{re.escape(attribute.key)})\s*[:=]?\s*(\d+(?:\.\d+)?)",
        facts.text,
        re.IGNORECASE,
    )
    if labelled:
        return labelled.group(1), f'"{labelled.group(0)}" in the item text'
    return None


def _value_from_metadata(attribute: PartClassAttribute, facts: ItemFacts) -> tuple[Any, str] | None:
    names = attribute_names(attribute)
    if names & MATERIAL_KEYS and facts.material:
        if attribute.data_type == "ENUM":
            # The allowed value equal to the CAD material, else the longest one inside it
            # ("Stainless steel" in "Stainless Steel 304"), unless two are equally long.
            material_words = words_of(facts.material)
            inside = [
                allowed
                for allowed in attribute.allowed_values or []
                if _phrase_in(words_of(allowed), material_words)
            ]
            exact = [allowed for allowed in inside if words_of(allowed) == material_words]
            if not exact and inside:
                longest = max(len(words_of(allowed)) for allowed in inside)
                exact = [allowed for allowed in inside if len(words_of(allowed)) == longest]
            if len(exact) == 1:
                return exact[0], f'CAD material "{facts.material}"'
            return None
        if attribute.data_type == "TEXT":
            return facts.material, "material from the CAD metadata"
    if names & MASS_KEYS and facts.mass_kg and attribute.data_type == "NUMBER":
        unit = (attribute.unit or "kg").strip().casefold()
        factor = {"kg": 1.0, "g": 1000.0, "lb": 2.20462}.get(unit)
        if factor is not None:
            return round(facts.mass_kg * factor, 4), "mass from the CAD metadata"
    return None


def suggest_values(tree: ClassTree, class_id: uuid.UUID, facts: ItemFacts) -> list[ValueSuggestion]:
    values = []
    for attribute in tree.effective_attributes(class_id):
        found = _value_from_metadata(attribute, facts) or _value_from_text(attribute, facts)
        if found is None:
            continue
        value = _validated(attribute, found[0])
        if value is not None:
            values.append(ValueSuggestion(attribute.key, attribute.label, value, found[1]))
    return values


def _class_prompt(tree: ClassTree, part_class: PartClass) -> dict[str, Any]:
    return {
        "code": part_class.code,
        "path": " > ".join(row.name for row in tree.path(part_class.id)),
        "description": (part_class.description or "")[:300],
        "attributes": [
            {
                "key": attribute.key,
                "label": attribute.label,
                "type": attribute.data_type,
                "unit": attribute.unit,
                "allowed_values": attribute.allowed_values or None,
            }
            for attribute in tree.effective_attributes(part_class.id)
        ],
    }


def _model_value(attribute: PartClassAttribute, raw: str) -> Any:
    if attribute.data_type == "BOOLEAN":
        lowered = raw.strip().casefold()
        if lowered not in ("true", "false", "yes", "no"):
            return None
        return lowered in ("true", "yes")
    return _validated(attribute, raw)


def refine_with_model(
    gateway, tree: ClassTree, facts: ItemFacts, suggestion: Suggestion
) -> Suggestion:
    """Let the model pick a class it was shown and fill values; the rules' answer on failure.

    It is shown the rule candidates first, then, for a tree of up to ``MODEL_WHOLE_TREE``
    active classes, every other active class.
    """
    pool = [row.part_class for row in suggestion.candidates[:MODEL_CANDIDATES]]
    active = [row for row in tree.classes.values() if tree.effectively_active(row.id)]
    if len(active) <= MODEL_WHOLE_TREE:
        shown = {row.id for row in pool}
        pool += sorted((row for row in active if row.id not in shown), key=lambda row: row.code)
    if not pool:
        suggestion.model_status = "skipped"
        return suggestion
    payload = {
        "item": {
            "item_number": facts.item.part_number,
            "name": facts.item.name,
            "description": (facts.item.description or "")[:1000],
            "category": facts.item.category,
            "type": facts.item.part_type,
            "cad_metadata": facts.metadata_summary,
        },
        "candidate_classes": [_class_prompt(tree, row) for row in pool],
    }
    try:
        result = gateway.structured_chat(
            system=SYSTEM_PROMPT, payload=payload, schema=SCHEMA, schema_name=SCHEMA_NAME
        )
    except Exception:  # noqa: BLE001 - best effort: any provider or parsing failure
        logger.info("Classification suggestion model unavailable", exc_info=True)
        suggestion.model_status = "unavailable"
        return suggestion
    by_code = {row.code.casefold(): row for row in pool}
    code = result.get("class_code")
    chosen = by_code.get(str(code).casefold()) if code else None
    if code and chosen is None:
        logger.info("Classification model answered a class outside the candidates")
        suggestion.model_status = "unavailable"
        return suggestion
    suggestion.model_status = "used"
    suggestion.method = "model"
    suggestion.reason = str(result.get("reason") or "")[:500]
    if chosen is None:
        suggestion.class_id = None
        suggestion.confidence = None
        suggestion.values = []
        return suggestion
    if chosen.id not in {row.part_class.id for row in suggestion.candidates}:
        suggestion.candidates.insert(0, ClassCandidate(chosen, 0.0, ["chosen by the AI model"]))
    else:
        chosen_row = next(row for row in suggestion.candidates if row.part_class.id == chosen.id)
        suggestion.candidates.remove(chosen_row)
        suggestion.candidates.insert(0, chosen_row)
    suggestion.class_id = chosen.id
    suggestion.confidence = result.get("confidence") or "low"
    # Values read from CAD metadata and text by rules are kept; the model fills the rest.
    values = {row.key: row for row in suggest_values(tree, chosen.id, facts)}
    attributes = {row.key: row for row in tree.effective_attributes(chosen.id)}
    for entry in result.get("values") or []:
        attribute = attributes.get(str(entry.get("key")))
        if attribute is None or attribute.key in values:
            continue
        value = _model_value(attribute, str(entry.get("value") or ""))
        if value is not None:
            reason = str(entry.get("reason") or "suggested by the AI model")[:200]
            values[attribute.key] = ValueSuggestion(attribute.key, attribute.label, value, reason)
    order = list(attributes)
    suggestion.values = sorted(values.values(), key=lambda row: order.index(row.key))
    return suggestion


def suggest_from_facts(
    tree: ClassTree,
    facts: ItemFacts,
    neighbours: list[tuple[str, str, uuid.UUID]] = (),
    *,
    gateway=None,
    model_enabled: bool = False,
) -> Suggestion:
    candidates = rank_classes(tree, facts, neighbours)
    top = candidates[0] if candidates else None
    suggestion = Suggestion(
        item=facts.item,
        candidates=candidates[:MAX_CANDIDATES],
        class_id=top.part_class.id if top else None,
        confidence=confidence_of(candidates),
        values=suggest_values(tree, top.part_class.id, facts) if top else [],
        reason="; ".join(top.reasons) if top else "",
    )
    if gateway is None:
        suggestion.model_status = "not_configured"
    elif not model_enabled:
        suggestion.model_status = "disabled"
    elif not gateway.chat_enabled:
        suggestion.model_status = "not_configured"
    else:
        suggestion = refine_with_model(gateway, tree, facts, suggestion)
    return suggestion


def suggest_classification(
    db: Session,
    principal: Principal,
    item: Item,
    *,
    tree: ClassTree | None = None,
    neighbours: list[tuple[str, str, uuid.UUID]] | None = None,
    gateway=None,
    model_enabled: bool = False,
) -> Suggestion:
    """``neighbours`` defaults to :func:`classified_neighbours`; pass it to reuse one list."""
    tree = tree or ClassTree.load(db)
    revision = db.get(Revision, item.current_revision_id) if item.current_revision_id else None
    if neighbours is None:
        neighbours = classified_neighbours(db, principal)
    return suggest_from_facts(
        tree,
        item_facts(db, item, revision),
        [row for row in neighbours if row[0] != item.part_number],
        gateway=gateway,
        model_enabled=model_enabled,
    )


def unclassified_items(
    db: Session, principal: Principal, *, limit: int, offset: int, text: str | None = None
) -> tuple[list[Item], int]:
    """Readable active items with no class yet, newest first."""
    conditions = [
        Item.status == "ACTIVE",
        item_scope_condition(db, principal),
        ~select(ItemClassification.item_id).where(ItemClassification.item_id == Item.id).exists(),
    ]
    query = select(Item)
    count = select(func.count()).select_from(Item)
    if not principal.can(ADMINISTER):
        user = user_for_principal(db, principal)
        query = query.outerjoin(Revision, Revision.id == Item.current_revision_id)
        count = count.outerjoin(Revision, Revision.id == Item.current_revision_id)
        conditions.append(
            or_(
                readable_state_condition(), Item.created_by == user.id, imported_item_condition()
            )
        )
    if text and text.strip():
        escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions.append(
            or_(
                Item.part_number.ilike(pattern, escape="\\"),
                Item.name.ilike(pattern, escape="\\"),
                Item.description.ilike(pattern, escape="\\"),
            )
        )
    total = db.scalar(count.where(*conditions)) or 0
    rows = db.scalars(
        query.where(*conditions)
        .order_by(Item.created_at.desc(), Item.part_number)
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), total
