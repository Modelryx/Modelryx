"""Holes that a designer drew as circles in the sketch of a pad or pocket, and their copies.

The sketch says what was meant, and the solid whether it became a hole: a circle can also be the
wall of a ring-shaped groove, a boss, or a notch at the edge of the part. In the same way, a copy
made by a pattern can lie beside the part, or on a hole that is already there.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import Part  # type: ignore

MAX_WIRES = 2000
TOLERANCE = 1e-5  # mm


@dataclass
class ProfileHoles:
    """What the closed lines of one sketch became."""

    holes: list[dict[str, Any]] = field(default_factory=list)
    pockets: int = 0
    # Circles inside each other, whose meaning is not certain.
    ambiguous: bool = False


@dataclass(frozen=True)
class _Wall:
    """A cylindrical face that surrounds empty space, along the axis of a hole."""

    start: float
    end: float
    angle: float


def _circle(wire: Any) -> Any | None:
    """The circle of a wire that is one full circle."""
    edges = wire.Edges
    if len(edges) != 1 or not isinstance(edges[0].Curve, Part.Circle) or not wire.isClosed():
        return None
    return edges[0].Curve


def _box(shape: Any) -> tuple[float, ...]:
    box = shape.BoundBox
    return (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)


def _in_box(point: Any, box: tuple[float, ...]) -> bool:
    return all(
        box[axis] - TOLERANCE <= value <= box[axis + 3] + TOLERANCE
        for axis, value in enumerate((point.x, point.y, point.z))
    )


def _contained_in(wires: list[Any]) -> list[set[int]]:
    """For each wire, the other wires around it."""
    boxes = [_box(wire) for wire in wires]
    faces: dict[int, Any] = {}
    around: list[set[int]] = []
    for index, wire in enumerate(wires):
        inner = boxes[index]
        found = set()
        for other in range(len(wires)):
            outer = boxes[other]
            if other == index or any(
                inner[axis] < outer[axis] - TOLERANCE or inner[axis + 3] > outer[axis + 3] + TOLERANCE
                for axis in range(3)
            ):
                continue
            if other not in faces:
                faces[other] = Part.Face(wires[other])
            if faces[other].isInside(wire.Vertexes[0].Point, TOLERANCE, False):
                found.add(other)
        around.append(found)
    return around


class _Cylinders:
    """The hole walls of a solid, to look up by axis and radius."""

    def __init__(self, shape: Any):
        self.solids = [(solid, _box(solid)) for solid in shape.Solids]
        self.faces = [(face, _box(face)) for face in shape.Faces]
        self.walls = []
        for face, _face_box in self.faces:
            surface = face.Surface
            if not isinstance(surface, Part.Cylinder):
                continue
            first, last, bottom, top = face.ParameterRange
            point = face.valueAt((first + last) / 2, (bottom + top) / 2)
            normal = face.normalAt((first + last) / 2, (bottom + top) / 2)
            offset = point - surface.Center
            radial = offset - surface.Axis * offset.dot(surface.Axis)
            if normal.dot(radial) < 0:  # The material is outside: a hole, not a boss.
                self.walls.append(
                    (float(surface.Radius), surface.Center, surface.Axis, bottom, top, last - first)
                )

    def around(self, center: Any, axis: Any, radius: float) -> list[_Wall]:
        result = []
        for wall_radius, wall_center, wall_axis, bottom, top, angle in self.walls:
            if abs(wall_radius - radius) > TOLERANCE:
                continue
            direction = wall_axis.dot(axis)
            offset = wall_center - center
            along = offset.dot(axis)
            if abs(abs(direction) - 1) > 1e-9 or (offset - axis * along).Length > TOLERANCE:
                continue
            ends = sorted((along + bottom * direction, along + top * direction))
            result.append(_Wall(ends[0], ends[1], angle))
        return result

    def is_closed(self, end: Any, outwards: Any) -> bool:
        """Whether there is material behind the end of a hole."""
        beyond = end + outwards * (TOLERANCE * 100)
        solids = [solid for solid, box in self.solids if _in_box(beyond, box)]
        if not solids:
            return False
        # The flat bottom of a blind hole. Asking the solid takes long if it has many faces.
        if any(_in_box(end, box) and face.isInside(end, TOLERANCE, True) for face, box in self.faces):
            return True
        return any(solid.isInside(beyond, TOLERANCE / 10, False) for solid in solids)


def _complete(walls: list[_Wall]) -> bool:
    """Whether the walls go all the way around; those of a notch do not."""
    return sum(wall.angle for wall in walls) >= 2 * math.pi - 1e-3


def _touches(wall: _Wall, start: float, end: float) -> bool:
    return wall.start - TOLERANCE <= end and wall.end + TOLERANCE >= start


def _measured_hole(circle: Any, result: _Cylinders, base: _Cylinders | None) -> dict[str, Any] | None:
    """Confirm the hole on the solid and measure it.

    Return None if it is none, and an empty record if it only makes an earlier hole longer.
    """
    center, axis, radius = circle.Center, circle.Axis, float(circle.Radius)
    walls = result.around(center, axis, radius)
    if not _complete(walls):
        return None
    start, end = min(wall.start for wall in walls), max(wall.end for wall in walls)
    if base is not None:
        before = base.around(center, axis, radius)
        # Such as a pad on a plate that repeats the hole of the plate.
        if _complete(before) and any(_touches(wall, start, end) for wall in before):
            return {}
    return {"diameter_mm": round(radius * 2, 9), **_extent(center, axis, start, end, result)}


def _extent(center: Any, axis: Any, start: float, end: float, result: _Cylinders) -> dict[str, Any]:
    through = not (
        result.is_closed(center + axis * start, axis * -1) or result.is_closed(center + axis * end, axis)
    )
    return {"through": True} if through else {"through": False, "depth_mm": round(end - start, 6)}


def _add(grouped: dict[tuple[Any, ...], dict[str, Any]], hole: dict[str, Any]) -> None:
    key = tuple(sorted((name, value) for name, value in hole.items()))
    grouped.setdefault(key, {**hole, "count": 0})["count"] += 1


def merged_holes(holes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """List equal holes once with their total, such as an original and its copies."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for hole in holes:
        key = tuple(sorted((name, value) for name, value in hole.items() if name != "count"))
        merged.setdefault(key, {**hole, "count": 0})["count"] += hole["count"]
    return list(merged.values())


