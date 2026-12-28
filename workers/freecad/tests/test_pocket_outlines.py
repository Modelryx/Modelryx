from __future__ import annotations

import math
import sys
from itertools import pairwise
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))
from hole_positions import plan_positions
from pocket_outlines import Rectangle, Slot, classify, free_place, is_round


def rectangle(left, bottom, right, top, radius=0.0):
    """The lines and arcs of a rectangle with round corners."""
    r = radius
    lines = [
        ((left + r, bottom), (right - r, bottom)), ((right, bottom + r), (right, top - r)),
        ((right - r, top), (left + r, top)), ((left, top - r), (left, bottom + r)),
    ]
    arcs = [
        ((x, y), r, math.pi * r / 2)
        for x in (left + r, right - r) for y in (bottom + r, top - r)
    ] if r else []
    return lines, arcs


def slot(start, end, radius):
    angle = math.atan2(end[1] - start[1], end[0] - start[0]) + math.pi / 2
    side = (radius * math.cos(angle), radius * math.sin(angle))
    lines = [
        ((start[0] + sign * side[0], start[1] + sign * side[1]),
         (end[0] + sign * side[0], end[1] + sign * side[1]))
        for sign in (1, -1)
    ]
    # FreeCAD can split a half circle at its seam.
    return lines, [
        (start, radius, math.pi * radius),
        (end, radius, math.pi * radius / 2), (end, radius, math.pi * radius / 2),
    ]


def test_rectangles_with_and_without_round_corners() -> None:
    assert classify(*rectangle(-10, -5, 20, 15)) == Rectangle(-10, -5, 20, 15)
    assert classify(*rectangle(-10, -5, 20, 15, 4)) == Rectangle(-10, -5, 20, 15, 4)
    assert classify(*rectangle(-10, -5, 20, 15)).size == (30, 20)
    # A side in two pieces is still one side.
    lines, arcs = rectangle(0, 0, 10, 10)
    split = [((0, 0), (4, 0)), ((4, 0), (10, 0)), *lines[1:]]
    assert classify(split, arcs) == Rectangle(0, 0, 10, 10)


@pytest.mark.parametrize("end", [(20, 0), (0, 30), (15, 10)])
def test_slots_in_any_direction(end) -> None:
    found = classify(*slot((0, 0), end, 4))
    assert isinstance(found, Slot) and found.radius == 4
    assert found.length == pytest.approx(math.hypot(*end) + 8)
    assert {found.start, found.end} == {(0, 0), end}


def test_other_shapes_have_no_name() -> None:
    lines, arcs = rectangle(0, 0, 30, 20, 4)
    assert classify(lines, arcs[:3]) is None  # One corner is sharp.
    assert classify(lines, [*arcs[:3], (arcs[3][0], 3.0, arcs[3][2])]) is None
    assert classify(rectangle(0, 0, 30, 20)[0][:3], []) is None
    hexagon = [(math.cos(i * math.pi / 3), math.sin(i * math.pi / 3)) for i in range(7)]
    assert classify(list(pairwise(hexagon)), []) is None
    step = [(0, 0), (10, 0), (10, 5), (5, 5), (5, 10), (0, 10), (0, 0)]
    assert classify(list(pairwise(step)), []) is None
    turned = [(0, 0), (3, 1), (2, 4), (-1, 3), (0, 0)]
    assert classify(list(pairwise(turned)), []) is None
    assert classify([], [((0, 0), 5.0, 10 * math.pi)]) is None


def test_circles_belong_to_holes() -> None:
    assert is_round([], [((0, 0), 5.0, 5 * math.pi), ((0, 0), 5.0, 5 * math.pi)])
    assert not is_round(*slot((0, 0), (10, 0), 3))


def values(positions, horizontal):
    return sorted(
        (position.prefix, round(position.value, 6), position.start is None)
        for position in positions if position.horizontal == horizontal
    )


def test_pocket_gets_its_place_and_its_size() -> None:
    pocket = Rectangle(-50, -30, 10, 20, 5)
    positions = plan_positions([], (60, 40), False, [pocket])
    assert values(positions, True) == [("", 10, True), ("", 60, False)]
    assert values(positions, False) == [("", 10, True), ("", 50, False)]
    # From points that exist: the ends of the straight sides, not the corners.
    assert all(
        position.end in {(-50, -25), (10, -25), (-45, -30), (-45, 20)} for position in positions
    )


def test_equal_pockets_share_their_size_and_nothing_is_said_twice() -> None:
    pockets = [Rectangle(-50, -30, -20, -10), Rectangle(0, -30, 30, -10)]
    positions = plan_positions([(-50, 30)], (60, 40), False, pockets)
    # The hole and the first pocket are 10 mm from the left edge.
    assert values(positions, True) == [("", 10, True), ("", 60, True), ("2x ", 30, False)]
    assert values(positions, False) == [("", 10, True), ("", 70, True), ("2x ", 20, False)]


def test_centered_pocket_of_a_round_part_needs_no_position() -> None:
    positions = plan_positions([], (50, 50), True, [Rectangle(-20, -10, 20, 15)])
    assert values(positions, True) == [("", 40, False)]
    assert values(positions, False) == [("", 10, True), ("", 25, False)]


def test_text_avoids_what_is_in_the_pocket() -> None:
    area = (0.0, 0.0, 40.0, 30.0)
    assert free_place(area, (10, 5), []) == (20, 2.5)
    x, y = free_place(area, (10, 5), [(0, 0, 40, 10)])
    assert (x, y) == (20, pytest.approx(12.5, abs=1.3)) and y - 2.5 >= 10
    beside, _y = free_place(area, (10, 5), [(15, 0, 25, 30)])
    assert beside <= 10 or beside >= 30
    assert free_place(area, (50, 5), []) is None
    assert free_place(area, (10, 5), [area]) is None
