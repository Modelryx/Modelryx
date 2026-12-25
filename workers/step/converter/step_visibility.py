"""Leaves out what a STEP file marks as hidden: construction surfaces, lines and points.

The STEP library reads them as part of the model and does not say that they are hidden. So it gets a
copy of the file without them. In the copy they are only taken out of the lists of what a model
consists of; all entities keep their numbers.
"""

import logging
import mmap
import re
from pathlib import Path

from step_text import Ref, StepText

logger = logging.getLogger(__name__)

# Larger files take too long as text.
MAX_BYTES = 400 * 1024 * 1024
SOLIDS = {
    "MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP", "TESSELLATED_SOLID", "CSG_SOLID",
    "EXTRUDED_AREA_SOLID", "REVOLVED_AREA_SOLID", "EXTRUDED_FACE_SOLID", "REVOLVED_FACE_SOLID",
}  # fmt: skip
# Of these, all members can be hidden instead of the whole.
SURFACES = {
    "SHELL_BASED_SURFACE_MODEL", "FACE_BASED_SURFACE_MODEL", "OPEN_SHELL", "CLOSED_SHELL",
    "CONNECTED_FACE_SET", "GEOMETRIC_SET", "GEOMETRIC_CURVE_SET",
}  # fmt: skip
SETS = {"SHELL_BASED_SURFACE_MODEL", "GEOMETRIC_SET", "GEOMETRIC_CURVE_SET"}
OTHERS = {
    "ADVANCED_FACE", "FACE_SURFACE", "TESSELLATED_SHELL", "TESSELLATED_WIRE", "CARTESIAN_POINT",
    "LINE", "CIRCLE", "ELLIPSE", "HYPERBOLA", "PARABOLA", "POLYLINE", "PLANE",
}  # fmt: skip
_STATEMENT = re.compile(rb"((?:[^';]++|'[^']*+')*+);")
_LIST = re.compile(rb"('[^']*+')|\(([\s,#\d]*#[\s,#\d]*)\)")


def _entity(step: StepText, number: int) -> dict[str, list]:
    """One entity that cannot be read must not bring back everything that is hidden."""
    try:
        return step.entity(number)
    except ValueError:
        return {}


def _references(value) -> list[int]:
    if isinstance(value, Ref):
        return [value]
    if isinstance(value, tuple):
        value = value[1]
    return [n for item in value for n in _references(item)] if isinstance(value, list) else []


def _can_go(entity: dict) -> bool:
    """Solids stay, even if they are hidden: a missing body would be noticed too late."""
    return any(
        name in SURFACES or name in OTHERS or name.endswith(("_CURVE", "_CURVE_WITH_KNOTS", "_SURFACE"))
        for name in entity
    )


def _hidden_items(step: StepText) -> set[int]:
    """The shapes that the file hides by themselves, by their style or with a layer."""
    result: set[int] = set()

    def add(number: int) -> None:
        entity = _entity(step, number)
        style = entity.get("STYLED_ITEM") or entity.get("OVER_RIDING_STYLED_ITEM")
        if style:
            result.update(_references(style[2:3]))
        elif layer := entity.get("PRESENTATION_LAYER_ASSIGNMENT"):
            for item in _references(layer[2:3]):
                if "PRESENTATION_LAYER_ASSIGNMENT" not in _entity(step, item):
                    add(item)
        elif _can_go(entity):
            result.add(number)

    for number in step.ids("INVISIBILITY"):
        entity = _entity(step, number)
        # Hidden in one view of the CAD system only.
        if "CONTEXT_DEPENDENT_INVISIBILITY" not in entity:
            for item in _references(entity.get("INVISIBILITY", [])):
                add(item)
    return result


def _representations(step: StepText) -> dict[int, list[int]]:
    """What each representation of a shape consists of."""
    result = {}
    for name in step.types():
        if not name.endswith("REPRESENTATION"):
            continue
        for number in step.ids(name):
            entity = _entity(step, number)
            values = entity.get("REPRESENTATION") or entity.get(name) or []
            if len(values) == 3 and isinstance(values[1], list):
                result[number] = _references(values[1])
    return result


def _removals(step: StepText) -> dict[int, set[int]]:
    """For the entities to change, the entries to take out of their lists."""
    hidden = _hidden_items(step)
    if not hidden:
        return {}
    known: dict[int, bool] = {}

    def is_hidden(number: int, depth: int = 0) -> bool:
        if number not in known:
            entity = _entity(step, number)
            known[number] = number in hidden and _can_go(entity)
            surface = next((entity[name] for name in entity if name in SURFACES), None)
            if not known[number] and surface and depth < 4:
                members = _references(surface[1:2])
                known[number] = bool(members) and all(
                    is_hidden(member, depth + 1) for member in members
                )
        return known[number]

    representations = _representations(step)
    items = {item for members in representations.values() for item in members}
    gone = {item for item in items if is_hidden(item)}
    # A shell can also be listed by itself, for the views that the CAD system saved.
    models = [n for n in items if SURFACES & _entity(step, n).keys()]
    shells = {n: set(_references(list(_entity(step, n).values()))) for n in models}
    used = {shell for n, members in shells.items() if n not in gone for shell in members}
    gone |= {n for m, members in shells.items() if m in gone for n in members & items if n not in used}

    def is_body(number: int) -> bool:
        entity = _entity(step, number)
        return bool(SOLIDS & entity.keys()) or any(
            "SURFACE_MODEL" in name or "SHELL" in name for name in entity
        )

    bodies = {item for item in items if is_body(item)}
    if bodies & gone and not bodies - gone:
        # The file would be empty.
        gone -= bodies
    result = {
        number: found for number, members in representations.items() if (found := gone & set(members))
    }
    # Of a surface body or a set of lines that stays, some members can be hidden.
    for number, members in shells.items():
        if number not in gone and SETS & _entity(step, number).keys():
            if found := {member for member in members if is_hidden(member)}:
                result[number] = found
    return result


def _without(data: bytes, removals: dict[int, set[int]]) -> bytes:
    """The file with shorter lists."""
    starts = re.compile(rb"#(%s)\s*=" % b"|".join(str(n).encode() for n in removals))
    pieces, position = [], 0
    while match := starts.search(data, position):
        statement = _STATEMENT.match(data, match.end())
        if statement is None:
            break
        gone = {b"#%d" % number for number in removals[int(match[1])]}

        def shorter(found: re.Match, gone=gone) -> bytes:
            if found[1]:
                return found[0]
            entries = [entry.strip() for entry in found[2].split(b",")]
            return b"(" + b",".join(entry for entry in entries if entry not in gone) + b")"

        pieces += [data[position : match.end()], _LIST.sub(shorter, statement[0])]
        position = statement.end()
    return b"".join([*pieces, data[position:]])


def write_visible(path: str | Path, copy: str | Path) -> bool:
    """Writes a copy without what the file hides. False if it hides nothing that can be left out."""
    path = Path(path)
    if not 0 < path.stat().st_size <= MAX_BYTES:
        return False
    with (
        path.open("rb") as stream,
        mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        if data.find(b"INVISIBILITY") < 0:
            return False
    removals = _removals(StepText.read(path))
    if not removals:
        return False
    Path(copy).write_bytes(_without(path.read_bytes(), removals))
    logger.info(
        "Left out what the CAD system hides count=%s", len(set().union(*removals.values()))
    )
    return True