PATTERNS = {
    f"PartDesign::{name}"
    for name in ("LinearPattern", "PolarPattern", "Mirrored", "Scaled", "MultiTransform")
}


def pattern_holes(feature: Any, copied: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The holes that a pattern adds to the solid, or None if that cannot be determined.

    ``copied`` are the holes of the features that it repeats. The original keeps its own record.
    """
    base_shape = getattr(getattr(feature, "BaseFeature", None), "Shape", None)
    if feature.Shape.isNull() or base_shape is None or base_shape.isNull():
        return None
    if not copied:
        return []
    result, base = _Cylinders(feature.Shape), _Cylinders(base_shape)
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    seen: set[tuple[Any, ...]] = set()
    for radius, center, axis, _bottom, _top, _angle in result.walls:
        original = next(
            (hole for hole in copied if abs(hole["diameter_mm"] / 2 - radius) <= TOLERANCE), None
        )
        if original is None:
            continue
        # One hole can have several walls. Name it by its line in space, in either direction.
        if next(value for value in (axis.x, axis.y, axis.z) if abs(value) > 1e-6) < 0:
            axis = axis * -1
        foot = center - axis * center.dot(axis)
        line = tuple(
            round(value, 4) + 0.0 for value in (foot.x, foot.y, foot.z, axis.x, axis.y, axis.z)
        )
        if (original["diameter_mm"], line) in seen:
            continue
        seen.add((original["diameter_mm"], line))
        before = base.around(foot, axis, radius)
        added = [
            wall for wall in result.around(foot, axis, radius)
            if not any(_touches(old, wall.start, wall.end) for old in before)
        ]
        if not _complete(added):
            continue
        hole = {name: value for name, value in original.items() if name != "count"}
        if hole.get("kind") == "simple":
            # Copies can end in another place than the original.
            hole.pop("depth_mm", None)
            hole.update(_extent(
                foot, axis, min(wall.start for wall in added), max(wall.end for wall in added), result
            ))
        _add(grouped, hole)
    return list(grouped.values())


def profile_holes(feature: Any) -> ProfileHoles | None:
    """Read the holes of a PartDesign pad or pocket, or None if its sketch cannot be read."""
    is_pocket = feature.TypeId == "PartDesign::Pocket"
    if not is_pocket and feature.TypeId != "PartDesign::Pad":
        return None
    profile = feature.Profile
    subelements: Any = ()
    if isinstance(profile, (tuple, list)):
        profile, subelements = (*profile, None, ())[:2]
    if getattr(profile, "TypeId", "") != "Sketcher::SketchObject" or any(subelements or ()):
        return None  # Only some lines, or a face of the solid.
    shape = feature.Shape
    wires = profile.Shape.Wires
    if shape.isNull() or not wires or len(wires) > MAX_WIRES:
        return None
    if not all(wire.isClosed() for wire in wires):
        return None
    circles = [_circle(wire) for wire in wires]
    found = ProfileHoles()
    if not any(circle is not None for circle in circles):
        # As before: every closed line of a pocket is one.
        found.pockets = len(wires) if is_pocket else 0
        return found
    around = _contained_in(wires)
    parents = set().union(*around) if around else set()
    base_shape = getattr(getattr(feature, "BaseFeature", None), "Shape", None)
    base = None if base_shape is None or base_shape.isNull() else _Cylinders(base_shape)
    result = _Cylinders(shape)
    hole_depth = 0 if is_pocket else 1  # A pocket removes the circle; a pad leaves it out.
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for index, circle in enumerate(circles):
        depth = len(around[index])
        if circle is None or depth != hole_depth or index in parents:
            if is_pocket and depth == 0:
                found.pockets += 1
            # The outline of a round plate is no question; rings and islands are.
            if circle is not None and (depth > hole_depth or (depth == hole_depth and index in parents)):
                found.ambiguous = True
            continue
        hole = _measured_hole(circle, result, base)
        if hole is None:
            if is_pocket:
                found.pockets += 1
            continue
        if not hole:
            continue
        _add(grouped, {**hole, "kind": "simple", "confidence": 0.9})
    found.holes = list(grouped.values())
    return found
