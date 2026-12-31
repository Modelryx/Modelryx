"""Imports a list of items with their properties, such as the parts list of an earlier system.

A row with a new item number becomes an item without a CAD file, which everybody who may access
it can find in the Library. A row with a known number can change that item. An empty cell never
changes anything. A preview runs the same code and only leaves out the writing.

See docs/architecture/item-import.md.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from modelryx.core.access import (
    imported_item_condition,
    item_scope_condition,
    readable_state_condition,
)
from modelryx.core.audit import record_audit
from modelryx.core.auth import Principal
from modelryx.core.roles import ADMINISTER, REVIEW
from modelryx.models import (
    Item,
    ItemClassification,
    ItemNumberTemplate,
    ItemProject,
    PartClass,
    PartClassAttribute,
    Project,
    Revision,
)
from modelryx.services.classification import (
    RECOMMENDED_STATUSES,
    ClassificationError,
    ClassTree,
    missing_required,
)
from modelryx.services.item_numbers import allocate_item_number
from modelryx.services.standard_part_import import (
    ATTRIBUTE_PREFIX,
    ITEM_NUMBER,
    MAX_DESCRIPTION,
    MAX_NAME,
    cell_value,
    title_key,
)
from modelryx.services.table_import import Value

ITEM_FIELDS = ("item_number", "name", "description", "category", "item_type", "class")
MAX_IMPORT_ROWS = 10_000
MAX_CATEGORY = 100
# Unresolved components of assemblies have such numbers, and the Library leaves them out.
_RESERVED_PREFIX = "AUTO-"
_TITLES = {
    "item_number": {
        "item number", "item no", "item", "part number", "part no", "number", "article number",
        "article no", "material number", "drawing number", "stock number",
    },
    "name": {"name", "item name", "part name", "title", "designation"},
    "description": {"description", "long description", "comment", "remarks", "notes"},
    "category": {"category", "item category", "product group", "group"},
    "item_type": {"type", "item type", "part type"},
    "class": {"class", "part class", "class name", "class code", "class path", "classification"},
}  # fmt: skip
_TYPES = {
    "part": "PART",
    "component": "PART",
    "assembly": "ASSEMBLY",
    "asm": "ASSEMBLY",
    "subassembly": "ASSEMBLY",
    "sub assembly": "ASSEMBLY",
}


class ItemImportError(ValueError):
    """The whole list cannot be imported; the message is safe to show to the user."""


@dataclass
class Change:
    label: str
    before: Any
    after: Any


@dataclass
class ItemRow:
    line: int
    result: Literal["new", "update", "unchanged", "error"] = "error"
    # Why the row has a problem, or what the person should know about it.
    messages: list[str] = field(default_factory=list)
    item_id: uuid.UUID | None = None
    # None for a new item that gets its number from the template.
    item_number: str | None = None
    name: str | None = None
    item_type: str | None = None
    class_name: str | None = None
    changes: list[Change] = field(default_factory=list)
    # The rest is only used while importing.
    fields: dict[str, str] = field(default_factory=dict)
    class_id: uuid.UUID | None = None
    values: dict[str, Any] | None = None

    @property
    def message(self) -> str:
        return ". ".join(self.messages)


def attribute_choices(tree: ClassTree) -> list[PartClassAttribute]:
    """One attribute for each key in use by an active class. Classes can share a key."""
    found: dict[str, PartClassAttribute] = {}
    for class_id in tree.classes:
        if tree.effectively_active(class_id):
            for attribute in tree.attributes.get(class_id, []):
                found.setdefault(attribute.key, attribute)
    return sorted(found.values(), key=lambda row: row.label.casefold())


def suggest_item_columns(titles: Sequence[str], tree: ClassTree) -> dict[str, int]:
    """The column for each target whose title says so."""
    found: dict[str, int] = {}
    keys = [title_key(title) for title in titles]

    def take(target: str, names: set[str]) -> None:
        for index, key in enumerate(keys):
            if key in names and index not in found.values():
                found[target] = index
                return

    for target in ITEM_FIELDS:
        take(target, _TITLES[target])
    names: dict[str, set[str]] = {}
    for rows in tree.attributes.values():
        for row in rows:
            names.setdefault(row.key, set()).update({title_key(row.key), title_key(row.label)})
    for attribute in attribute_choices(tree):
        take(ATTRIBUTE_PREFIX + attribute.key, names[attribute.key])
    return found


class _Classes:
    """Finds a class by its code, its name or its path."""

    def __init__(self, tree: ClassTree):
        self.tree = tree
        self.by_code = {row.code.casefold(): row for row in tree.classes.values()}
        self.by_name: dict[str, list[PartClass]] = {}
        for row in tree.classes.values():
            path = "/".join(entry.name for entry in tree.path(row.id))
            for name in {self._key(row.name), self._key(path)}:
                self.by_name.setdefault(name, []).append(row)

    @staticmethod
    def _key(text: str) -> str:
        parts = text.replace("›", "/").replace(">", "/").split("/")
        return "/".join(" ".join(part.split()).casefold() for part in parts)

    def find(self, text: str) -> PartClass:
        row = self.by_code.get(text.casefold())
        if row is not None:
            return row
        rows = self.by_name.get(self._key(text), [])
        # A retired class does not make the name of an active one ambiguous.
        rows = [entry for entry in rows if self.tree.effectively_active(entry.id)] or rows
        if not rows:
            raise ClassificationError(f'There is no class "{text[:100]}"')
        if len(rows) > 1:
            codes = ", ".join(sorted(entry.code for entry in rows))
            raise ClassificationError(
                f'Several classes are called "{text[:100]}". Use the code: {codes}'
            )
        return rows[0]


def _same(old: str | None, new: str) -> bool:
    # The file has no line breaks, so they are not a difference.
    return " ".join((old or "").split()) == new


class _Import:
    def __init__(
        self,
        db: Session,
        principal: Principal,
        tree: ClassTree,
        columns: dict[str, int],
        default_class: uuid.UUID | None,
        update: bool,
    ):
        self.db = db
        self.tree = tree
        self.columns = columns
        self.default_class = default_class
        self.update = update
        self.governs = principal.can(REVIEW) or principal.can(ADMINISTER)
        self.classes = _Classes(tree)
        # Thousands of rows have the same few classes.
        self._attributes: dict[uuid.UUID, dict[str, PartClassAttribute]] = {}
        self.labels = {row.key: row.label for row in attribute_choices(tree)}

    def attributes(self, class_id: uuid.UUID) -> dict[str, PartClassAttribute]:
        if class_id not in self._attributes:
            self._attributes[class_id] = {
                row.key: row for row in self.tree.effective_attributes(class_id)
            }
        return self._attributes[class_id]

    def class_name(self, class_id: uuid.UUID | None) -> str | None:
        row = self.tree.classes.get(class_id) if class_id else None
        return row.name if row else None

    def read(self, line: int, cells: Sequence[Value]) -> ItemRow:
        """The cells of the item itself. What depends on the existing item comes later."""
        row = ItemRow(line=line)
        for target in ITEM_FIELDS:
            index = self.columns.get(target)
            value = cells[index] if index is not None and index < len(cells) else None
            text = " ".join(str(value).split()) if value is not None else ""
            if text:
                row.fields[target] = text
        number = row.fields.get("item_number")
        row.item_number, row.name = number, row.fields.get("name")
        if number and not ITEM_NUMBER.fullmatch(number):
            row.messages.append(
                f'Item number "{number[:100]}" can only have letters, digits, ".", "_" and "-", '
                "and up to 100 of them"
            )
        for target, label, limit in (
            ("name", "name", MAX_NAME),
            ("category", "category", MAX_CATEGORY),
            ("description", "description", MAX_DESCRIPTION),
        ):
            if len(row.fields.get(target, "")) > limit:
                row.messages.append(f"The {label} has more than {limit:,} characters")
        if kind := row.fields.get("item_type"):
            row.item_type = _TYPES.get(title_key(kind))
            if row.item_type is None:
                row.messages.append(f'The type must be Part or Assembly, not "{kind[:100]}"')
        if name := row.fields.get("class"):
            try:
                row.class_id = self.classes.find(name).id
            except ClassificationError as error:
                row.messages.append(str(error))
        return row

    def classify(
        self, row: ItemRow, cells: Sequence[Value], current: ItemClassification | None
    ) -> list[str]:
        """Set the class and values that the item will have. Returns the problems."""
        class_id = row.class_id or (current.class_id if current else self.default_class)
        given = {
            target.removeprefix(ATTRIBUTE_PREFIX): cells[index]
            for target, index in self.columns.items()
            if target.startswith(ATTRIBUTE_PREFIX) and index < len(cells)
            if cells[index] not in (None, "")
        }
        if class_id is None:
            if given:
                row.messages.append(
                    "Left out, since the item has no class: " + self._names(given)
                )
            return []
        row.class_id = class_id
        attributes = self.attributes(class_id)
        problems = []
        values = {
            key: value
            for key, value in ((current.attribute_values or {}) if current else {}).items()
            if current.class_id == class_id
        }
        if current and current.class_id != class_id:
            # What fits the new class stays; the rest is in the list of changes.
            for key, value in (current.attribute_values or {}).items():
                if key in attributes:
                    try:
                        values[key] = cell_value(attributes[key], value)
                    except ClassificationError:
                        continue
        for key, value in given.items():
            if key not in attributes:
                continue
            try:
                values[key] = cell_value(attributes[key], value)
            except ClassificationError as error:
                problems.append(str(error))
        row.values = {key: value for key, value in values.items() if value is not None}
        if (current is None or current.class_id != class_id) and not self.tree.effectively_active(
            class_id
        ):
            problems.append(f"The class {self.class_name(class_id)} is retired")
        if problems:
            return problems
        if other := given.keys() - attributes.keys():
            row.messages.append(
                f"Left out, since {self.class_name(class_id)} does not have it: "
                + self._names(other)
            )
        return []

    def _names(self, keys) -> str:
        return ", ".join(sorted(self.labels.get(key, key) for key in keys))

    def missing(self, row: ItemRow) -> list[str]:
        attributes = self.attributes(row.class_id)
        keys = missing_required(attributes.values(), row.values or {})
        return [attributes[key].label for key in keys]

    def check_new(self, row: ItemRow, cells: Sequence[Value]) -> None:
        problems = []
        if not row.name:
            problems.append("The name is missing")
        if row.item_number and row.item_number.upper().startswith(_RESERVED_PREFIX):
            problems.append(f"Item numbers that start with {_RESERVED_PREFIX} are reserved")
        row.item_type = row.item_type or "PART"
        problems += self.classify(row, cells, None)
        if problems:
            row.messages = problems
            return
        row.result = "new"
        if row.class_id and (missing := self.missing(row)):
            row.messages.append("Missing: " + ", ".join(missing))

    def check_existing(
        self,
        row: ItemRow,
        cells: Sequence[Value],
        item: Item,
        current: ItemClassification | None,
    ) -> None:
        row.item_id, row.item_number = item.id, item.part_number
        if not self.update:
            row.result, row.name, row.item_type = "unchanged", item.name, item.part_type
            row.class_id = current.class_id if current else None
            row.messages = ["Already in Modelryx"]
            return
        if row.item_type and row.item_type != item.part_type:
            kind = "an assembly" if item.part_type == "ASSEMBLY" else "a part"
            row.messages = [f"{item.part_number} is {kind} in Modelryx, which cannot be changed"]
            return
        row.item_type = item.part_type
        problems = self.classify(row, cells, current)
        for name, label in (
            ("name", "Name"),
            ("description", "Description"),
            ("category", "Category"),
        ):
            new = row.fields.get(name)
            if new and not _same(getattr(item, name), new):
                row.changes.append(Change(label, getattr(item, name), new))
        changes = [] if problems else self._class_changes(row, current)
        if changes and current is not None and current.standard_status is not None:
            if not self.governs:
                problems.append(
                    "This is a standard part; a reviewer or administrator must change its class "
                    "and properties"
                )
            elif current.standard_status in RECOMMENDED_STATUSES and (missing := self.missing(row)):
                problems.append(
                    f"{current.standard_status.title()} parts need every required property: "
                    + ", ".join(missing)
                )
        row.name = row.name or item.name
        if problems:
            row.messages, row.changes = problems, []
            return
        if not changes:
            row.values = None
        row.changes += changes
        row.result = "update" if row.changes else "unchanged"

    def _class_changes(self, row: ItemRow, current: ItemClassification | None) -> list[Change]:
        if row.class_id is None:
            return []
        changes = []
        old_id = current.class_id if current else None
        old = (current.attribute_values or {}) if current else {}
        if old_id != row.class_id:
            changes.append(Change("Class", self.class_name(old_id), self.class_name(row.class_id)))
        labels = self.attributes(old_id) if old_id else {}
        labels = {**labels, **self.attributes(row.class_id)}
        for key in [*labels, *(old.keys() - labels.keys())]:
            if old.get(key) != row.values.get(key):
                label = labels[key].label if key in labels else key
                changes.append(Change(label, old.get(key), row.values.get(key)))
        return changes


def import_items(
    db: Session,
    principal: Principal,
    user_id: uuid.UUID,
    *,
    tree: ClassTree,
    columns: dict[str, int],
    rows: Sequence[Sequence[Value]],
    lines: Sequence[int],
    default_class: uuid.UUID | None = None,
    project: Project | None = None,
    update: bool = False,
    create: bool = False,
    request_id: str = "",
) -> list[ItemRow]:
    """Check each row, and with ``create`` add and change the items. The caller commits.

    ``project`` restricts the new items. Existing items keep their projects."""
    known = {row.key for rows_ in tree.attributes.values() for row in rows_}
    for target in columns:
        key = target.removeprefix(ATTRIBUTE_PREFIX)
        if target not in ITEM_FIELDS and (key == target or key not in known):
            raise ItemImportError(f'No class has a property "{key}"')
    if "item_number" not in columns and "name" not in columns:
        raise ItemImportError("Choose the column with the item number or the name")
    work = _Import(db, principal, tree, columns, default_class, update)
    checked = [work.read(line, cells) for line, cells in zip(lines, rows, strict=True)]

    numbers = {row.item_number.casefold() for row in checked if row.item_number}
    existing, readable = _existing(db, principal, user_id, numbers, lock=create and update)
    classified = select(ItemClassification).where(
        ItemClassification.item_id.in_([existing[key].id for key in readable])
    )
    if create and update:
        classified = classified.order_by(ItemClassification.item_id).with_for_update()
        classified = classified.execution_options(populate_existing=True)
    current = {entry.item_id: entry for entry in db.scalars(classified)}
    has_template = (
        db.scalar(
            select(ItemNumberTemplate.id).where(
                ItemNumberTemplate.is_enabled.is_(True), ItemNumberTemplate.is_selected.is_(True)
            )
        )
        is not None
    )
    first_line: dict[str, int] = {}
    for row, cells in zip(checked, rows, strict=True):
        number = row.item_number.casefold() if row.item_number else None
        if number and number in first_line:
            row.messages = [f"The same item number as in row {first_line[number]}"]
            continue
        if number:
            first_line[number] = row.line
        item = existing.get(number) if number else None
        if item is not None and number not in readable:
            row.messages = [f"Item number {row.item_number} is already used for another item"]
        elif item is not None and item.status != "ACTIVE":
            row.messages = [f"{item.part_number} is archived in Modelryx"]
        elif row.messages:
            continue
        elif item is not None:
            work.check_existing(row, cells, item, current.get(item.id))
        elif number is None and not has_template:
            row.messages = ["The item number is missing, and no numbering template is selected"]
        else:
            work.check_new(row, cells)
    for row in checked:
        row.class_name = work.class_name(row.class_id)
    if create:
        _add(db, user_id, [row for row in checked if row.result == "new"], project, request_id,
             taken=numbers)  # fmt: skip
        _change(
            db,
            user_id,
            [
                (row, existing[row.item_number.casefold()], current.get(row.item_id))
                for row in checked
                if row.result == "update"
            ],
            request_id,
        )
        db.flush()
    return checked


def _existing(
    db: Session, principal: Principal, user_id: uuid.UUID, numbers: set[str], *, lock: bool
) -> tuple[dict[str, Item], set[str]]:
    """The items with these numbers, and the numbers of those that the person may read."""
    if not numbers:
        return {}, set()
    query = select(Item).where(func.lower(Item.part_number).in_(numbers)).order_by(Item.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    items = {item.part_number.casefold(): item for item in db.scalars(query)}
    if principal.can(ADMINISTER):
        return items, set(items)
    allowed = set(
        db.scalars(
            select(Item.id)
            .outerjoin(Revision, Revision.id == Item.current_revision_id)
            .where(
                func.lower(Item.part_number).in_(numbers),
                item_scope_condition(db, principal),
                or_(
                    readable_state_condition(),
                    Item.created_by == user_id,
                    imported_item_condition(),
                ),
            )
        )
    )
    return items, {number for number, item in items.items() if item.id in allowed}


def _add(
    db: Session,
    user_id: uuid.UUID,
    rows: list[ItemRow],
    project: Project | None,
    request_id: str,
    *,
    taken: set[str],
) -> None:
    for row in rows:
        while row.item_number is None:
            # Another row of the file can have the next number of the template.
            number, _ = allocate_item_number(db, row.item_type)
            if number.casefold() not in taken:
                row.item_number = number
    items = []
    for row in rows:
        row.item_id = uuid.uuid4()
        items.append(
            Item(
                id=row.item_id,
                part_number=row.item_number,
                name=row.name,
                description=row.fields.get("description"),
                category=row.fields.get("category"),
                part_type=row.item_type,
                imported=True,
                created_by=user_id,
            )
        )
    db.add_all(items)
    db.flush()
    for row in rows:
        if project is not None:
            db.add(ItemProject(item_id=row.item_id, project_id=project.id, added_by=user_id))
        if row.class_id is not None:
            db.add(
                ItemClassification(
                    item_id=row.item_id,
                    class_id=row.class_id,
                    attribute_values=row.values or {},
                    assigned_by=user_id,
                )
            )
        record_audit(
            db,
            actor_id=user_id,
            action="item.created",
            entity_type="item",
            entity_id=row.item_id,
            request_id=request_id,
            details={
                "item_number": row.item_number,
                "item_type": row.item_type,
                "project": project.key if project else None,
                "source": "item_import",
                "class_id": str(row.class_id) if row.class_id else None,
                "attribute_values": row.values or {},
            },
        )


def _change(
    db: Session,
    user_id: uuid.UUID,
    rows: list[tuple[ItemRow, Item, ItemClassification | None]],
    request_id: str,
) -> None:
    now = datetime.now(UTC)
    for row, item, current in rows:
        changed = {}
        for name in ("name", "description", "category"):
            new = row.fields.get(name)
            if new and not _same(getattr(item, name), new):
                changed[name] = {"before": getattr(item, name), "after": new}
                setattr(item, name, new)
        if changed:
            record_audit(
                db,
                actor_id=user_id,
                action="item.updated",
                entity_type="item",
                entity_id=item.id,
                request_id=request_id,
                details={"fields": sorted(changed), "changes": changed, "source": "item_import"},
            )
        if row.values is None or row.class_id is None:
            continue
        before = None
        if current is None:
            current = ItemClassification(item_id=item.id, created_at=now)
            db.add(current)
        else:
            before = {
                "class_id": str(current.class_id),
                "attribute_values": current.attribute_values,
                "standard_status": current.standard_status,
            }
        current.class_id = row.class_id
        current.attribute_values = row.values
        current.assigned_by = user_id
        current.updated_at = now
        record_audit(
            db,
            actor_id=user_id,
            action="classification.item.updated",
            entity_type="item",
            entity_id=item.id,
            request_id=request_id,
            details={
                "before": before,
                "after": {
                    "class_id": str(row.class_id),
                    "attribute_values": row.values,
                    "standard_status": current.standard_status,
                },
                "source": "item_import",
            },
        )
