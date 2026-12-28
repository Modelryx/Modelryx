from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))
from hole_positions import bolt_circle, from_first_hole, plan_positions, unique


def on_circle(count: int, radius: float, start_deg: float = 0, middle=(0.0, 0.0)):
    return [
        (
            middle[0] + radius * math.cos(math.radians(start_deg + index * 360 / count)),
            middle[1] + radius * math.sin(math.radians(start_deg + index * 360 / count)),
        )
        for index in range(count)
    ]


def values(positions, horizontal: bool):
    return [
        (position.prefix, round(position.value, 6))
        for position in positions if position.horizontal == horizontal
    ]


def test_corner_holes_are_measured_from_the_left_and_bottom_edge() -> None:
    corners = [(x, y) for x in (-48, 48) for y in (-28, 28)]
    positions = plan_positions([*corners, *corners], (60, 40), False)
    assert values(positions, True) == [("", 12), ("", 108)]
    assert values(positions, False) == [("", 12), ("", 68)]
    # From the hole that is closest to the dimension, so that its line crosses no other.
    assert all(position.end[1] == -28 for position in positions if position.horizontal)
    assert all(position.end[0] == -48 for position in positions if not position.horizontal)


def test_equal_steps_become_one_dimension() -> None:
    row = [(-135 + 30.0 * index, 0.0) for index in range(10)]
    assert values(plan_positions(row, (150, 100), False), True) == [("", 15), ("9x 30 = ", 270)]
    # Three holes are quicker to read one by one, and unequal steps have no short form.
    assert len(values(plan_positions(row[:3], (150, 100), False), True)) == 3
    uneven = [*row[:3], (row[3][0] + 0.01, 0.0)]
    assert len(values(plan_positions(uneven, (150, 100), False), True)) == 4


def test_too_many_positions_are_not_drawn() -> None:
    holes = [(float(index * index), 0.0) for index in range(9)]
    assert plan_positions(holes, (100, 100), False) is None
    assert plan_positions(holes[:8], (100, 100), False) is not None
    assert plan_positions([], (100, 100), False) == []


def test_round_part_is_measured_from_its_center() -> None:
    positions = plan_positions([(0, 0), (30, 0), (-30, 0), (0, 25)], (50, 50), True)
    assert values(positions, True) == [("", 60)]  # A mirrored pair.
    assert values(positions, False) == [("", 25)]
    assert next(item for item in positions if not item.horizontal).start is None


@pytest.mark.parametrize(
    ("holes", "middles", "round_part", "expected"),
    [
        (on_circle(6, 20), [(0, 0)], False, 40),
        (on_circle(6, 20, 30), [(0, 0)], False, 40),
        (on_circle(3, 20, 90), [(0, 0)], False, 40),
        (on_circle(5, 12.5, 90, (7, -3)), [(7, -3)], False, 25),
        # Nothing shows where the middle is.
        (on_circle(6, 20), [(1, 0)], False, None),
        # The first angle could not be seen on the sheet.
        (on_circle(6, 20, 10), [(0, 0)], False, None),
        # The corners of a square, except on a flange.
        (on_circle(4, 20, 45), [(0, 0)], False, None),
        (on_circle(4, 20, 45), [(0, 0)], True, 40),
        (on_circle(4, 20, 0), [(0, 0)], False, 40),
        # A hole is missing, not on the circle, or there are only two.
        (on_circle(6, 20)[:5], [(0, 0)], False, None),
        ([*on_circle(6, 20)[:5], (10, -17)], [(0, 0)], False, None),
        (on_circle(2, 20), [(0, 0)], True, None),
    ],
)
def test_bolt_circle(holes, middles, round_part, expected) -> None:
    found = bolt_circle(holes, middles, round_part)
    assert found == (None if expected is None else pytest.approx(expected))


def test_without_an_edge_holes_are_measured_from_the_first_one() -> None:
    positions = [
        item for item in plan_positions([(-40, 0), (10, 0), (40, 0)], (60, 20), False)
        if item.horizontal
    ]
    assert values(from_first_hole(positions), True) == [("", 50), ("", 80)]
    assert {item.start for item in from_first_hole(positions)} == {(-40, 0)}
    assert from_first_hole([]) == []


def test_unique_ignores_rounding() -> None:
    assert unique([(1.0, 2.0), (1.0 + 1e-9, 2.0), (1.0, 2.1)]) == [(1.0, 2.0), (1.0, 2.1)]
