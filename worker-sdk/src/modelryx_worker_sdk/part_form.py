"""The form that describes a new part, and what has to be right before a worker builds it.

A form has a shape, its sizes, and holes, slots and pockets on its faces. All values are in mm and
degrees. Modelryx checks a form with this module when someone sends it, and the worker checks it again
before it builds the part (edit operation ``part.create``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

Point = tuple[float, float]
MIN_SIZE, MAX_SIZE = 0.1, 10_000.0
MAX_FEATURES = 30
MAX_HOLES = 200
TOLERANCE = 1e-6

# The sizes of each shape, all of them required.
SHAPES = {
    "plate": ("width", "depth", "thickness"),
    "block": ("width", "depth", "height"),
    "l_bracket": ("width", "height", "depth", "thickness"),
    "u_channel": ("width", "height", "depth", "thickness"),
    "disc": ("diameter", "thickness"),
}
FACES = {
    "plate": ("top", "front", "right"),
    "block": ("top", "front", "right"),
    "l_bracket": ("base", "wall"),
    "u_channel": ("base", "left", "right"),
    "disc": ("top",),
}
# ISO 261 coarse threads with their pitch.
THREADS = {
    "M2": "M2x0.4", "M2.5": "M2.5x0.45", "M3": "M3x0.5", "M4": "M4x0.7", "M5": "M5x0.8",
    "M6": "M6x1.0", "M8": "M8x1.25", "M10": "M10x1.5", "M12": "M12x1.75", "M14": "M14x2.0",
    "M16": "M16x2.0", "M18": "M18x2.5", "M20": "M20x2.5", "M22": "M22x2.5", "M24": "M24x3.0",
    "M30": "M30x3.5",
}


class FormError(ValueError):
    """Everything that is wrong with a form, in words that the person who wrote it can act on."""

    def __init__(self, problems: Sequence[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Face:
    """Where features can be: a rectangle or a circle, and how much material is behind it.

    Positions are measured from the left and bottom edge of the part, looking at the face, and on
    a disc from its center.
    """

    left: float
    bottom: float
    right: float
    top: float
    behind: float
    radius: float | None = None
    # Of a rectangle with rounded corners.
    corner_radius: float = 0.0

    @property
    def center(self) -> Point:
        return (self.left + self.right) / 2, (self.bottom + self.top) / 2

    def holds(self, points: Sequence[Point], margin: float = 0.0) -> bool:
        if self.radius is not None:
            return all(math.hypot(x, y) + margin < self.radius - TOLERANCE for x, y in points)
        return all(
            self.left + margin < x - TOLERANCE and x + margin < self.right - TOLERANCE
            and self.bottom + margin < y - TOLERANCE and y + margin < self.top - TOLERANCE
            and self._off_corner(x, y, margin)
            for x, y in points
        )

    def _off_corner(self, x: float, y: float, margin: float) -> bool:
        """Whether something that wide does not stick out over a rounded corner."""
        beyond_x = max(self.left + self.corner_radius - x, x - self.right + self.corner_radius)
        beyond_y = max(self.bottom + self.corner_radius - y, y - self.top + self.corner_radius)
        return (
            beyond_x <= 0 or beyond_y <= 0
            or math.hypot(beyond_x, beyond_y) + margin < self.corner_radius - TOLERANCE
        )


@dataclass(frozen=True)
class BoltCircle:
    diameter: float
    count: int
    start_angle: float
    center: Point


@dataclass(frozen=True)
class Hole:
    name: str
    face: str
    positions: tuple[Point, ...]
    # The cylinder at the face, or the nominal size of a thread.
    diameter: float
    depth: float | None = None  # None goes through.
    thread: str | None = None
    counterbore: tuple[float, float] | None = None  # Diameter and depth.
    bolt_circle: BoltCircle | None = None

    @property
    def widest(self) -> float:
        return max(self.diameter, self.counterbore[0] if self.counterbore else 0)


@dataclass(frozen=True)
class Pocket:
    name: str
    face: str
    center: Point
    width: float
    height: float
    depth: float | None = None
    corner_radius: float = 0.0

    @property
    def corners(self) -> list[Point]:
        (x, y), w, h = self.center, self.width / 2, self.height / 2
        return [(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h)]


@dataclass(frozen=True)
class Slot:
    name: str
    face: str
    center: Point
    width: float
    length: float  # Over all.
    angle: float = 0.0
    depth: float | None = None

    @property
    def ends(self) -> tuple[Point, Point]:
        """The centers of its round ends."""
        reach = (self.length - self.width) / 2
        x, y = reach * math.cos(math.radians(self.angle)), reach * math.sin(math.radians(self.angle))
        return (self.center[0] - x, self.center[1] - y), (self.center[0] + x, self.center[1] + y)


@dataclass(frozen=True)
class PartForm:
    shape: str
    sizes: dict[str, float]
    corner_radius: float = 0.0
    material: str | None = None
    holes: tuple[Hole, ...] = ()
    pockets: tuple[Pocket, ...] = ()
    slots: tuple[Slot, ...] = ()
    faces: dict[str, Face] = field(default_factory=dict)


def faces(shape: str, sizes: Mapping[str, float], corner_radius: float = 0.0) -> dict[str, Face]:
    if shape == "disc":
        radius = sizes["diameter"] / 2
        return {"top": Face(-radius, -radius, radius, radius, sizes["thickness"], radius)}
    width, depth = sizes["width"], sizes["depth"]
    if shape in {"plate", "block"}:
        height = sizes["thickness" if shape == "plate" else "height"]
        return {
            "top": Face(0, 0, width, depth, height, corner_radius=corner_radius),
            # Next to a rounded corner, the sides are not flat.
            "front": Face(corner_radius, 0, width - corner_radius, height, depth),
            "right": Face(corner_radius, 0, depth - corner_radius, height, width),
        }
    height, thickness = sizes["height"], sizes["thickness"]
    # Seen from the inside, where the walls next to it begin.
    wall = Face(0, thickness, depth, height, thickness)
    if shape == "l_bracket":
        return {"base": Face(thickness, 0, width, depth, thickness), "wall": wall}
    return {
        "base": Face(thickness, 0, width - thickness, depth, thickness), "left": wall, "right": wall,
    }


def volume(form: PartForm, drilled: Mapping[str, float]) -> float | None:
    """The volume that the part must have, or None if its features can cut into each other.

    ``drilled`` has the diameter that the CAD system gives to the threaded holes, by the name of the hole.
    """
    sizes = form.sizes
    if form.shape == "disc":
        total = math.pi * sizes["diameter"] ** 2 / 4 * sizes["thickness"]
    elif form.shape in {"plate", "block"}:
        if len({item.face for item in (*form.holes, *form.pockets, *form.slots)}) > 1:
            return None  # Holes from two sides can meet inside.
        area = sizes["width"] * sizes["depth"] - (4 - math.pi) * form.corner_radius**2
        total = area * sizes["thickness" if form.shape == "plate" else "height"]
    else:
        thickness = sizes["thickness"]
        walls = 1 if form.shape == "l_bracket" else 2
        area = sizes["width"] * thickness + walls * (sizes["height"] - thickness) * thickness
        total = area * sizes["depth"]
    for pocket in form.pockets:
        behind = form.faces[pocket.face].behind
        area = pocket.width * pocket.height - (4 - math.pi) * pocket.corner_radius**2
        total -= area * (pocket.depth or behind)
    for slot in form.slots:
        behind = form.faces[slot.face].behind
        area = (slot.length - slot.width) * slot.width + math.pi * slot.width**2 / 4
        total -= area * ((slot.depth or behind) - _already_open(form, slot.face, slot.center))
    for hole in form.holes:
        behind = form.faces[hole.face].behind
        area = math.pi * drilled.get(hole.name, hole.diameter) ** 2 / 4
        for position in hole.positions:
            total -= area * ((hole.depth or behind) - _already_open(form, hole.face, position))
            if hole.counterbore is not None:
                total -= (math.pi * hole.counterbore[0] ** 2 / 4 - area) * hole.counterbore[1]
    return total


def _already_open(form: PartForm, face: str, point: Point) -> float:
    """How deep the pocket is that a hole or slot starts in."""
    return next(
        (
            pocket.depth or 0.0 for pocket in form.pockets
            if pocket.face == face and _inside(pocket, [point], 0)
        ),
        0.0,
    )


def _inside(pocket: Pocket, points: Sequence[Point], margin: float) -> bool:
    return all(
        abs(x - pocket.center[0]) + margin < pocket.width / 2
        and abs(y - pocket.center[1]) + margin < pocket.height / 2
        for x, y in points
    )


# Reading and checking ----------------------------------------------------------------------------


class _Reader:
    """Reads values and collects what is wrong with them, to report everything at once."""

    def __init__(self) -> None:
        self.problems: list[str] = []
        self.names: set[str] = set()

    def fields(self, value: Any, allowed: set[str], where: str) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            self.problems.append(f"{where} must be an object")
            return {}
        if unknown := sorted(str(key) for key in value if key not in allowed):
            self.problems.append(f"{where} has unknown fields: {', '.join(unknown)[:200]}")
        return {key: item for key, item in value.items() if key in allowed and item is not None}

    def number(
        self, value: Any, what: str, low: float = MIN_SIZE, high: float = MAX_SIZE
    ) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            self.problems.append(f"{what} must be a number in mm" if value is not None
                                 else f"{what} is missing")
            return None
        if not low <= value <= high:
            self.problems.append(f"{what} must be between {low:g} and {high:g}, not {value:g}")
            return None
        return float(value)

    def point(self, value: Any, what: str) -> Point | None:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            self.problems.append(f"{what} must have two numbers, x and y")
            return None
        x, y = (self.number(item, what, -MAX_SIZE, MAX_SIZE) for item in value)
        return None if x is None or y is None else (x, y)

    def items(self, value: Any, what: str) -> list[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            self.problems.append(f"{what} must be a list")
            return []
        if len(value) > MAX_FEATURES:
            self.problems.append(f"There can be at most {MAX_FEATURES} {what}")
            return []
        return value

    def name(self, value: Any, kind: str) -> str:
        """A name that a CAD system accepts for a feature, and that is not taken."""
        words = re.findall(r"[A-Za-z0-9]+", value) if isinstance(value, str) else []
        base = "".join(word[:1].upper() + word[1:] for word in words)[:30]
        if not base or not base[0].isalpha():
            base = kind
        elif kind.casefold() not in base.casefold():
            base += kind
        name, number = base, 1
        while name.casefold() in self.names:
            number += 1
            name = f"{base}{number}"
        self.names.add(name.casefold())
        return name

    def face(self, value: Any, form: PartForm, what: str) -> str | None:
        available = FACES[form.shape]
        if value is None:
            return available[0]
        if value not in available:
            self.problems.append(f"{what}: this shape has the faces {', '.join(available)}")
            return None
        return value

    def depth(self, value: Any, face: Face, what: str) -> float | None:
        if value is None:
            return None
        depth = self.number(value, f"The depth of {what}")
        if depth is not None and depth >= face.behind - TOLERANCE:
            self.problems.append(
                f"{what} is {depth:g} mm deep, but there are only {face.behind:g} mm of material;"
                " leave out the depth to go through"
            )
        return depth


def _read_hole(reader: _Reader, value: Any, form: PartForm) -> Hole | None:
    name = reader.name(value.get("name") if isinstance(value, Mapping) else None, "Hole")
    data = reader.fields(value, {
        "name", "face", "diameter", "thread", "depth", "counterbore", "positions", "bolt_circle",
    }, name)
    face_name = reader.face(data.get("face"), form, name)
    if face_name is None:
        return None
    face, before = form.faces[face_name], len(reader.problems)
    thread, diameter = data.get("thread"), None
    if thread is not None:
        thread = str(thread).upper().replace(" ", "")
        if thread not in THREADS:
            reader.problems.append(f"{name}: the thread must be one of {', '.join(THREADS)}")
        elif "diameter" in data:
            reader.problems.append(f"{name}: give a thread or a diameter, not both")
        else:
            diameter = float(thread[1:])
    else:
        diameter = reader.number(data.get("diameter"), f"The diameter of {name}")
    depth = reader.depth(data.get("depth"), face, name)
    counterbore = None
    if "counterbore" in data:
        cut = reader.fields(data["counterbore"], {"diameter", "depth"}, f"The counterbore of {name}")
        wide = reader.number(cut.get("diameter"), f"The counterbore diameter of {name}")
        deep = reader.number(cut.get("depth"), f"The counterbore depth of {name}")
        if wide is not None and deep is not None and diameter is not None:
            if wide <= diameter:
                reader.problems.append(f"The counterbore of {name} must be wider than the hole")
            if deep >= (depth or face.behind) - TOLERANCE:
                reader.problems.append(f"The counterbore of {name} is as deep as the hole")
            counterbore = (wide, deep)
    circle, positions = None, []
    if ("positions" in data) == ("bolt_circle" in data):
        reader.problems.append(f"{name} needs either positions or a bolt_circle")
    elif "bolt_circle" in data:
        circle = _read_bolt_circle(reader, data["bolt_circle"], face, name)
        if circle is not None:
            positions = [
                (
                    circle.center[0] + circle.diameter / 2 * math.cos(math.radians(angle)),
                    circle.center[1] + circle.diameter / 2 * math.sin(math.radians(angle)),
                )
                for angle in (
                    circle.start_angle + 360 * index / circle.count for index in range(circle.count)
                )
            ]
    else:
        given = data["positions"]
        if not isinstance(given, list) or not 1 <= len(given) <= MAX_HOLES:
            reader.problems.append(f"{name} needs between 1 and {MAX_HOLES} positions")
        else:
            points = [reader.point(item, f"Position {i} of {name}") for i, item in enumerate(given, 1)]
            positions = [point for point in points if point is not None]
    if len(reader.problems) > before or diameter is None:
        return None
    return Hole(name, face_name, tuple(positions), diameter, depth, thread, counterbore, circle)


def _read_bolt_circle(reader: _Reader, value: Any, face: Face, name: str) -> BoltCircle | None:
    data = reader.fields(
        value, {"diameter", "count", "start_angle", "center"}, f"The bolt circle of {name}"
    )
    diameter = reader.number(data.get("diameter"), f"The bolt circle diameter of {name}")
    count = data.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= 48:
        reader.problems.append(f"The bolt circle of {name} needs a count between 2 and 48")
        count = None
    angle = reader.number(data.get("start_angle", 0), f"The start angle of {name}", -360, 360)
    center = reader.point(data["center"], f"The center of {name}") if "center" in data else face.center
    if diameter is None or count is None or angle is None or center is None:
        return None
    return BoltCircle(diameter, count, angle % 360, center)


def _read_pocket(reader: _Reader, value: Any, form: PartForm) -> Pocket | None:
    name = reader.name(value.get("name") if isinstance(value, Mapping) else None, "Pocket")
    data = reader.fields(
        value, {"name", "face", "width", "height", "depth", "center", "corner_radius"}, name
    )
    face_name = reader.face(data.get("face"), form, name)
    if face_name is None:
        return None
    face, before = form.faces[face_name], len(reader.problems)
    width = reader.number(data.get("width"), f"The width of {name}")
    height = reader.number(data.get("height"), f"The height of {name}")
    depth = reader.depth(data.get("depth"), face, name)
    center = reader.point(data["center"], f"The center of {name}") if "center" in data else face.center
    radius = reader.number(data.get("corner_radius", 0), f"The corner radius of {name}", 0)
    if len(reader.problems) > before:
        return None
    if radius >= min(width, height) / 2 - TOLERANCE:
        reader.problems.append(f"The corner radius of {name} must be less than half of its width")
    return Pocket(name, face_name, center, width, height, depth, radius)


def _read_slot(reader: _Reader, value: Any, form: PartForm) -> Slot | None:
    name = reader.name(value.get("name") if isinstance(value, Mapping) else None, "Slot")
    data = reader.fields(value, {"name", "face", "width", "length", "depth", "center", "angle"}, name)
    face_name = reader.face(data.get("face"), form, name)
    if face_name is None:
        return None
    face, before = form.faces[face_name], len(reader.problems)
    width = reader.number(data.get("width"), f"The width of {name}")
    length = reader.number(data.get("length"), f"The length of {name}")
    depth = reader.depth(data.get("depth"), face, name)
    center = reader.point(data["center"], f"The center of {name}") if "center" in data else face.center
    angle = reader.number(data.get("angle", 0), f"The angle of {name}", -360, 360)
    if len(reader.problems) > before:
        return None
    if length <= width + TOLERANCE:
        reader.problems.append(f"{name} must be longer than it is wide")
        return None
    return Slot(name, face_name, center, width, length, angle % 180, depth)


def _distance(first: tuple[Point, Point], second: tuple[Point, Point]) -> float:
    """Between two straight lines, which can be points."""

    def to_line(point: Point, line: tuple[Point, Point]) -> float:
        (ax, ay), (bx, by) = line
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        along = 0.0 if not length else max(
            0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / length)
        )
        return math.hypot(ax + along * dx - point[0], ay + along * dy - point[1])

    def side(a: Point, b: Point, c: Point) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    (a, b), (c, d) = first, second
    if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
        return 0.0
    return min(to_line(a, second), to_line(b, second), to_line(c, first), to_line(d, first))


def _check_places(form: PartForm) -> list[str]:
    """Features have to be on their face, and must not cut into each other."""
    problems = []
    round_things: list[tuple[str, str, tuple[Point, Point], float, Hole | Slot]] = []
    for hole in form.holes:
        for number, position in enumerate(hole.positions, 1):
            what = f"{hole.name} {number}" if len(hole.positions) > 1 else hole.name
            where = f"({position[0]:g}, {position[1]:g})"
            if not form.faces[hole.face].holds([position], hole.widest / 2):
                problems.append(f"{what} at {where} is not completely on the {hole.face} face")
            round_things.append((what, hole.face, (position, position), hole.widest / 2, hole))
    for slot in form.slots:
        if not form.faces[slot.face].holds(slot.ends, slot.width / 2):
            problems.append(f"{slot.name} is not completely on the {slot.face} face")
        round_things.append((slot.name, slot.face, slot.ends, slot.width / 2, slot))
    for pocket in form.pockets:
        if not form.faces[pocket.face].holds(pocket.corners):
            problems.append(f"{pocket.name} is not completely on the {pocket.face} face")
    if problems:
        return problems[:20]
    for first, second in combinations(round_things, 2):
        if first[1] == second[1] and _distance(first[2], second[2]) <= first[3] + second[3]:
            problems.append(f"{first[0]} and {second[0]} overlap")
    for first, second in combinations(form.pockets, 2):
        if first.face == second.face and all(
            abs(first.center[axis] - second.center[axis])
            <= ((first.width, first.height)[axis] + (second.width, second.height)[axis]) / 2
            for axis in (0, 1)
        ):
            problems.append(f"{first.name} and {second.name} overlap")
    for what, face, ends, radius, item in round_things:
        for pocket in form.pockets:
            if pocket.face != face:
                continue
            corners = pocket.corners
            sides = zip(corners, [*corners[1:], corners[0]], strict=True)
            if any(_distance(ends, side) <= radius for side in sides):
                problems.append(f"{what} cuts the edge of {pocket.name}")
            elif _inside(pocket, ends, 0):
                if pocket.depth is None:
                    problems.append(f"{what} is in {pocket.name}, which goes through")
                elif item.depth is not None and item.depth <= pocket.depth:
                    problems.append(
                        f"{what} is not deeper than {pocket.name}; depths are measured from the face"
                    )
                elif isinstance(item, Hole) and (item.thread or item.counterbore):
                    problems.append(f"{what} is in {pocket.name}, where only plain holes are possible")
    return problems[:20]


def read_form(value: Any) -> PartForm:
    """Check a form and fill in what it leaves open. Raise FormError with everything wrong."""
    reader = _Reader()
    data = reader.fields(value, {
        "shape", "sizes", "corner_radius", "material", "holes", "pockets", "slots",
    }, "The form")
    shape = data.get("shape")
    if shape not in SHAPES:
        raise FormError([*reader.problems, f"The shape must be one of {', '.join(SHAPES)}"])
    given = reader.fields(data.get("sizes", {}), set(SHAPES[shape]), "The sizes")
    sizes = {name: reader.number(given.get(name), f"The {name}") for name in SHAPES[shape]}
    if reader.problems:
        raise FormError(reader.problems)
    if shape in {"l_bracket", "u_channel"}:
        walls = 1 if shape == "l_bracket" else 2
        if sizes["thickness"] * walls >= sizes["width"] or sizes["thickness"] >= sizes["height"]:
            raise FormError(["The thickness leaves no room between the walls"])
    radius = reader.number(data.get("corner_radius", 0), "The corner radius", 0)
    if radius:
        if shape not in {"plate", "block"}:
            reader.problems.append("Only a plate or block can have a corner radius")
        elif radius >= min(sizes["width"], sizes["depth"]) / 2 - TOLERANCE:
            reader.problems.append("The corner radius must be less than half of the width and depth")
    material = data.get("material")
    if material is not None and (
        not isinstance(material, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+()/-]{0,254}", material)
    ):
        reader.problems.append("The material must be a name such as S235JR")
    form = PartForm(shape, sizes, radius or 0.0, material, faces=faces(shape, sizes, radius or 0.0))
    holes = [_read_hole(reader, item, form) for item in reader.items(data.get("holes"), "holes")]
    pockets = [_read_pocket(reader, item, form) for item in reader.items(data.get("pockets"), "pockets")]
    slots = [_read_slot(reader, item, form) for item in reader.items(data.get("slots"), "slots")]
    if sum(len(hole.positions) for hole in holes if hole is not None) > MAX_HOLES:
        reader.problems.append(f"There can be at most {MAX_HOLES} holes")
    if reader.problems:
        raise FormError(reader.problems[:20])
    form = PartForm(
        shape, sizes, radius or 0.0, material, tuple(holes), tuple(pockets), tuple(slots), form.faces
    )
    if problems := _check_places(form):
        raise FormError(problems)
    return form


def form_values(form: PartForm) -> dict[str, Any]:
    """The checked form as JSON values, with everything filled in. ``read_form`` reads it again."""

    def item(feature: Hole | Pocket | Slot, **values: Any) -> dict[str, Any]:
        found = {"name": feature.name, "face": feature.face, "depth": feature.depth, **values}
        return {key: value for key, value in found.items() if value is not None}

    holes = []
    for hole in form.holes:
        circle, cut = hole.bolt_circle, hole.counterbore
        holes.append(item(
            hole,
            thread=hole.thread,
            diameter=None if hole.thread else hole.diameter,
            counterbore={"diameter": cut[0], "depth": cut[1]} if cut else None,
            positions=None if circle else [list(position) for position in hole.positions],
            bolt_circle={
                "diameter": circle.diameter, "count": circle.count,
                "start_angle": circle.start_angle, "center": list(circle.center),
            } if circle else None,
        ))
    pockets = [
        item(
            pocket, width=pocket.width, height=pocket.height, center=list(pocket.center),
            corner_radius=pocket.corner_radius,
        )
        for pocket in form.pockets
    ]
    slots = [
        item(slot, width=slot.width, length=slot.length, center=list(slot.center), angle=slot.angle)
        for slot in form.slots
    ]
    values = {
        "shape": form.shape,
        "sizes": dict(form.sizes),
        "corner_radius": form.corner_radius or None,
        "material": form.material,
        "holes": holes,
        "pockets": pockets,
        "slots": slots,
    }
    return {key: value for key, value in values.items() if value not in (None, [])}
