"""Rules for the part class tree, inherited attributes and item attribute values.

The tree is small (hundreds of classes at most), so it is loaded whole and walked in Python.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.models import ItemClassification, PartClass, PartClassAttribute

STANDARD_STATUSES = ("PREFERRED", "APPROVED", "RESTRICTED", "OBSOLETE")
# Statuses that recommend a part for reuse, so its required attributes must be filled.
RECOMMENDED_STATUSES = ("PREFERRED", "APPROVED")
MAX_TEXT_VALUE = 500


class ClassificationError(ValueError):
    """A request breaks a classification rule; the message is safe to show to the user."""


@dataclass
class ClassTree:
    classes: dict[uuid.UUID, PartClass]
    attributes: dict[uuid.UUID, list[PartClassAttribute]] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session) -> ClassTree:
        classes = {row.id: row for row in db.scalars(select(PartClass))}
        attributes: dict[uuid.UUID, list[PartClassAttribute]] = {}
        for row in db.scalars(
            select(PartClassAttribute).order_by(
                PartClassAttribute.sort_order, PartClassAttribute.label
            )
        ):
            attributes.setdefault(row.class_id, []).append(row)
        return cls(classes, attributes)

    def path(self, class_id: uuid.UUID) -> list[PartClass]:
        """Classes from the root down to ``class_id``."""
        chain: list[PartClass] = []
        seen: set[uuid.UUID] = set()
        current = self.classes.get(class_id)
        while current is not None and current.id not in seen:
            seen.add(current.id)
            chain.append(current)
            current = self.classes.get(current.parent_id) if current.parent_id else None
        return list(reversed(chain))

    def children(self, class_id: uuid.UUID | None) -> list[PartClass]:
        return [row for row in self.classes.values() if row.parent_id == class_id]

    def subtree_ids(self, class_id: uuid.UUID) -> set[uuid.UUID]:
        found = {class_id}
        frontier = [class_id]
        while frontier:
            parent = frontier.pop()
            for child in self.children(parent):
                if child.id not in found:
                    found.add(child.id)
                    frontier.append(child.id)
        return found

    def effectively_active(self, class_id: uuid.UUID) -> bool:
        return all(row.is_active for row in self.path(class_id))

    def effective_attributes(self, class_id: uuid.UUID) -> list[PartClassAttribute]:
        """Inherited attributes first (root to leaf), then the class's own."""
        return [
            attribute
            for row in self.path(class_id)
            for attribute in self.attributes.get(row.id, [])
        ]

    def keys_on_path_and_below(self, class_id: uuid.UUID) -> set[str]:
        """Attribute keys a new attribute on ``class_id`` would collide with."""
        related = {row.id for row in self.path(class_id)} | self.subtree_ids(class_id)
        return {attribute.key for owner in related for attribute in self.attributes.get(owner, [])}


