"""Make a drawing page for a part: views, main dimensions and a title block.

The dimensions come from the solid, and each one is compared with the value that FreeCAD shows. One
that differs, or that cannot be placed, is left out and named in the report: no number is better
than a wrong one.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import FreeCAD  # type: ignore
import Part  # type: ignore
from drawing_layout import arrange, dimension_offset, place_labels, scale_text, text_place
from hole_positions import Position, bolt_circle, from_first_hole, plan_positions, unique
from modelryx_freecad_shared import settle_techdraw_views
from profile_holes import PATTERNS

PAGE_NAME = "AutomaticDrawing"
TEMPLATE = "Mod/TechDraw/Templates/ISO/A3_Landscape_ISO5457_minimal.svg"
# On the page: the values of the title block, and what the page looked like when it was made.
PROPERTY = "ModelryxDrawing"
PROJECTION_SETTING = "MODELRYX_FREECAD_DRAWING_PROJECTION"
# The fields that Modelryx fills in, with the longest text that fits in the title block.
FIELDS = {
    "number": ("drawing_number", 38),
    "revision": ("revision_index", 8),
    "title": ("title", 38),
    "material": ("part_material", 38),
    "created_by": ("creator", 26),
    "owner": ("legal_owner_1", 18),
    "date": ("date_of_issue", 10),
}
TOLERANCE = 1e-4  # mm
MAX_CYLINDERS = 5000
MAX_LABELS = 12  # Per view.
MAX_CENTER_MARKS = 200
DRAFT_NOTES = (
    "Created automatically - check before use.",
    "Only the overall size and round holes have dimensions.",
)


# The solid ---------------------------------------------------------------------------------------


def _has_solid(obj: Any) -> bool:
    shape = getattr(obj, "Shape", None)
    return shape is not None and not shape.isNull() and bool(shape.Solids)


def drawn_object(document: Any) -> Any:
    """The one solid of a part, or a reason that a designer can act on."""
    if any(obj.TypeId == "TechDraw::DrawPage" for obj in document.Objects):
        raise ValueError("The file already has a drawing page")
    if any(obj.TypeId.startswith("App::Link") for obj in document.Objects):
        raise ValueError("The file uses links to other objects; a drawing can only be made of a part")
    containers = {"App::Part", "App::DocumentObjectGroup", "Assembly::AssemblyObject"}
    solids = []
    for obj in document.Objects:
        if obj.TypeId in containers or not _has_solid(obj):
            continue
        parent = obj.getParentGeoFeatureGroup()
        if parent is not None and parent.TypeId == "PartDesign::Body":
            continue  # A step of the body.
        if any(user.TypeId not in containers and _has_solid(user) for user in obj.InList):
            continue  # Used by a later operation, such as a cut.
        solids.append(obj)
    if not solids:
        raise ValueError("The file has no solid to draw")
    if len(solids) > 1:
        names = ", ".join(str(obj.Label) for obj in solids[:5])
        raise ValueError(
            f"A drawing can only be made of a file with one solid; this one has {len(solids)}: {names}"
        )
    if len(solids[0].Shape.Solids) != 1:
        raise ValueError(f"{solids[0].Label} consists of {len(solids[0].Shape.Solids)} separate solids")
    return solids[0]


def global_shape(obj: Any) -> Any:
    """The shape where the drawing shows it, which includes the placement of an App::Part."""
    shape = obj.Shape.copy()
    shape.Placement = obj.getGlobalPlacement()
    return shape


@dataclass
class Cylinder:
    """A full cylinder of the solid: a hole, or an outside such as that of a shaft."""

    diameter: float
    center: Any
    axis: Any
    hole: bool
    through: bool | None = None
    depth: float | None = None
    # The side from which a blind hole was made.
    opens_to: Any = None
    thread: str | None = None


def _direction(axis: Any) -> Any:
    """The same vector for both directions of a line."""
    first = next(value for value in (axis.x, axis.y, axis.z) if abs(value) > 1e-6)
    return axis if first > 0 else axis * -1


class _Solid:
    def __init__(self, shape: Any):
        self.shape = shape
        self.faces = [(face, face.BoundBox) for face in shape.Faces]

    def _behind(self, end: Any, outwards: Any, side: Any, radius: float) -> bool:
        """Whether there is material behind the end of a hole, close to its wall.

        Not on its axis, where the bottom of a counterbore has the next hole, and a drilled hole
        has its cone.
        """
        edge = end + side * (radius * 0.98)
        for face, box in self.faces:
            if _near(box, edge) and face.isInside(edge, 1e-5, True):
                return True
        beyond = edge + outwards * (radius * 0.05)
        # Asking the solid takes long if it has many faces, so only if a face can be there.
        return any(_near(box, beyond) for _face, box in self.faces) and self.shape.isInside(
            beyond, 1e-6, False
        )

    def closed(self, end: Any, outwards: Any, radius: float) -> bool | None:
        """Whether a hole has a bottom here, or None if only on one side."""
        across = FreeCAD.Vector(1, 0, 0) if abs(outwards.x) < 0.9 else FreeCAD.Vector(0, 1, 0)
        first = outwards.cross(across).normalize()
        second = outwards.cross(first).normalize()
        found = {
            self._behind(
                end, outwards, first * math.cos(angle) + second * math.sin(angle), radius
            )
            for angle in (0.3, 0.3 + 2 * math.pi / 3, 0.3 + 4 * math.pi / 3)
        }
        return found.pop() if len(found) == 1 else None

    def cylinders(self) -> list[Cylinder]:
        lines: dict[tuple[Any, ...], tuple[Any, Any, float, bool, list[tuple[float, float, float]]]]
        lines = {}
        for face, _box in self.faces:
            surface = face.Surface
            if not isinstance(surface, Part.Cylinder):
                continue
            first, last, bottom, top = face.ParameterRange
            middle = ((first + last) / 2, (bottom + top) / 2)
            point, normal = face.valueAt(*middle), face.normalAt(*middle)
            offset = point - surface.Center
            radial = offset - surface.Axis * offset.dot(surface.Axis)
            hole = normal.dot(radial) < 0
            axis = _direction(surface.Axis)
            foot = surface.Center - axis * surface.Center.dot(axis)
            ends = sorted(
                (surface.Center + surface.Axis * value).dot(axis) for value in (bottom, top)
            )
            key = (
                hole, round(surface.Radius, 4),
                *(round(value, 4) + 0.0 for value in (*foot, *axis)),
            )
            lines.setdefault(key, (foot, axis, float(surface.Radius), hole, []))[4].append(
                (ends[0], ends[1], last - first)
            )
            if len(lines) > MAX_CYLINDERS:
                raise ValueError(f"The part has more than {MAX_CYLINDERS} holes and rounded faces")
        found = []
        for foot, axis, radius, hole, walls in lines.values():
            # Walls that touch belong together; a gap is where the hole crosses an open space.
            pieces: list[list[float]] = []
            for start, end, angle in sorted(walls):
                if pieces and start <= pieces[-1][1] + 1e-5:
                    pieces[-1][1] = max(pieces[-1][1], end)
                    pieces[-1][2] += angle
                else:
                    pieces.append([start, end, angle])
            # Fillets, slots and notches do not go all the way around.
            pieces = [piece for piece in pieces if piece[2] >= 2 * math.pi - 1e-3]
            if not pieces:
                continue
            cylinder = Cylinder(radius * 2, foot, axis, hole)
            if hole:
                self._measure(cylinder, pieces[0][0], pieces[-1][1])
            found.append(cylinder)
        return found

    def countersinks(self, holes: list[Cylinder]) -> int:
        """How many of the holes get wider in a cone, which the drawing does not dimension."""
        cones = []
        for face, _box in self.faces:
            if isinstance(face.Surface, Part.Cone):
                widest = max(
                    (edge.Curve.Radius for edge in face.Edges if isinstance(edge.Curve, Part.Circle)),
                    default=0.0,
                )
                cones.append((face.Surface.Center, face.Surface.Axis, float(widest)))
        return sum(
            any(
                widest > hole.diameter / 2 + TOLERANCE
                and abs(axis.dot(hole.axis)) > 1 - 1e-9
                and _on_line(hole, center)
                for center, axis, widest in cones
            )
            for hole in holes
        )

    def _measure(self, hole: Cylinder, start: float, end: float) -> None:
        radius = hole.diameter / 2
        at_start = self.closed(hole.center + hole.axis * start, hole.axis * -1, radius)
        at_end = self.closed(hole.center + hole.axis * end, hole.axis, radius)
        if at_start is None or at_end is None or (at_start and at_end):
            return  # Such as a hole that ends on a slope: no depth is better than a wrong one.
        hole.through = not at_start and not at_end
        if not hole.through:
            hole.depth = end - start
            hole.opens_to = hole.axis if at_start else hole.axis * -1


def _near(box: Any, point: Any) -> bool:
    return (
        box.XMin - 1e-5 <= point.x <= box.XMax + 1e-5
        and box.YMin - 1e-5 <= point.y <= box.YMax + 1e-5
        and box.ZMin - 1e-5 <= point.z <= box.ZMax + 1e-5
    )


# Threads -----------------------------------------------------------------------------------------


def _profile_centers(feature: Any) -> list[tuple[Any, float]]:
    """The circles and points of the sketch of a feature, where the drawing shows them."""
    profile = feature.Profile
    if isinstance(profile, (tuple, list)):
        profile = profile[0] if profile else None
    shape = getattr(profile, "Shape", None)
    if shape is None or shape.isNull():
        return []
    shape = shape.copy()
    shape.Placement = profile.getGlobalPlacement()
    return [
        (edge.Curve.Center, float(edge.Curve.Radius) * 2)
        for edge in shape.Edges
        if isinstance(edge.Curve, Part.Circle)
    ]


def _on_line(hole: Cylinder, point: Any) -> bool:
    offset = point - hole.center
    return (offset - hole.axis * offset.dot(hole.axis)).Length < TOLERANCE


def _thread_text(feature: Any, hole: Cylinder) -> str:
    size = str(feature.ThreadSize)
    depth_type = str(getattr(feature, "ThreadDepthType", "Hole Depth"))
    if hole.through and depth_type != "Dimension":
        return f"{size} through"
    depth = float(getattr(feature.ThreadDepth, "Value", feature.ThreadDepth))
    if depth_type == "Hole Depth" and hole.depth is not None:
        depth = hole.depth
    return f"{size}, {_number(depth)} deep"


def add_threads(document: Any, holes: list[Cylinder]) -> list[str]:
    """Name the thread of tapped holes. Return what could not be decided."""
    copied = {
        original
        for obj in document.Objects
        if obj.TypeId in PATTERNS
        for original in getattr(obj, "Originals", ()) or ()
    }
    whole_body_copied = any(
        obj.TypeId in PATTERNS and not getattr(obj, "Originals", None) for obj in document.Objects
    )
    threaded: list[tuple[Any, float]] = []
    plain: set[float] = set()
    for feature in document.Objects:
        if feature.TypeId in {"PartDesign::Pad", "PartDesign::Pocket"}:
            plain.update(diameter for _center, diameter in _profile_centers(feature))
        if feature.TypeId != "PartDesign::Hole":
            continue
        diameter = float(feature.Diameter)
        if not feature.Threaded or str(feature.ThreadType) == "None":
            plain.add(diameter)
            continue
        threaded.append((feature, diameter))
        for hole in holes:
            # The counterbore around it has the same axis, but not the thread.
            if hole.thread is None and hole.diameter <= _thread_limit(feature) and any(
                _on_line(hole, center) for center, _diameter in _profile_centers(feature)
            ):
                hole.thread = _thread_text(feature, hole)
    unclear = set()
    for feature, _diameter in threaded:
        direct = {hole.diameter for hole in holes if hole.thread and any(
            _on_line(hole, center) for center, _size in _profile_centers(feature)
        )}
        for hole in holes:
            if hole.thread or not any(abs(hole.diameter - size) < TOLERANCE for size in direct):
                continue
            if (feature in copied or whole_body_copied) and not any(
                abs(hole.diameter - size) < TOLERANCE for size in plain
            ):
                hole.thread = _thread_text(feature, hole)
            else:
                unclear.add(f"whether every ⌀{_number(hole.diameter)} hole has a thread")
    return sorted(unclear)


def _thread_limit(feature: Any) -> float:
    """No cylinder of the threaded part itself is wider than this."""
    if str(getattr(feature, "HoleCutType", "None")) == "None":
        return math.inf
    return float(feature.HoleCutDiameter) - TOLERANCE


# The page ----------------------------------------------------------------------------------------


def _number(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


@dataclass
class _Group:
    """Equal holes that share one label."""

    diameter: float
    suffix: str
    thread: str | None
    members: list[Cylinder] = field(default_factory=list)
    bolt_circle: float | None = None

    def _label(self, diameter: str) -> str:
        count = f"{len(self.members)}x " if len(self.members) > 1 else ""
        circle = f" on ⌀{_number(self.bolt_circle)} circle" if self.bolt_circle else ""
        return count + (self.thread or f"⌀{diameter}{self.suffix}") + circle

    @property
    def text(self) -> str:
        """The label as it looks on the drawing."""
        return self._label(_number(self.diameter))

    @property
    def format(self) -> str:
        """The label for FreeCAD, which puts in the measured diameter."""
        return self._label("%.3w")


def _groups(cylinders: Iterable[Cylinder]) -> list[_Group]:
    groups: dict[tuple[Any, ...], _Group] = {}
    for cylinder in cylinders:
        suffix = ""
        if cylinder.hole and cylinder.through:
            suffix = " through"
        elif cylinder.depth is not None:
            suffix = f", {_number(cylinder.depth)} deep"
        key = (cylinder.hole, round(cylinder.diameter, 4), suffix, cylinder.thread)
        groups.setdefault(key, _Group(cylinder.diameter, suffix, cylinder.thread)).members.append(
            cylinder
        )
    return list(groups.values())


def _front(size: Any, cylinders: list[Cylinder]) -> tuple[Any, Any]:
    """The direction of the front view and what is to its right.

    It shows the largest outline, from the side where the blind holes open.
    """
    vector = FreeCAD.Vector
    areas = {
        "Y": (size.x * size.z, vector(0, -1, 0)),
        "Z": (size.x * size.y, vector(0, 0, 1)),
        "X": (size.y * size.z, vector(1, 0, 0)),
    }
    largest = max(area for area, _direction_ in areas.values())
    front = next(direction for area, direction in areas.values() if area >= largest * 0.99)
    openings = [cylinder.opens_to.dot(front) for cylinder in cylinders if cylinder.opens_to]
    if sum(value > 0.999 for value in openings) < sum(value < -0.999 for value in openings):
        front = front * -1
    up = vector(0, 1, 0) if abs(front.z) > 0.5 else vector(0, 0, 1)
    right = up.cross(front)
    if _along(size, up) > 1.2 * _along(size, right):
        right = up  # The sheet is wider than high.
    return front, right


def _along(size: Any, direction: Any) -> float:
    return abs(direction.x) * size.x + abs(direction.y) * size.y + abs(direction.z) * size.z


def _iso_directions(front: Any, right: Any) -> tuple[Any, Any]:
    above = front.cross(right)
    if abs(front.z) > 0.5:  # A plate: lay it flat.
        direction, up = right - above + front, front
    else:
        direction, up = right + above + front, above
    return direction.normalize(), up.cross(direction).normalize()


def _projected_size(size: Any, direction: Any, right: Any) -> tuple[float, float]:
    above = direction.cross(right)
    return _along(size, right), _along(size, above)


def third_angle(values: dict[str, Any]) -> bool:
    name = str(values.get("projection") or os.environ.get(PROJECTION_SETTING) or "third").strip()
    if name.casefold() not in {"first", "third"}:
        raise ValueError(f"{PROJECTION_SETTING} must be first or third")
    return name.casefold() == "third"


def _template(document: Any, is_third: bool) -> Any:
    source = (Path(FreeCAD.getResourceDir()) / TEMPLATE).read_text(encoding="utf-8")
    if is_third:
        # The template shows the first angle symbol. In third angle the circles are on the left.
        replaced = source
        for old, new in (
            ('d="m 389,234 -10,2.5 v 5 l 10,2.5 z"', 'd="m 401,234 -10,2.5 v 5 l 10,2.5 z"'),
            ('cx="396" cy="239" r="2.5"', 'cx="384" cy="239" r="2.5"'),
            ('cx="396" cy="239" r="5"', 'cx="384" cy="239" r="5"'),
            ('d="m 396,245 v -12"', 'd="m 384,245 v -12"'),
        ):
            if replaced.count(old) != 1:
                raise ValueError("The drawing template of this FreeCAD version is not supported")
            replaced = replaced.replace(old, new)
        source = replaced
    template = document.addObject("TechDraw::DrawSVGTemplate", "AutomaticDrawingTemplate")
    # FreeCAD copies the file into the document.
    with tempfile.TemporaryDirectory(prefix="modelryx-drawing-") as directory:
        path = Path(directory) / "A3_Landscape.svg"
        path.write_text(source, encoding="utf-8")
        template.Template = str(path)
    return template


def _fill_title_block(template: Any, values: dict[str, Any], scale: float) -> None:
    # The template has example names and a material. Clear everything that is not known.
    texts = {name: "" for name in template.EditableTexts}
    for key, (name, longest) in FIELDS.items():
        text = str(values.get(key) or "").strip()
        texts[name] = text if len(text) <= longest else text[: longest - 1] + "…"
    texts["date_of_issue"] = texts["date_of_issue"] or datetime.now(UTC).date().isoformat()
    texts["document_type"] = "Part drawing (draft)"
    texts["scale"] = scale_text(scale)
    texts["sheet_number"] = "1 / 1"
    template.EditableTexts = texts


def _check_values(values: Any) -> None:
    if not isinstance(values, dict) or not set(values) <= {*FIELDS, "projection"}:
        raise ValueError("Drawing values contain unsupported fields")
    for value in values.values():
        if value is not None and (
            not isinstance(value, str) or len(value) > 255 or not value.isprintable()
        ):
            raise ValueError("Drawing values must be single lines of text")


def _circle_edges(view: Any) -> list[tuple[int, float, float, float]]:
    """Index, center and radius of the circles in a view, in mm of the part from its center."""
    found = []
    for index in range(len(view.getVisibleEdges()) + len(view.getHiddenEdges())):
        curve = view.getEdgeByIndex(index).Curve
        if isinstance(curve, Part.Circle):
            found.append((index, curve.Center.x, curve.Center.y, float(curve.Radius)))
    return found


@dataclass
class _ViewPlan:
    """What a view shows of the part, in mm of the part from its center."""

    direction: Any
    right: Any
    width: float
    height: float
    middle: Any
    # A round part, whose diameter says the same as its width and height.
    is_round: bool = False
    positions: list[Position] = field(default_factory=list)

    def point(self, cylinder: Cylinder) -> tuple[float, float]:
        offset = cylinder.center - self.middle
        return offset.dot(self.right), offset.dot(self.direction.cross(self.right))

    def add_cylinders(self, name: str, cylinders: list[Cylinder], groups: list[_Group]) -> str | None:
        """Decide how to say where the cylinders are. Return what cannot be said."""
        points = unique([self.point(item) for item in cylinders])
        self.is_round = any(
            not item.hole
            and abs(item.diameter - self.width) < TOLERANCE
            and abs(item.diameter - self.height) < TOLERANCE
            for item in cylinders
        )
        on_circles: list[tuple[float, float]] = []
        others: list[tuple[float, float]] = []
        for group in groups:
            members = [self.point(item) for item in group.members]
            group.bolt_circle = bolt_circle(members, points, self.is_round)
            (others if group.bolt_circle is None else on_circles).extend(members)
        # Holes on a bolt circle can have a counterbore in another group.
        positions = plan_positions(others, (self.width / 2, self.height / 2), self.is_round)
        if positions is None:
            return f"the positions of the holes in the {name} view"
        self.positions = positions
        return None


def _vertices(view: Any) -> list[tuple[str, float, float]]:
    """The points of a view that a dimension can follow, also the centers of its circles."""
    count = len(view.getVisibleVertexes()) + len(view.getHiddenVertexes())
    points = [(index, view.getVertexByIndex(index).Point) for index in range(count)]
    return [(f"Vertex{index}", point.x, point.y) for index, point in points]


def _vertex_at(vertices: list[tuple[str, float, float]], point: tuple[float, float]) -> str | None:
    return next(
        (
            name for name, x, y in vertices
            if abs(x - point[0]) < 1e-3 and abs(y - point[1]) < 1e-3
        ),
        None,
    )


def _datum(
    plan: _ViewPlan, horizontal: bool, vertices: list[tuple[str, float, float]]
) -> str | None:
    """The point that positions are measured from: a corner, or the center of a round part."""
    if plan.is_round:
        return _vertex_at(vertices, (0.0, 0.0))
    edge = -(plan.width if horizontal else plan.height) / 2
    corners = [
        ((y, x) if horizontal else (x, y), name)
        for name, x, y in vertices
        if abs((x if horizontal else y) - edge) < 1e-3
    ]
    return min(corners)[1] if corners else None


def create_drawing(document: Any, values: Any) -> dict[str, Any]:
    """Add the drawing page, and return what it shows and what it leaves out."""
    import TechDraw  # type: ignore

    _check_values(values)
    is_third = third_angle(values)
    source = drawn_object(document)
    shape = global_shape(source)
    box = shape.optimalBoundingBox(False, False)
    size = FreeCAD.Vector(box.XLength, box.YLength, box.ZLength)
    if min(size) <= 0:
        raise ValueError("The part has no thickness")
    solid = _Solid(shape)
    cylinders = solid.cylinders()
    holes = [cylinder for cylinder in cylinders if cylinder.hole]
    left_out = add_threads(document, holes)
    if sunk := solid.countersinks(holes):
        left_out.append(f"the countersink of {sunk} hole{'s' if sunk > 1 else ''}")

    front_direction, right = _front(size, cylinders)
    above = front_direction.cross(right)
    directions = {"front": front_direction, "top": above, "right": right}
    extents = (_along(size, right), _along(size, above), _along(size, front_direction))

    groups: dict[str, list[_Group]] = {}
    plans: dict[str, _ViewPlan] = {}
    placed = 0
    for name, direction in directions.items():
        view_right = front_direction * -1 if name == "right" else right
        plans[name] = plan = _ViewPlan(
            direction, view_right, _along(size, view_right),
            _along(size, direction.cross(view_right)), box.Center,
        )
        in_view = [item for item in cylinders if abs(item.axis.dot(direction)) > 1 - 1e-9]
        placed += len(in_view)
        found = sorted(_groups(in_view), key=lambda group: -group.diameter)
        if unclear := plan.add_cylinders(name, in_view, found):
            left_out.append(unclear)
        if len(found) > MAX_LABELS:
            left_out.append(f"{len(found) - MAX_LABELS} hole sizes in the {name} view")
            found = found[:MAX_LABELS]
        groups[name] = found
    if placed < len(cylinders):
        count = len(cylinders) - placed
        left_out.append(f"{count} hole{'s' if count > 1 else ''} or cylinder at an angle to the views")

    # The diameter of a round part says the same as its width and height.
    round_directions = [plan.direction for plan in plans.values() if plan.is_round]

    def is_shown(measured: Any) -> bool:
        return all(abs(direction.dot(measured)) > 1e-9 for direction in round_directions)

    overall = {
        ("front", True): (right, extents[0]),
        ("front", False): (above, extents[1]),
        ("right", True): (front_direction, extents[2]),
    }
    overall = {key: value for key, value in overall.items() if is_shown(value[0])}
    rows = {
        name: tuple(
            sum(position.horizontal == horizontal for position in plan.positions)
            + ((name, horizontal) in overall)
            for horizontal in (True, False)
        )
        for name, plan in plans.items()
    }

    iso_direction, iso_right = _iso_directions(front_direction, right)
    layout = arrange(
        extents,
        _projected_size(size, iso_direction, iso_right),
        {name: [group.text for group in found] for name, found in groups.items()},
        is_third,
        rows,
    )
    scale = layout.scale

    page = document.addObject("TechDraw::DrawPage", PAGE_NAME)
    template = _template(document, is_third)
    page.Template = template
    projection = "Third angle" if is_third else "First angle"
    page.ProjectionType = projection
    page.Scale = scale
    _fill_title_block(template, values, scale)

    group = document.addObject("TechDraw::DrawProjGroup", "AutomaticViews")
    page.addView(group)
    group.Source = [source]
    group.ProjectionType = projection
    group.AutoDistribute = False
    group.ScaleType = "Custom"
    group.addProjection("Front")
    group.Anchor.Direction = front_direction
    group.Anchor.XDirection = right
    views = {
        "front": group.Anchor,
        "top": group.addProjection("Top"),
        "right": group.addProjection("Right"),
    }
    group.Scale = scale
    group.X, group.Y = layout.front
    for name, position in (("top", layout.top), ("right", layout.right)):
        views[name].X = position[0] - layout.front[0]
        views[name].Y = position[1] - layout.front[1]
    for view in views.values():
        view.HardHidden = True
    iso = document.addObject("TechDraw::DrawViewPart", "AutomaticView3D")
    page.addView(iso)
    iso.Source = [source]
    iso.Direction, iso.XDirection = iso_direction, iso_right
    iso.ScaleType, iso.Scale = "Custom", layout.iso_scale
    iso.X, iso.Y = layout.iso
    document.recompute()
    settle_techdraw_views(document)
    for name, view in views.items():
        if (
            (view.Direction - directions[name]).Length > 1e-6
            or (view.XDirection - plans[name].right).Length > 1e-6
            or not view.getVisibleEdges()
        ):
            raise ValueError(f"FreeCAD could not draw the {name} view")

    # Dimension, value, view, text, and whether it says where a hole is.
    expected: list[tuple[Any, float, str, str, bool]] = []

    def place(
        name: str, horizontal: bool, rows: list[tuple[Any, float, float, str]]
    ) -> None:
        """Put dimensions below or to the left of their view, the later ones further away."""
        plan = plans[name]
        # Below the top view of a third angle drawing is the front view.
        side = 1 if name == "top" and horizontal and is_third else -1
        for row, (dimension, start, end, text) in enumerate(rows):
            # The lines of the dimensions further away pass here, and those of the one before end.
            crossing = [
                place * scale for other, (_dimension, *places, _text) in enumerate(rows)
                if other == row - 1 or other > row for place in places
            ]
            along = text_place(start * scale, end * scale, text, crossing)
            away = (plan.height if horizontal else plan.width) * scale / 2 + dimension_offset(row)
            dimension.X, dimension.Y = (along, side * away) if horizontal else (side * away, along)

    for name, plan in plans.items():
        view = views[name]
        vertices = _vertices(view) if plan.positions else []
        stacks: dict[bool, list[tuple[Any, float, float, str]]] = {True: [], False: []}
        # Points of the part, not of the sheet: FreeCAD moves the dimension with the hole.
        datums = {horizontal: _datum(plan, horizontal, vertices) for horizontal in (True, False)}
        wanted = []
        for horizontal, datum in datums.items():
            along = [item for item in plan.positions if item.horizontal == horizontal]
            if datum is None and any(item.start is None for item in along):
                side = "left" if horizontal else "bottom"
                left_out.append(f"how far the holes in the {name} view are from the {side} edge")
                along = from_first_hole(along)
            wanted.extend(along)
        for position in sorted(wanted, key=lambda item: item.value):
            text = position.prefix + _number(position.value)
            start = (
                datums[position.horizontal] if position.start is None
                else _vertex_at(vertices, position.start)
            )
            end = _vertex_at(vertices, position.end)
            if start is None or end is None:
                left_out.append(f"the hole position {text} in the {name} view")
                continue
            dimension = document.addObject("TechDraw::DrawViewDimension", "AutomaticPosition")
            page.addView(dimension)
            dimension.Type = "DistanceX" if position.horizontal else "DistanceY"
            dimension.References2D = [(view, start), (view, end)]
            dimension.FormatSpec = f"{position.prefix}%.3w"
            axis = 0 if position.horizontal else 1
            edge = 0.0 if plan.is_round else -(plan.width, plan.height)[axis] / 2
            stacks[position.horizontal].append((
                dimension, edge if position.start is None else position.start[axis],
                position.end[axis], text,
            ))
            expected.append((dimension, position.value, name, text, True))
        for horizontal, stack in stacks.items():
            if (name, horizontal) in overall:
                value = overall[name, horizontal][1]
                dimension = TechDraw.makeExtentDim(view, [], 0 if horizontal else 1)
                dimension.FormatSpec = "%.3w"
                stack.append((dimension, -value / 2, value / 2, _number(value)))
                expected.append((dimension, value, name, _number(value), False))
            place(name, horizontal, stack)

    marks = 0
    for name, found in groups.items():
        view = views[name]
        edges = _circle_edges(view)
        labelled = []
        for item in found:
            circles = []
            for member in item.members:
                x, y = plans[name].point(member)
                edge = next(
                    (
                        index for index, edge_x, edge_y, radius in edges
                        if abs(edge_x - x) + abs(edge_y - y) < 1e-3
                        and abs(radius - member.diameter / 2) < TOLERANCE
                    ),
                    None,
                )
                if edge is not None:
                    circles.append((x, y, member.diameter / 2, edge))
            if circles:
                labelled.append((item, circles))
            else:
                left_out.append(f"{item.text} in the {name} view")
        half_width = plans[name].width * scale / 2
        positions = place_labels(
            [
                (item.text, [(x * scale, y * scale, r * scale) for x, y, r, _edge in circles])
                for item, circles in labelled
            ],
            half_width,
        )
        centers = set()
        for (item, circles), position in zip(labelled, positions, strict=True):
            dimension = document.addObject("TechDraw::DrawViewDimension", "AutomaticDiameter")
            page.addView(dimension)
            dimension.Type = "Diameter"
            dimension.References2D = [(view, [f"Edge{circles[position.hole][3]}"])]
            dimension.FormatSpec = item.format
            # A thread has its own size, not the diameter of the drilled hole.
            dimension.Arbitrary = item.thread is not None
            dimension.X, dimension.Y = position.x, position.y
            expected.append((dimension, item.diameter, name, item.text, False))
            centers.update((round(x, 6), round(y, 6), r) for x, y, r, _edge in circles)
        largest: dict[tuple[float, float], float] = {}
        for x, y, radius in centers:
            largest[x, y] = max(radius, largest.get((x, y), 0))
        for (x, y), radius in largest.items():
            marks += 1
            if marks > MAX_CENTER_MARKS:
                break
            reach = radius + 2 / scale
            for dx, dy in ((reach, 0), (0, reach)):
                view.makeCosmeticLine(
                    FreeCAD.Vector(x - dx, y - dy, 0), FreeCAD.Vector(x + dx, y + dy, 0),
                    4, 0.18, (0.0, 0.0, 0.0, 0.0),
                )
    document.recompute()
    settle_techdraw_views(document)

    shown = []
    for dimension, value, view_name, text, is_position in expected:
        try:
            measured_value = float(dimension.getRawValue())
        except (RuntimeError, ValueError):
            measured_value = math.nan
        if not abs(measured_value - value) <= max(TOLERANCE, value * 1e-6):
            left_out.append(f"{text} in the {view_name} view")
            document.removeObject(dimension.Name)
            continue
        shown.append({
            "view": view_name, "text": text, "value_mm": round(value, 6),
            **({"position": True} if is_position else {}),
        })
    if not shown:
        raise ValueError("FreeCAD could not measure the views")

    note = document.addObject("TechDraw::DrawViewAnnotation", "AutomaticNote")
    page.addView(note)
    lines = list(DRAFT_NOTES)
    if left_out:
        lines.append(f"Also missing: {left_out[0]}" + (
            f" and {len(left_out) - 1} more." if len(left_out) > 1 else "."
        ))
    note.Text = lines
    note.TextSize = 3.5
    note.X, note.Y = 24 + max(map(len, lines)) * 1.15, 35
    document.recompute()
    settle_techdraw_views(document)
    page.addProperty("App::PropertyString", PROPERTY, "Modelryx")
    setattr(page, PROPERTY, json.dumps({
        "values": {**values, "projection": "third" if is_third else "first"},
        "fingerprint": _fingerprint(page),
    }))
    return {
        "page": page.Name,
        "projection": "third" if is_third else "first",
        "scale": scale_text(scale),
        "dimensions": shown,
        "not_dimensioned": left_out,
    }


# Keeping it up to date ---------------------------------------------------------------------------


def _views(page: Any) -> list[Any]:
    """The views and dimensions of a page, also those in a group of projections."""
    found = []
    for view in page.Views:
        found.append(view)
        if view.TypeId == "TechDraw::DrawProjGroup":
            found.extend(view.Views)
    return found


def _fingerprint(page: Any) -> str:
    """What a designer can change on the page. A change of the part does not count."""

    def plain(value: Any) -> Any:
        if hasattr(value, "Value"):
            value = value.Value
        if hasattr(value, "x"):
            return [round(number, 3) + 0.0 for number in (value.x, value.y, value.z)]
        if isinstance(value, float):
            return round(value, 3) + 0.0
        return value if isinstance(value, (bool, int, str)) else [str(item) for item in value]

    views = {
        view.Name: [
            view.TypeId,
            *(
                plain(getattr(view, name))
                for name in (
                    "X", "Y", "Scale", "Rotation", "Direction", "HardHidden", "Type", "FormatSpec",
                    "Arbitrary", "EqualTolerance", "OverTolerance", "UnderTolerance", "Text",
                )
                if name in view.PropertiesList
            ),
        ]
        for view in _views(page)
    }
    content = [views, dict(page.Template.EditableTexts) if page.Template else None]
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


@dataclass
class AutomaticDrawing:
    """The drawing page that Modelryx made earlier in this file."""

    values: dict[str, Any]
    names: set[str]
    changed_by_hand: bool


def take_down_drawing(document: Any) -> AutomaticDrawing | None:
    """Remove the automatic drawing before an edit. One that a designer changed stays."""
    page = next(
        (
            obj for obj in document.Objects
            if obj.TypeId == "TechDraw::DrawPage" and PROPERTY in obj.PropertiesList
        ),
        None,
    )
    if page is None:
        return None
    try:
        record = json.loads(getattr(page, PROPERTY))
        values, fingerprint = record["values"], record["fingerprint"]
        _check_values(values)
    except (KeyError, TypeError, ValueError):
        values, fingerprint = {}, None
    if fingerprint != _fingerprint(page):
        return AutomaticDrawing(values, set(), True)
    objects = [*reversed(_views(page)), page.Template, page]
    names = [obj.Name for obj in objects]
    _remove(document, names)
    return AutomaticDrawing(values, set(names), False)


def _remove(document: Any, names: Iterable[str]) -> None:
    for name in names:
        if document.getObject(name) is not None:  # A group removes its views itself.
            document.removeObject(name)


def redraw(document: Any, drawing: AutomaticDrawing, **changed: Any) -> dict[str, Any]:
    """Make the drawing again after an edit, and say what happened to it."""
    if drawing.changed_by_hand:
        return {
            "status": "kept",
            "message": "The drawing was changed by hand, so it was not made again. "
            "Check its hole numbers and depths.",
        }
    before = {obj.Name for obj in document.Objects}
    try:
        return {"status": "redrawn", **create_drawing(document, {**drawing.values, **changed})}
    except ValueError as error:
        # An outdated drawing is worse than none.
        added = [obj.Name for obj in document.Objects if obj.Name not in before]
        _remove(document, reversed(added))
        document.recompute()
        return {
            "status": "removed",
            "message": f"The drawing was removed, because it could not be made again: {error}",
        }
