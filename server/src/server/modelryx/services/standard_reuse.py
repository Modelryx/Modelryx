"""Standard parts to use instead of a new one.

Two ways find them, both from recorded data and without an AI provider:

* **CAD name**: the item or its file has a name that a CAD system uses for a library part.
* **Attributes**: the part has, or its name suggests, a class with a recommended part of the
  same sizes. A different or unknown material is stated, since it can be intended.

A match is a hint for the designer; nothing is replaced.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import case, exists, or_, select
from sqlalchemy.orm import Session

from modelryx.core.auth import Principal
from modelryx.models import (
    ArtifactFile,
    Item,
    ItemCadName,
    ItemClassification,
    PartClassAttribute,
    Revision,
)
from modelryx.services.classification import RECOMMENDED_STATUSES, ClassTree
from modelryx.services.classification_suggest import (
    MASS_KEYS,
    MATERIAL_KEYS,
    attribute_names,
    classified_neighbours,
    confidence_of,
    item_facts,
    rank_classes,
    suggest_values,
)
from modelryx.services.standard_library import formatted_value, readable_conditions

MAX_MATCHES = 5
MAX_COMPARED = 200
SIZE_TYPES = {"ENUM", "NUMBER", "INTEGER"}
_ENDING = re.compile(
    r"\.(ipt|iam|sldprt|sldasm|par|psm|asm|prt|fcstd|step|stp|dwg|catpart)(\.\d+)?$", re.IGNORECASE
)
State = Literal["checked", "not_checked", "already_standard", "no_standard_parts", "no_class"]


def name_key(name: str) -> str:
    """The name to compare: "ISO 4762 - M6 × 20.ipt" and "iso_4762 M6x20" are the same."""
    text = _ENDING.sub("", name.strip()).casefold().replace("×", "x")
    # A comma or point between digits belongs to the number: M2.5 is not M25.
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = re.sub(r"[^\w.]+|_+", " ", text)
    text = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "x", text)
    return " ".join(text.split())[:255]


@dataclass
class ReuseMatch:
    item: Item
    # None while nobody has added a CAD file.
    revision: Revision | None
    status: str
    # The CAD name that matched, with its CAD system.
    cad_name: str | None = None
    same: list[str] = field(default_factory=list)
    different: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def described(self) -> str:
        head = f"{self.item.part_number} ({self.item.name}) is {_article(self.status)} part"
        if self.cad_name:
            return f"{head} known as {self.cad_name}."
        text = f"{head} with the same {_listed(self.same)}."
        if self.different:
            text += f" It differs in {_listed(self.different)}."
        if self.unknown:
            text += f" Not known for this part: {', '.join(self.unknown)}."
        return text


def _article(status: str) -> str:
    return "an approved standard" if status == "APPROVED" else "a preferred standard"


def _listed(values: list[str]) -> str:
    return values[0] if len(values) == 1 else f"{', '.join(values[:-1])} and {values[-1]}"


@dataclass
class ReuseReport:
    state: State
    matches: list[ReuseMatch] = field(default_factory=list)


def _recommended(db: Session, principal: Principal, item: Item):
    rank = case((ItemClassification.standard_status == "PREFERRED", 0), else_=1)
    return (
        select(Item, Revision, ItemClassification)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .outerjoin(Revision, Revision.id == Item.current_revision_id)
        .where(
            *readable_conditions(db, principal),
            Item.id != item.id,
            ItemClassification.standard_status.in_(RECOMMENDED_STATUSES),
        )
        .order_by(rank, Item.part_number)
    )


def find_standard_parts_to_reuse(
    db: Session, principal: Principal, item: Item, revision: Revision
) -> ReuseReport:
    """Callers must already have authorized ``revision`` for ``principal``."""
    if item.part_type != "PART":
        return ReuseReport("not_checked")
    own = db.get(ItemClassification, item.id)
    if own is not None and own.standard_status in RECOMMENDED_STATUSES:
        return ReuseReport("already_standard")
    if not db.scalar(
        select(exists().where(ItemClassification.standard_status.in_(RECOMMENDED_STATUSES)))
    ):
        return ReuseReport("no_standard_parts")
    query = _recommended(db, principal, item)
    by_name = _by_cad_name(db, query, item, revision)
    if by_name:
        return ReuseReport("checked", by_name)
    found = _class_and_values(db, principal, item, revision, own)
    if found is None:
        return ReuseReport("no_class")
    tree, class_id, values = found
    return ReuseReport("checked", _by_attributes(db, query, tree, class_id, values))


def _by_cad_name(db: Session, query, item: Item, revision: Revision) -> list[ReuseMatch]:
    files = db.scalars(
        select(ArtifactFile.original_filename)
        .where(
            ArtifactFile.revision_id == revision.id,
            ArtifactFile.kind == "NATIVE",
            ArtifactFile.state == "VERIFIED",
        )
        .limit(20)
    )
    keys = {name_key(text) for text in (item.name, item.part_number, *files)} - {""}
    rows = db.execute(
        query.join(ItemCadName, ItemCadName.item_id == Item.id)
        .add_columns(ItemCadName)
        .where(ItemCadName.name_key.in_(keys))
        .limit(MAX_COMPARED)
    )
    matches: dict[uuid.UUID, ReuseMatch] = {}
    for part, part_revision, row, name in rows:
        shown = f"“{name.name}”" + (f" in {name.cad_system}" if name.cad_system else "")
        matches.setdefault(
            part.id, ReuseMatch(part, part_revision, row.standard_status, cad_name=shown)
        )
    return list(matches.values())[:MAX_MATCHES]


def _class_and_values(
    db: Session,
    principal: Principal,
    item: Item,
    revision: Revision,
    own: ItemClassification | None,
) -> tuple[ClassTree, uuid.UUID, dict[str, Any]] | None:
    """The part's class, or the one its name suggests, with all values known for it."""
    tree = ClassTree.load(db)
    facts = item_facts(db, item, revision)
    if own is not None:
        class_id, recorded = own.class_id, own.attribute_values or {}
    else:
        candidates = rank_classes(tree, facts, classified_neighbours(db, principal))
        if confidence_of(candidates) not in {"high", "medium"}:
            return None
        class_id, recorded = candidates[0].part_class.id, {}
    suggested = {row.key: row.value for row in suggest_values(tree, class_id, facts)}
    return tree, class_id, {**suggested, **recorded}


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    return left == right


