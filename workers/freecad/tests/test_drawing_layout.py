from __future__ import annotations

import sys
from itertools import combinations, pairwise
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))
from drawing_layout import (
    AREA,
    LABEL_PITCH,
    arrange,
    dimension_space,
    label_width,
    place_labels,
    scale_text,
    text_place,
)


def boxes(size, iso_size, layout):
    """The area of each view on the sheet: left, bottom, right, top."""
    width, height, depth = (value * layout.scale for value in size)
    iso = [value * layout.iso_scale for value in iso_size]
    return {
        name: (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        for name, (x, y), w, h in (
            ("front", layout.front, width, height),
            ("top", layout.top, width, depth),
            ("right", layout.right, depth, height),
            ("iso", layout.iso, *iso),
        )
    }


@pytest.mark.parametrize("third_angle", [True, False])
@pytest.mark.parametrize(
    "size",
    [(120, 80, 10), (50, 50, 50), (4, 3, 1), (3000, 1500, 20), (300, 20, 10), (60, 50, 40),
     (160, 40, 40), (0.5, 0.2, 0.1), (9000, 7000, 6000)],
)
@pytest.mark.parametrize("labels", [{}, {"front": ["6x ⌀5.5 through"] * 8, "right": ["⌀8"]}])
@pytest.mark.parametrize("rows", [None, {"front": (4, 3), "top": (2, 2), "right": (3, 1)}])
def test_views_stay_on_the_sheet_and_apart(size, third_angle, labels, rows) -> None:
    iso_size = (0.75 * (size[0] + size[2]), 0.6 * sum(size))
    layout = arrange(size, iso_size, labels, third_angle, rows)
    placed = boxes(size, iso_size, layout)
    # Every view with its dimensions, which nothing else may cover.
    for name, (below, before) in (rows or {}).items():
        left, bottom, right, top = placed[name]
        outer = dimension_space(below)
        placed[name] = (
            left - dimension_space(before),
            bottom - (0 if name == "top" and third_angle else outer),
            right,
            top + (outer if name == "top" and third_angle else 0),
        )
    for name, box in placed.items():
        assert box[0] >= AREA[0] - 1e-6 and box[1] >= AREA[1] - 1e-6, name
        assert box[2] <= AREA[2] + 1e-6 and box[3] <= AREA[3] + 1e-6, name
    for (first, a), (second, b) in combinations(placed.items(), 2):
        assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (first, second)
    # Projected views are in line with the front view, on the side that the projection asks for.
    assert layout.top[0] == layout.front[0] and layout.right[1] == layout.front[1]
    assert (layout.top[1] > layout.front[1]) == third_angle
    assert (layout.right[0] > layout.front[0]) == third_angle


def test_largest_standard_scale_is_used() -> None:
    assert arrange((120, 80, 10), (90, 70), {}, True).scale == 1
    assert arrange((12, 8, 1), (9, 7), {}, True).scale == 10
    assert [scale_text(value) for value in (10, 1, 0.5, 0.001)] == [
        "10 : 1", "1 : 1", "1 : 2", "1 : 1000"
    ]


def test_part_that_does_not_fit_is_refused() -> None:
    with pytest.raises(ValueError, match="do not fit"):
        arrange((1e6, 1e6, 1e6), (1e6, 1e6), {}, True)


def test_labels_do_not_overlap_and_keep_the_order_of_their_holes() -> None:
    groups = [(f"⌀{size}", [(0.0, size * 2.0, 1.0)]) for size in range(1, 6)]
    labels = place_labels(groups, 50)
    heights = [label.y for label in labels]
    assert heights == sorted(heights)
    assert all(b - a >= LABEL_PITCH - 1e-9 for a, b in pairwise(heights))
    assert all(label.x - label_width("⌀1") / 2 >= 50 for label in labels)
    assert place_labels([], 50) == []


def test_long_label_starts_apart_from_the_others() -> None:
    # Its text is turned with its line, so its middle is not where it is closest to the next one.
    labels = place_labels(
        [("⌀100", [(0.0, 0.0, 50.0)]), ("6x ⌀8 through on ⌀80 circle", [(35.0, -20.0, 4.0)])], 50
    )
    text_x = 60.0
    starts = [
        y + (label.y - 4.5 - y) * (text_x - x) / (label.x - x)
        for label, (x, y) in zip(labels, [(0.0, 0.0), (35.0, -20.0)], strict=True)
    ]
    assert starts[0] - starts[1] >= LABEL_PITCH - 1e-6


def test_number_stands_in_the_middle_beside_a_short_line_or_off_another_line() -> None:
    assert text_place(-60, 60, "120") == 0
    assert text_place(-60, -55, "5") > -55 and text_place(60, 55, "5") < 55
    moved = text_place(-60, 60, "120", [0.0])
    assert abs(moved) > label_width("120") / 2 and abs(moved) < 30
    # No place is free: better in the middle than nowhere.
    assert text_place(-60, 60, "120", [float(x) for x in range(-60, 61, 5)]) == 0


def test_label_points_at_a_hole_with_a_free_line() -> None:
    # The rightmost small hole at y=0 has a large hole beside it; the one above is free.
    small = [(-20.0, 0.0, 2.0), (-10.0, 15.0, 2.0)]
    labels = place_labels([("2x ⌀4", small), ("⌀16", [(10.0, 0.0, 8.0)])], 50)
    assert [label.hole for label in labels] == [1, 0]


def test_line_passes_beside_a_hole_that_is_in_the_way() -> None:
    # A bolt circle around a bore, with one of its holes at the height of the center.
    circle = [(20.0, 0.0, 2.75), (10.0, 17.3, 2.75), (10.0, -17.3, 2.75), (-20.0, 0.0, 2.75)]
    labels = place_labels([("⌀16", [(0.0, 0.0, 8.0)]), ("4x ⌀5.5", circle)], 60)
    end_x = 60 + 10 + label_width("⌀16") / 2
    level = labels[0].y - 4.5
    distance = abs(level * 20 / end_x) / (1 + (level / end_x) ** 2) ** 0.5
    assert distance > 2.75
