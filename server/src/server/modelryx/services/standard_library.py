"""Standard component library (C2): find classified parts by class, attribute values and status.

One search serves the Library page, the API and Ask Modelryx's ``find_standard_parts`` tool, so
they always agree. Results only include items the principal may read, with a current revision
they may see or imported without a CAD file, ordered so the parts to reuse come first.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import Numeric, and_, case, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from modelryx.core.access import (
    item_scope_condition,
    library_entry_condition,
    readable_state_condition,
)
from modelryx.core.audit import user_for_principal
from modelryx.core.auth import Principal
from modelryx.core.roles import ADMINISTER
from modelryx.models import (
    Item,
    ItemCadName,
    ItemClassification,
    PartClass,
    PartClassAttribute,
    Revision,
)
from modelryx.services.classification import (
    STANDARD_STATUSES,
    ClassificationError,
    ClassTree,
    normalize_value,
)

# Parts to reuse first, parts to avoid last.
STATUS_RANK = {"PREFERRED": 0, "APPROVED": 1, None: 2, "RESTRICTED": 3, "OBSOLETE": 4}
MAX_LIMIT = 100


@dataclass
class AttributeFilter:
    """One condition on an attribute. ``key`` may also be the attribute's label."""

    key: str
    equals: str | float | bool | None = None
    one_of: list[str] = field(default_factory=list)
    min: float | None = None
    max: float | None = None
    contains: str | None = None


@dataclass
class LibraryQuery:
    class_id: uuid.UUID | None = None
    filters: list[AttributeFilter] = field(default_factory=list)
    standard_statuses: list[str] | None = None
    standard_only: bool = True
    text: str | None = None
    limit: int = 25
    offset: int = 0


@dataclass
class LibraryHit:
    item: Item
    revision: Revision | None
    classification: ItemClassification


@dataclass
class LibraryResult:
    hits: list[LibraryHit]
    total: int
    tree: ClassTree
    attributes: list[PartClassAttribute]
    facets: dict[str, dict]
    applied: list[str]


def _singular(text: str) -> str:
    """Case-folded words with simple plurals dropped: "Socket screws" -> "socket screw"."""
    words = []
    for word in " ".join(text.split()).casefold().split(" "):
        if len(word) > 3 and word.endswith("es") and word[-3] in "sxz":
            word = word[:-2]
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def _names(row: PartClass) -> tuple[str, str]:
    return _singular(row.code), _singular(row.name)


def resolve_class(tree: ClassTree, text: str) -> tuple[PartClass | None, list[PartClass]]:
    """A class by id, code or name (exact first, then a unique partial match), ignoring case
    and simple plurals. Returns the class, or ``None`` and the candidates (possibly none)."""
    if not text.strip():
        return None, []
    try:
        by_id = tree.classes.get(uuid.UUID(text.strip()))
        if by_id is not None:
            return by_id, []
    except ValueError:
        pass
    wanted = _singular(text)
    exact = [row for row in tree.classes.values() if wanted in _names(row)]
    if len(exact) == 1:
        return exact[0], []
    if exact:
        return None, sorted(exact, key=lambda row: row.code)
    partial = [
        row for row in tree.classes.values() if any(wanted in name for name in _names(row))
    ]
    if len(partial) == 1:
        return partial[0], []
    return None, sorted(partial, key=lambda row: row.code)


def class_subtree_for_text(db: Session, text: str) -> set[uuid.UUID]:
    """Classes named ``text`` (code or name, ignoring case and plurals) and their subclasses."""
    tree = ClassTree.load(db)
    wanted = _singular(text)
    found: set[uuid.UUID] = set()
    for row in tree.classes.values():
        if wanted in _names(row):
            found |= tree.subtree_ids(row.id)
    return found


def _attribute_for(attributes: list[PartClassAttribute], key: str) -> PartClassAttribute:
    wanted = " ".join(key.split()).casefold()
    for attribute in attributes:
        if wanted in (attribute.key.casefold(), attribute.label.casefold()):
            return attribute
    names = ", ".join(attribute.label for attribute in attributes) or "none"
    raise ClassificationError(f'This class has no attribute "{key}". Attributes: {names}')


def _condition(attribute: PartClassAttribute, rule: AttributeFilter):
    values = ItemClassification.attribute_values
    raw = values[attribute.key]
    text = values[attribute.key].astext
    present = values.has_key(attribute.key)
    label = attribute.label
    if attribute.data_type in ("NUMBER", "INTEGER"):
        number = cast(text, Numeric)
        numeric = func.jsonb_typeof(raw) == "number"
        parts = [present, numeric]
        described = []
        if rule.equals is not None:
            value = normalize_value(attribute, rule.equals)
            parts.append(number == value)
            described.append(f"= {value}")
        if rule.min is not None:
            parts.append(number >= rule.min)
            described.append(f">= {rule.min:g}")
        if rule.max is not None:
            parts.append(number <= rule.max)
            described.append(f"<= {rule.max:g}")
        if len(parts) == 2:
            raise ClassificationError(f"Give a value, min or max for {label}")
        unit = f" {attribute.unit}" if attribute.unit else ""
        # and_ keeps the cast behind the type check, so text never reaches ::numeric.
        return case((and_(present, numeric), and_(*parts[2:])), else_=False), (
            f"{label} {' and '.join(described)}{unit}"
        )
    if rule.min is not None or rule.max is not None:
        raise ClassificationError(f"{label} is not a number; min and max do not apply")
    if attribute.data_type == "BOOLEAN":
        if not isinstance(rule.equals, bool):
            raise ClassificationError(f"{label} needs equals true or false")
        return and_(present, text == ('true' if rule.equals else 'false')), (
            f"{label} = {'yes' if rule.equals else 'no'}"
        )
    if attribute.data_type == "ENUM":
        choices = list(rule.one_of) + ([rule.equals] if rule.equals is not None else [])
        if not choices:
            raise ClassificationError(f"Give one or more values for {label}")
        allowed = [normalize_value(attribute, str(choice)) for choice in choices]
        return and_(present, text.in_(allowed)), f"{label} in {', '.join(allowed)}"
    # TEXT: equals is case-insensitive equality, contains a case-insensitive substring.
    if rule.contains:
        needle = rule.contains.strip()
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return and_(present, text.ilike(f"%{escaped}%", escape="\\")), (
            f'{label} contains "{needle}"'
        )
    if rule.equals is not None:
        value = " ".join(str(rule.equals).split())
        return and_(present, func.lower(text) == value.casefold()), f'{label} = "{value}"'
    raise ClassificationError(f"Give equals or contains for {label}")