def normalize_value(attribute: PartClassAttribute, value):
    """Return ``value`` in its stored form, or ``None`` when it means "no value"."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    label = attribute.label
    kind = attribute.data_type
    if kind == "TEXT":
        if not isinstance(value, str | int | float) or isinstance(value, bool):
            raise ClassificationError(f"{label} must be text")
        text = " ".join(str(value).split())
        if len(text) > MAX_TEXT_VALUE:
            raise ClassificationError(f"{label} must be at most {MAX_TEXT_VALUE} characters")
        return text
    if kind == "BOOLEAN":
        if isinstance(value, bool):
            return value
        raise ClassificationError(f"{label} must be true or false")
    if kind in ("NUMBER", "INTEGER"):
        if isinstance(value, bool):
            raise ClassificationError(f"{label} must be a number")
        number = value
        if isinstance(value, str):
            try:
                number = float(value.strip())
            except ValueError:
                raise ClassificationError(f"{label} must be a number") from None
        if not isinstance(number, int | float) or not math.isfinite(number):
            raise ClassificationError(f"{label} must be a number")
        if kind == "INTEGER":
            if float(number) != int(number):
                raise ClassificationError(f"{label} must be a whole number")
            return int(number)
        return int(number) if float(number).is_integer() else float(number)
    if kind == "ENUM":
        if not isinstance(value, str):
            raise ClassificationError(f"{label} must be one of the listed values")
        wanted = " ".join(value.split()).casefold()
        for allowed in attribute.allowed_values or []:
            if allowed.casefold() == wanted:
                return allowed
        choices = ", ".join(attribute.allowed_values or [])
        raise ClassificationError(f"{label} must be one of: {choices}")
    raise ClassificationError(f"{label} has an unknown type")


def normalize_values(attributes: Iterable[PartClassAttribute], values: dict) -> dict:
    by_key = {attribute.key: attribute for attribute in attributes}
    unknown = sorted(set(values) - set(by_key))
    if unknown:
        raise ClassificationError(
            "This class has no attribute " + ", ".join(f'"{key}"' for key in unknown)
        )
    stored = {}
    for key, value in values.items():
        normalized = normalize_value(by_key[key], value)
        if normalized is not None:
            stored[key] = normalized
    return stored


def missing_required(attributes: Iterable[PartClassAttribute], values: dict) -> list[str]:
    return [
        attribute.key
        for attribute in attributes
        if attribute.required and values.get(attribute.key) is None
    ]


def normalize_allowed_values(data_type: str, values: list[str] | None) -> list[str]:
    values = values or []
    if data_type != "ENUM":
        if values:
            raise ClassificationError("Only list attributes have allowed values")
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = " ".join(str(value).split())
        if not text or len(text) > 100:
            raise ClassificationError("Each allowed value must be 1 to 100 characters")
        if text.casefold() in seen:
            raise ClassificationError(f'"{text}" is listed twice')
        seen.add(text.casefold())
        cleaned.append(text)
    if not cleaned:
        raise ClassificationError("A list attribute needs at least one allowed value")
    if len(cleaned) > 200:
        raise ClassificationError("A list attribute can have at most 200 allowed values")
    return cleaned


def attribute_usage(db: Session, tree: ClassTree, attribute: PartClassAttribute) -> int:
    """How many classified items hold a value for ``attribute``."""
    return (
        db.scalar(
            select(func.count())
            .select_from(ItemClassification)
            .where(
                ItemClassification.class_id.in_(tree.subtree_ids(attribute.class_id)),
                ItemClassification.attribute_values.has_key(attribute.key),
            )
        )
        or 0
    )


def values_in_use(db: Session, tree: ClassTree, attribute: PartClassAttribute) -> set[str]:
    """Distinct stored values of a list attribute."""
    rows = db.scalars(
        select(ItemClassification.attribute_values[attribute.key].astext)
        .where(
            ItemClassification.class_id.in_(tree.subtree_ids(attribute.class_id)),
            ItemClassification.attribute_values.has_key(attribute.key),
        )
        .distinct()
    )
    return {row for row in rows if row is not None}


def item_counts(db: Session) -> dict[uuid.UUID, int]:
    return dict(
        db.execute(
            select(ItemClassification.class_id, func.count()).group_by(ItemClassification.class_id)
        ).all()
    )


def item_class_labels(
    db: Session, item_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[uuid.UUID, str, str | None]]:
    """Class id, class name and standard status for each classified item."""
    ids = list(item_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(
            ItemClassification.item_id,
            ItemClassification.class_id,
            PartClass.name,
            ItemClassification.standard_status,
        )
        .join(PartClass, PartClass.id == ItemClassification.class_id)
        .where(ItemClassification.item_id.in_(ids))
    )
    return {item_id: (class_id, name, status) for item_id, class_id, name, status in rows}


def apply_class_labels(db: Session, responses) -> None:
    """Fill ``class_id``, ``class_name`` and ``standard_status`` on item responses."""
    labels = item_class_labels(db, [response.id for response in responses])
    for response in responses:
        if response.id in labels:
            response.class_id, response.class_name, response.standard_status = labels[response.id]
