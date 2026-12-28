"""Which shape the opening of a pocket has: a rectangle, a slot, or something else.

All values are in mm in the plane of the opening. This module does not need FreeCAD.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

Point = tuple[float, float]
Line = tuple[Point, Point]
Arc = tuple[Point, float, float]  # Center, radius and length.
TOLERANCE = 1e-4


@dataclass(frozen=True)
class Rectangle:
    """Its sides are parallel to the view, and its corners can be round."""

    left: float
    bottom: float
    right: float
    top: float
    radius: float = 0.0

    @property
    def size(self) -> tuple[float, float]:
        return self.right - self.left, self.top - self.bottom


@dataclass(frozen=True)
class Slot:
    """Two half circles with straight sides, in any direction."""

    start: Point
    end: Point
    radius: float

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end) + 2 * self.radius


def _same(first: float, second: float) -> bool:
    return abs(first - second) < TOLERANCE


def _near(first: Point, second: Point) -> bool:
    return math.dist(first, second) < TOLERANCE


def _centers(arcs: Sequence[Arc]) -> list[Point]:
    found: list[Point] = []
    for center, _radius, _length in arcs:
        if not any(_near(center, other) for other in found):
            found.append(center)
    return sorted((round(x, 6) + 0.0, round(y, 6) + 0.0) for x, y in found)


def _slot(lines: Sequence[Line], arcs: Sequence[Arc]) -> Slot | None:
    centers = _centers(arcs)
    if len(centers) != 2:
        return None
    start, end = centers
    radius, distance = arcs[0][1], math.dist(start, end)
    across = ((end[1] - start[1]) / distance, (start[0] - end[0]) / distance)
    for line in lines:
        for x, y in line:
            offset = (x - start[0]) * across[0] + (y - start[1]) * across[1]
            if not _same(abs(offset), radius):
                return None
    complete = (
        abs(sum(math.dist(*line) for line in lines) - 2 * distance) < 1e-3
        and abs(sum(length for _center, _radius, length in arcs) - 2 * math.pi * radius) < 1e-3
    )
    return Slot(start, end, radius) if complete else None


def _rectangle(lines: Sequence[Line], arcs: Sequence[Arc]) -> Rectangle | None:
    upright = {start[0] for start, end in lines if _same(start[0], end[0])}
    level = {start[1] for start, end in lines if _same(start[1], end[1])}
    if not upright or not level or any(
        not _same(start[0], end[0]) and not _same(start[1], end[1]) for start, end in lines
    ):
        return None
    left, right, bottom, top = min(upright), max(upright), min(level), max(level)
    if any(not _same(x, left) and not _same(x, right) for x in upright) or any(
        not _same(y, bottom) and not _same(y, top) for y in level
    ):
        return None
    radius = arcs[0][1] if arcs else 0.0
    corners = _centers(arcs)
    if arcs and (
        len(corners) != 4
        or any(
            not (_same(x, left + radius) or _same(x, right - radius))
            or not (_same(y, bottom + radius) or _same(y, top - radius))
            for x, y in corners
        )
    ):
        return None
    around = sum(math.dist(*line) for line in lines) + sum(length for *_rest, length in arcs)
    expected = 2 * (right - left + top - bottom) + (2 * math.pi - 8) * radius
    if abs(around - expected) > 1e-3 or right - left < TOLERANCE or top - bottom < TOLERANCE:
        return None
    return Rectangle(left, bottom, right, top, radius)


def classify(lines: Sequence[Line], arcs: Sequence[Arc]) -> Rectangle | Slot | None:
    """The shape of a closed outline, or None if it has no simple name."""
    if not lines or any(not _same(radius, arcs[0][1]) for _center, radius, _length in arcs):
        return None
    return (_slot(lines, arcs) if arcs else None) or _rectangle(lines, arcs)


def is_round(lines: Sequence[Line], arcs: Sequence[Arc]) -> bool:
    """A circle, which can consist of several arcs. It has the label of its hole."""
    return not lines and len(_centers(arcs)) == 1


def free_place(
    area: tuple[float, float, float, float],
    size: tuple[float, float],
    taken: Sequence[tuple[float, float, float, float]],
) -> Point | None:
    """The middle of a text of this size in an area, away from what is there already.

    Areas are left, bottom, right and top. Try from the bottom up, first in the middle.
    """
    left, bottom, right, top = area
    half_width, half_height = size[0] / 2, size[1] / 2
    if right - left < size[0] or top - bottom < size[1]:
        return None
    lowest, highest = bottom + half_height, top - half_height
    nearest, farthest = left + half_width, right - half_width
    middle = (nearest + farthest) / 2
    for row in range(21):
        y = lowest + (highest - lowest) * row / 20
        for column in range(11):
            for x in (
                middle + (farthest - middle) * column / 10,
                middle - (middle - nearest) * column / 10,
            ):
                if all(
                    x + half_width <= other[0] or x - half_width >= other[2]
                    or y + half_height <= other[1] or y - half_height >= other[3]
                    for other in taken
                ):
                    return x, y
    return None