def readable_conditions(db: Session, principal: Principal) -> list:
    """Active items the person may read. The query must outer join the current ``Revision``."""
    conditions = [Item.status == "ACTIVE", item_scope_condition(db, principal)]
    if not principal.can(ADMINISTER):
        user = user_for_principal(db, principal)
        conditions.append(
            or_(readable_state_condition(), Item.created_by == user.id, library_entry_condition())
        )
    return conditions


def search_library(db: Session, principal: Principal, query: LibraryQuery) -> LibraryResult:
    tree = ClassTree.load(db)
    if query.class_id is not None and query.class_id not in tree.classes:
        raise ClassificationError("Class not found")
    attributes = tree.effective_attributes(query.class_id) if query.class_id else []
    if query.filters and query.class_id is None:
        raise ClassificationError("Choose a class to filter by its attributes")

    conditions = readable_conditions(db, principal)
    applied: list[str] = []
    if query.class_id is not None:
        conditions.append(ItemClassification.class_id.in_(tree.subtree_ids(query.class_id)))
        applied.append(f"class {' › '.join(row.name for row in tree.path(query.class_id))}")
    statuses = [value.upper() for value in query.standard_statuses or []]
    unknown = set(statuses) - set(STANDARD_STATUSES)
    if unknown:
        raise ClassificationError("Unknown standard status: " + ", ".join(sorted(unknown)))
    if statuses:
        conditions.append(ItemClassification.standard_status.in_(statuses))
        applied.append("status " + ", ".join(value.title() for value in statuses))
    elif query.standard_only:
        conditions.append(ItemClassification.standard_status.is_not(None))
        applied.append("standard parts only")
    base_conditions = list(conditions)
    for rule in query.filters:
        attribute = _attribute_for(attributes, rule.key)
        condition, described = _condition(attribute, rule)
        conditions.append(condition)
        applied.append(described)
    if query.text and query.text.strip():
        needle = query.text.strip()
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions.append(
            or_(
                Item.part_number.ilike(pattern, escape="\\"),
                Item.name.ilike(pattern, escape="\\"),
                Item.description.ilike(pattern, escape="\\"),
                exists().where(
                    ItemCadName.item_id == Item.id, ItemCadName.name.ilike(pattern, escape="\\")
                ),
            )
        )
        applied.append(f'text "{needle}"')

    joined = (
        select(Item, Revision, ItemClassification)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .outerjoin(Revision, Revision.id == Item.current_revision_id)
    )
    total = (
        db.scalar(
            select(func.count())
            .select_from(Item)
            .join(ItemClassification, ItemClassification.item_id == Item.id)
            .outerjoin(Revision, Revision.id == Item.current_revision_id)
            .where(*conditions)
        )
        or 0
    )
    rank = case(
        *[
            (ItemClassification.standard_status == status, value)
            for status, value in STATUS_RANK.items()
            if status is not None
        ],
        else_=STATUS_RANK[None],
    )
    limit = max(1, min(query.limit, MAX_LIMIT))
    rows = db.execute(
        joined.where(*conditions)
        .order_by(rank, Item.part_number)
        .limit(limit)
        .offset(max(0, query.offset))
    ).all()
    hits = [LibraryHit(item, revision, row) for item, revision, row in rows]
    facets = _facets(db, attributes, base_conditions) if query.class_id else {}
    return LibraryResult(hits, total, tree, attributes, facets, applied)


def _facets(db: Session, attributes, conditions) -> dict[str, dict]:
    """Value counts of list and yes/no attributes, and number ranges, before attribute filters.

    They describe the class's parts the person may read, so the page can offer real values."""
    scoped = (
        select(ItemClassification.attribute_values.label("values"))
        .select_from(Item)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .outerjoin(Revision, Revision.id == Item.current_revision_id)
        .where(*conditions)
        .subquery()
    )
    facets: dict[str, dict] = {}
    for attribute in attributes:
        column = scoped.c["values"][attribute.key]
        present = scoped.c["values"].has_key(attribute.key)
        if attribute.data_type in ("ENUM", "BOOLEAN"):
            rows = db.execute(
                select(column.astext, func.count()).where(present).group_by(column.astext)
            ).all()
            facets[attribute.key] = {"counts": {value: count for value, count in rows}}
        elif attribute.data_type in ("NUMBER", "INTEGER"):
            numeric = func.jsonb_typeof(column) == "number"
            number = case((numeric, cast(column.astext, Numeric)), else_=None)
            low, high = db.execute(select(func.min(number), func.max(number))).one()
            if low is not None:
                facets[attribute.key] = {"min": float(low), "max": float(high)}
    return facets


def formatted_value(attribute: PartClassAttribute, values: dict) -> str:
    value = (values or {}).get(attribute.key)
    if attribute.data_type == "BOOLEAN":
        return "yes" if value else "no"
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return f"{text} {attribute.unit}" if attribute.unit else text
