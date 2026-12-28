"""Which dimensions say where the round holes and bosses of a view are.

Positions are in mm of the part, from the center of the view. This module does not need FreeCAD.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from pocket_outlines import Rectangle

Point = tuple[float, float]
TOLERANCE = 1e-4  # mm
MAX_PER_DIRECTION = 8
MIN_EQUAL_STEPS = 3


@dataclass(frozen=True)
class Position:
    """One dimension, from the edge or center that the view is measured from, or from a hole."""

    horizontal: bool
    start: Point | None  # None is the edge, or the center of a round part.
    end: Point
    value: float
    # Such as "9x 30 = " in front of the measured value.
    prefix: str = ""


def _same(first: float, second: float) -> bool:
    return abs(first - second) < TOLERANCE


def _near(first: Point, second: Point) -> bool:
    return _same(first[0], second[0]) and _same(first[1], second[1])


def unique(points: Sequence[Point]) -> list[Point]:
    """Every point once, such as that of a counterbore and its hole."""
    found: list[Point] = []
    for point in points:
        if not any(_near(point, other) for other in found):
            found.append(point)
    return found


def bolt_circle(holes: Sequence[Point], middles: Sequence[Point], round_part: bool) -> float | None:
    """The diameter of the circle on which equal holes are evenly spaced around a hole or boss.

    ``middles`` are the centers that have a hole or boss of their own, or the outline of a round
    part. Without one, a reader cannot tell where the middle of the circle is.
    """
    holes = unique(holes)
    count = len(holes)
    if count < 3:
        return None
    middle = (sum(x for x, _y in holes) / count, sum(y for _x, y in holes) / count)
    if not any(_near(middle, other) for other in middles):
        return None
    offsets = [(x - middle[0], y - middle[1]) for x, y in holes]
    radius = math.hypot(*offsets[0])
    if radius < TOLERANCE or any(not _same(math.hypot(*offset), radius) for offset in offsets):
        return None
    angles = sorted(math.atan2(y, x) for x, y in offsets)
    step = 2 * math.pi / count
    if any(abs(second - first - step) * radius > TOLERANCE * 4
           for first, second in pairwise(angles)):
        return None
    # The sheet shows the first angle only if the holes mirror at a center line.
    mirrored = any(
        all(any(_near(image, other) for other in offsets) for image in images)
        for images in ([(-x, y) for x, y in offsets], [(x, -y) for x, y in offsets])
    )
    if not mirrored:
        return None
    # Four holes at the corners of a square are measured along its sides, except on a flange.
    if count == 4 and not round_part and any(
        _same(offsets[0][0], x) and not _same(offsets[0][1], y) for x, y in offsets
    ):
        return None
    return radius * 2


def _number(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _along(points: Sequence[Point], axis: int, edge: float) -> list[Position]:
    """Dimensions from the edge of a part to each place in one direction that has a hole."""
    ends: dict[float, Point] = {}
    for point in points:
        value = next((key for key in ends if _same(key, point[axis])), point[axis])
        # The hole closest to the dimension, so that its line crosses few others.
        if value not in ends or point[1 - axis] < ends[value][1 - axis]:
            ends[value] = point
    places = sorted(ends)
    steps = [second - first for first, second in pairwise(places)]
    horizontal = axis == 0
    if len(steps) >= MIN_EQUAL_STEPS and all(abs(step - steps[0]) < TOLERANCE for step in steps):
        first, last = places[0], places[-1]
        return [
            Position(horizontal, None, ends[first], first - edge),
            Position(
                horizontal, ends[first], ends[last], last - first,
                f"{len(steps)}x {_number(steps[0])} = ",
            ),
        ]
    return [Position(horizontal, None, ends[place], place - edge) for place in places]


def _from_center(points: Sequence[Point], axis: int) -> list[Position]:
    """The same on a round part, which has no edge. Mirrored holes get one dimension."""
    ends: dict[float, Point] = {}
    for point in points:
        value = next((key for key in ends if _same(key, point[axis])), point[axis])
        if value not in ends or point[1 - axis] < ends[value][1 - axis]:
            ends[value] = point
    found = []
    for place in sorted(ends, key=abs):
        if _same(place, 0):
            continue
        mirrored = next((other for other in ends if _same(other, -place)), None)
        if mirrored is None:
            found.append(Position(axis == 0, None, ends[place], abs(place)))
        elif place > 0:
            found.append(Position(axis == 0, ends[mirrored], ends[place], place * 2))
    return found


def _pockets(
    rectangles: Sequence[Rectangle], axis: int, edge: float, round_part: bool
) -> list[Position]:
    """Where rectangular pockets begin in one direction, and how large they are."""
    horizontal = axis == 0
    found: list[Position] = []
    sizes: dict[tuple[float, float], list[Rectangle]] = {}
    for rectangle in rectangles:
        size = rectangle.size
        key = next((key for key in sizes if _near(key, size)), size)
        sizes.setdefault(key, []).append(rectangle)

    def walls(rectangle: Rectangle) -> tuple[Point, Point]:
        """The ends of the straight walls that are closest to the dimension."""
        inner = (rectangle.left + rectangle.radius, rectangle.bottom + rectangle.radius)
        if horizontal:
            return (rectangle.left, inner[1]), (rectangle.right, inner[1])
        return (inner[0], rectangle.bottom), (inner[0], rectangle.top)

    for equal in sizes.values():
        for rectangle in equal:
            first, last = walls(rectangle)
            centered = round_part and _same(first[axis], -last[axis])
            if not centered:
                start = first[axis] - (0.0 if round_part else edge)
                if abs(start) > TOLERANCE:
                    found.append(Position(horizontal, None, first, abs(start)))
        first, last = walls(min(equal, key=lambda item: (item.bottom, item.left)))
        count = f"{len(equal)}x " if len(equal) > 1 else ""
        found.append(Position(horizontal, first, last, last[axis] - first[axis], count))
    return found


def _without_repeats(positions: Sequence[Position]) -> list[Position]:
    """A pocket and a hole can be at the same distance from the edge."""
    found: list[Position] = []
    for position in positions:
        if position.start is None and any(
            other.start is None and other.horizontal == position.horizontal
            and _same(other.end[0 if position.horizontal else 1],
                      position.end[0 if position.horizontal else 1])
            for other in found
        ):
            continue
        found.append(position)
    return found


def plan_positions(
    points: Sequence[Point],
    half_size: Point,
    round_part: bool,
    rectangles: Sequence[Rectangle] = (),
) -> list[Position] | None:
    """The dimensions of a view, the shortest first, or None if they are too many to read."""
    points = unique(points)
    found = []
    for axis in (0, 1):
        dimensions = (
            _from_center(points, axis) if round_part else _along(points, axis, -half_size[axis])
        )
        dimensions = _without_repeats([
            *dimensions, *_pockets(rectangles, axis, -half_size[axis], round_part),
        ])
        if len(dimensions) > MAX_PER_DIRECTION:
            return None
        found.extend(dimensions)
    return found


def from_first_hole(positions: Sequence[Position]) -> list[Position]:
    """The same positions in one direction, without the edge: from the first hole to the others."""
    from_edge = [position for position in positions if position.start is None]
    if not from_edge:
        return list(positions)
    first = min(from_edge, key=lambda position: position.value)
    return [
        position if position.start is not None
        else replace(position, start=first.end, value=position.value - first.value)
        for position in positions if position is not first
    ]
