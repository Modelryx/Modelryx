"""Imports a list of standard parts, such as one exported from the library of a CAD system.

Each row becomes a classified item without a standard status and without a CAD file. A row that
describes a part of the library, with the same values in the same class, creates nothing; the
name that the CAD system uses for it is added to that part. A preview runs the same code and
only leaves out the writing.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.core.auth import Principal
from modelryx.models import (
    Item,
    ItemCadName,
    ItemClassification,
    ItemNumberTemplate,
    PartClassAttribute,
    Revision,
)
from modelryx.services.classification import (
    ClassificationError,
    ClassTree,
    missing_required,
    normalize_value,
)
from modelryx.services.item_numbers import allocate_item_number
from modelryx.services.standard_library import readable_conditions
from modelryx.services.standard_reuse import name_key
from modelryx.services.table_import import Value

ITEM_FIELDS = ("item_number", "name", "description", "cad_name")
ATTRIBUTE_PREFIX = "attribute:"
ITEM_NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
MAX_NAME = 255
MAX_DESCRIPTION = 10_000
_NUMBER = re.compile(r"([+-]?\d+(?:[.,]\d+)?)\s*(.*)")
_YES = {"yes", "y", "true", "1", "x"}
_NO = {"no", "n", "false", "0"}
_TITLES = {
    "item_number": {
        "item number",
        "item no",
        "part number",
        "part no",
        "number",
        "stock number",
        "article number",
    },
    "name": {"name", "part name", "item name", "title", "designation"},
    "description": {"description", "comment", "remarks"},
    "cad_name": {"file name", "filename", "file", "cad name", "member", "member name"},
}


@dataclass
class ImportRow:
    line: int
    result: Literal["new", "exists", "error"] = "error"
    message: str = ""
    item_id: uuid.UUID | None = None
    # None for a new part that gets its number from the template.
    item_number: str | None = None
    name: str | None = None
    description: str | None = None
    cad_name: str | None = None
    values: dict[str, Any] = field(default_factory=dict)
    # The existing part does not have this CAD name yet.
    adds_cad_name: bool = False


def title_key(text: str) -> str:
    """The title without its unit, case and punctuation: "Length [mm]" is "length"."""
    without_unit = re.sub(r"[\[(].*?[\])]", " ", text)
    return " ".join(re.sub(r"[^\w]+|_+", " ", without_unit).split()).casefold()


def suggest_columns(
    titles: Sequence[str], attributes: Sequence[PartClassAttribute]
) -> dict[str, int]:
    """The column for each target whose title says so. Attributes first: a class can have an
    attribute "Designation", which is also a common title of the name."""
    found: dict[str, int] = {}
    keys = [title_key(title) for title in titles]

    def take(target: str, names: set[str]) -> None:
        for index, key in enumerate(keys):
            if key in names and index not in found.values():
                found[target] = index
                return

    for attribute in attributes:
        names = {title_key(attribute.key), title_key(attribute.label)}
        take(ATTRIBUTE_PREFIX + attribute.key, names)
    for target in ITEM_FIELDS:
        take(target, _TITLES[target])
    return found


def cell_value(attribute: PartClassAttribute, value: Value):
    """A cell as the value of ``attribute``. Reads "20,5" and "20 mm", but converts no units."""
    if value is None or value == "":
        return None
    if attribute.data_type == "BOOLEAN" and not isinstance(value, bool):
        word = str(value).strip().casefold()
        if word in _YES | _NO:
            return word in _YES
        raise ClassificationError(f"{attribute.label} must be yes or no")
    if attribute.data_type in ("NUMBER", "INTEGER") and isinstance(value, str):
        match = _NUMBER.fullmatch(value.strip())
        if match is None:
            raise ClassificationError(f'{attribute.label}: "{value}" is not a number')
        number, unit = match.group(1), match.group(2).strip()
        if unit and unit.casefold() != (attribute.unit or "").strip().casefold():
            raise ClassificationError(
                f'{attribute.label}: "{value}" is not in {attribute.unit or "a plain number"}'
            )
        if re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", number):
            raise ClassificationError(
                f'{attribute.label}: "{value}" can mean two numbers. Write it without the comma'
            )
        return normalize_value(attribute, number.replace(",", "."))
    if attribute.data_type in ("TEXT", "ENUM") and isinstance(value, bool):
        value = "Yes" if value else "No"
    if attribute.data_type == "ENUM":
        value = str(value)
    return normalize_value(attribute, value)


def _comparable(value: Any) -> Any:
    return value.casefold() if isinstance(value, str) else value


class _Library:
    """The parts of the class that the person may read, and the rows accepted so far."""

    def __init__(self, attributes: list[PartClassAttribute]):
        self.required = [attribute.key for attribute in attributes if attribute.required]
        self.known: dict[tuple, list[tuple[dict[str, Any], ImportRow | Item]]] = {}

    def _key(self, name: str, values: dict[str, Any]) -> tuple:
        # Without the required values, only a part with all the same values is the same part.
        if self.required and all(key in values for key in self.required):
            return ("required", *(_comparable(values[key]) for key in self.required))
        if values:
            return ("all", frozenset((key, _comparable(value)) for key, value in values.items()))
        return ("name", " ".join(name.split()).casefold())

    def add(self, name: str, values: dict[str, Any], owner: ImportRow | Item) -> None:
        self.known.setdefault(self._key(name, values), []).append((values, owner))

    def find(self, name: str, values: dict[str, Any]) -> ImportRow | Item | None:
        for theirs, owner in self.known.get(self._key(name, values), []):
            shared = values.keys() & theirs.keys()
            if all(_comparable(values[key]) == _comparable(theirs[key]) for key in shared):
                return owner
        return None


def import_parts(
    db: Session,
    principal: Principal,
    user_id: uuid.UUID,
    *,
    tree: ClassTree,
    class_id: uuid.UUID,
    columns: dict[str, int],
    rows: Sequence[Sequence[Value]],
    lines: Sequence[int],
    cad_system: str = "",
    create: bool = False,
) -> list[ImportRow]:
    """Check each row, and with ``create`` add the new parts. The caller commits."""
    attributes = tree.effective_attributes(class_id)
    by_key = {attribute.key: attribute for attribute in attributes}
    if "name" not in columns:
        raise ClassificationError("Choose the column with the name of the part")
    for target in columns:
        key = target.removeprefix(ATTRIBUTE_PREFIX)
        if target not in ITEM_FIELDS and (key == target or key not in by_key):
            raise ClassificationError(f'This class has no attribute "{key}"')
    template_missing = "the item number is missing, and no numbering template is selected"
    has_template = (
        db.scalar(
            select(ItemNumberTemplate.id).where(
                ItemNumberTemplate.is_enabled.is_(True), ItemNumberTemplate.is_selected.is_(True)
            )
        )
        is not None
    )

    library = _Library(attributes)
    for item, values in db.execute(
        select(Item, ItemClassification.attribute_values)
        .join(ItemClassification, ItemClassification.item_id == Item.id)
        .outerjoin(Revision, Revision.id == Item.current_revision_id)
        .where(*readable_conditions(db, principal), ItemClassification.class_id == class_id)
        .order_by(Item.part_number)
    ):
        library.add(item.name, values or {}, item)

    checked = [
        _read_row(line, row, columns, by_key) for line, row in zip(lines, rows, strict=True)
    ]
    numbers = {row.item_number.casefold() for row in checked if row.item_number}
    taken = set(
        db.scalars(
            select(func.lower(Item.part_number)).where(func.lower(Item.part_number).in_(numbers))
        )
    )
    new: list[ImportRow] = []
    linked: list[tuple[ImportRow, Item]] = []
    for row in checked:
        if row.message:
            continue
        same = library.find(row.name, row.values)
        if isinstance(same, ImportRow):
            row.message = f"The same part as in row {same.line}"
        elif same is not None:
            row.result = "exists"
            row.item_id, row.item_number, row.name = same.id, same.part_number, same.name
            linked.append((row, same))
        elif row.item_number and row.item_number.casefold() in taken:
            row.message = f"Item number {row.item_number} is already used for another item"
        elif not row.item_number and not has_template:
            row.message = template_missing.capitalize()
        else:
            row.result = "new"
            missing = missing_required(attributes, row.values)
            if missing:
                row.message = "Missing: " + ", ".join(by_key[key].label for key in missing)
            if row.item_number:
                taken.add(row.item_number.casefold())
            library.add(row.name, row.values, row)
            new.append(row)
    _mark_new_names(db, linked, cad_system)
    if create:
        _create(db, user_id, class_id, new, linked, cad_system, taken)
    return checked


def _read_row(
    line: int,
    cells: Sequence[Value],
    columns: dict[str, int],
    attributes: dict[str, PartClassAttribute],
) -> ImportRow:
    row = ImportRow(line=line)

    def text(target: str) -> str | None:
        index = columns.get(target)
        value = cells[index] if index is not None and index < len(cells) else None
        return (" ".join(str(value).split()) or None) if value is not None else None

    row.item_number, row.name = text("item_number"), text("name")
    row.description, row.cad_name = text("description"), text("cad_name")
    problems = []
    if not row.name:
        problems.append("The name is missing")
    elif len(row.name) > MAX_NAME:
        problems.append(f"The name has more than {MAX_NAME} characters")
    if row.item_number and not ITEM_NUMBER.fullmatch(row.item_number):
        problems.append(
            f'Item number "{row.item_number[:100]}" can only have letters, digits, ".", "_" and "-"'
        )
    if row.description and len(row.description) > MAX_DESCRIPTION:
        problems.append("The description is too long")
    if row.cad_name and (len(row.cad_name) > MAX_NAME or not name_key(row.cad_name)):
        problems.append("The CAD name cannot be used")
    for target, index in columns.items():
        if not target.startswith(ATTRIBUTE_PREFIX) or index >= len(cells):
            continue
        attribute = attributes[target.removeprefix(ATTRIBUTE_PREFIX)]
        try:
            value = cell_value(attribute, cells[index])
        except ClassificationError as error:
            problems.append(str(error))
            continue
        if value is not None:
            row.values[attribute.key] = value
    row.message = ". ".join(problems)
    return row


def _mark_new_names(db: Session, linked: list[tuple[ImportRow, Item]], cad_system: str) -> None:
    wanted = [(row, item) for row, item in linked if row.cad_name]
    if not wanted:
        return
    known = {
        (item_id, key)
        for item_id, key in db.execute(
            select(ItemCadName.item_id, ItemCadName.name_key).where(
                ItemCadName.item_id.in_({item.id for _, item in wanted}),
                ItemCadName.cad_system == cad_system,
            )
        )
    }
    for row, item in wanted:
        entry = (item.id, name_key(row.cad_name))
        if entry not in known:
            known.add(entry)
            row.adds_cad_name = True


def _create(
    db: Session,
    user_id: uuid.UUID,
    class_id: uuid.UUID,
    new: list[ImportRow],
    linked: list[tuple[ImportRow, Item]],
    cad_system: str,
    taken: set[str],
) -> None:
    for row in new:
        while row.item_number is None:
            # A later row of the file can have the next number of the template.
            number, _ = allocate_item_number(db, "PART")
            if number.casefold() not in taken:
                row.item_number = number
        item = Item(
            part_number=row.item_number,
            name=row.name,
            description=row.description,
            part_type="PART",
            created_by=user_id,
        )
        db.add(item)
        db.flush()
        row.item_id = item.id
        db.add(
            ItemClassification(
                item_id=item.id,
                class_id=class_id,
                attribute_values=row.values,
                library_entry=True,
                assigned_by=user_id,
            )
        )
    named = [(row, row.item_id) for row in new if row.cad_name]
    named += [(row, item.id) for row, item in linked if row.adds_cad_name]
    for row, item_id in named:
        db.add(
            ItemCadName(
                item_id=item_id,
                cad_system=cad_system,
                name=row.cad_name,
                name_key=name_key(row.cad_name),
                created_by=user_id,
            )
        )
    db.flush()
