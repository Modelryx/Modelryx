"""Configurations that a user can choose for the preview, such as the rows of a size table.

FreeCAD has no list of configurations. Its configuration tables use an enumeration property with a
name of the user's choice, whose options come from a spreadsheet. A document can have several of
them; one model state then names an option of each.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import Any

SELECTOR_NAMES = {"configuration", "variant", "config", "modelstate", "model_state"}
SEPARATOR = " / "
MAX_STATES = 200
MAX_NAME_LENGTH = 128  # Limit of the Modelryx server.

_HIDDEN_REFERENCE = re.compile(r"hiddenref\(([^()]*)\)")


@dataclass(frozen=True)
class Selector:
    object_name: str
    property_name: str
    options: tuple[str, ...]
    active: str


def _expressions(obj: Any) -> list[tuple[str, str]]:
    return [
        (str(entry[0]).lstrip("."), str(entry[1]))
        for entry in (getattr(obj, "ExpressionEngine", ()) or ())
    ]


def selectors(document: Any) -> list[Selector]:
    """The enumerations that choose a configuration, in a stable order."""
    objects = [
        obj
        for obj in document.Objects
        # A link repeats the properties of its original.
        if str(getattr(obj, "TypeId", "")) not in {"App::Link", "App::LinkElement"}
    ]
    # A table reads its row with hiddenref(Object.Property).
    table_properties = {
        reference.rsplit(".", 1)[-1].strip()
        for obj in objects
        if str(getattr(obj, "TypeId", "")) == "Spreadsheet::Sheet"
        for path, expression in _expressions(obj)
        if path.startswith("cells.Bind.")
        for reference in _HIDDEN_REFERENCE.findall(expression)
    }
    found = []
    for obj in sorted(objects, key=lambda item: str(item.Name).casefold()):
        paths = {path for path, _expression in _expressions(obj)}
        for name in getattr(obj, "PropertiesList", ()):
            if not (
                name.casefold() in SELECTOR_NAMES
                or name in table_properties
                or f"{name}.Enum" in paths
            ):
                continue
            try:
                if obj.getTypeIdOfProperty(name) != "App::PropertyEnumeration" or name in paths:
                    continue  # Free text has no options; an expression would undo the choice.
                options = tuple(str(value) for value in obj.getEnumerationsOfProperty(name) or ())
                active = str(getattr(obj, name))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                continue
            if active in options and len(set(options)) == len(options):
                found.append(Selector(str(obj.Name), str(name), options, active))
    return found


def _states(found: list[Selector]) -> dict[str, tuple[str, ...]]:
    total = 1
    for selector in found:
        total *= len(selector.options)
    if not found or total > MAX_STATES:
        return {}
    states: dict[str, tuple[str, ...]] = {}
    for values in itertools.product(*(selector.options for selector in found)):
        name = SEPARATOR.join(values)
        if name in states:
            return {}  # An option contains the separator.
        states[name] = values
    return states


def _selectable(name: str) -> bool:
    return name == name.strip() and 0 < len(name) <= MAX_NAME_LENGTH and name.isprintable()


def model_states(document: Any) -> tuple[list[str], str | None]:
    """The names that can be requested, and the one that the document has now."""
    found = selectors(document)
    names = [name for name in _states(found) if _selectable(name)]
    active = SEPARATOR.join(selector.active for selector in found)
    return names, active if active in names else None


def apply_model_state(document: Any, name: str) -> bool:
    """Choose the configuration without recomputing; return whether anything changed."""
    found = selectors(document)
    states = _states(found)
    if name not in states:
        names = [value for value in states if _selectable(value)]
        available = ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
        raise ValueError(
            f"The file has no configuration '{name}'. "
            + (f"It has: {available}" if names else "It has no configurations to choose from")
        )
    changed = False
    for selector, value in zip(found, states[name], strict=True):
        if value != selector.active:
            setattr(document.getObject(selector.object_name), selector.property_name, value)
            changed = True
    return changed