def _by_attributes(
    db: Session, query, tree: ClassTree, class_id: uuid.UUID, values: dict[str, Any]
) -> list[ReuseMatch]:
    query = query.where(ItemClassification.class_id.in_(tree.subtree_ids(class_id)))
    for attribute in tree.effective_attributes(class_id):
        if _is_size(attribute) and attribute.key in values:
            # Leave out other sizes in the database; a part without the value stays.
            known = ItemClassification.attribute_values
            query = query.where(
                or_(
                    known.contains({attribute.key: values[attribute.key]}),
                    ~known.has_key(attribute.key),
                )
            )
    matches = []
    for part, part_revision, row in db.execute(query.limit(MAX_COMPARED)):
        match = ReuseMatch(part, part_revision, row.standard_status)
        if _compare(match, tree.effective_attributes(row.class_id), row, values):
            matches.append(match)
    matches.sort(key=lambda match: (len(match.different), len(match.unknown)))
    return matches[:MAX_MATCHES]


def _is_size(attribute: PartClassAttribute) -> bool:
    """A value that decides whether the part fits, so it must be known and the same."""
    return attribute.data_type in SIZE_TYPES and not (
        attribute_names(attribute) & (MATERIAL_KEYS | MASS_KEYS)
    )


def _compare(
    match: ReuseMatch,
    attributes: list[PartClassAttribute],
    row: ItemClassification,
    values: dict[str, Any],
) -> bool:
    """Fill what is the same, different and unknown. False when the part cannot replace ours."""
    compared = [
        attribute for attribute in attributes if not attribute_names(attribute) & MASS_KEYS
    ]
    some_required = any(attribute.required for attribute in compared)
    for attribute in compared:
        theirs = (row.attribute_values or {}).get(attribute.key)
        if theirs is None:
            continue
        ours = values.get(attribute.key)
        shown = f"{attribute.label} ({formatted_value(attribute, row.attribute_values)})"
        if ours is None:
            if _is_size(attribute) and (attribute.required or not some_required):
                return False
            match.unknown.append(attribute.label)
        elif _equal(ours, theirs):
            match.same.append(shown)
        elif attribute_names(attribute) & MATERIAL_KEYS:
            match.different.append(
                f"{shown[:-1]}, this part has {formatted_value(attribute, values)})"
            )
        else:
            return False
    return len(match.same) >= min(2, len(compared))
