"""Where the views, dimensions and labels of an automatic drawing go on the sheet.

All positions are in mm on an ISO A3 landscape sheet, from its lower left corner. This module does
not need FreeCAD.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

# Inside the frame and above the title block.
AREA = (24.0, 68.0, 406.0, 280.0)
SCALES = (
    100.0, 50.0, 20.0, 10.0, 5.0, 2.0, 1.0,
    1 / 2, 1 / 5, 1 / 10, 1 / 20, 1 / 50, 1 / 100, 1 / 200, 1 / 500, 1 / 1000,
)  # ISO 5455
DIMENSION_OFFSET = 11.0  # From a view to its first dimension.
DIMENSION_PITCH = 9.0  # To the next one.
NUMBER_SPACE = 8.0
VIEW_GAP = 16.0
LABEL_GAP = 10.0
LABEL_PITCH = 10.0
TEXT_ABOVE_LINE = 4.5
CHARACTER_WIDTH = 3.3  # The numbers are 5 mm high.
MIN_ISO_SIZE = 35.0


@dataclass(frozen=True)
class Layout:
    scale: float
    front: tuple[float, float]
    top: tuple[float, float]
    right: tuple[float, float]
    iso: tuple[float, float]
    iso_scale: float


def label_width(text: str) -> float:
    return len(text) * CHARACTER_WIDTH


def dimension_offset(row: int) -> float:
    """How far from its view a dimension is. The first row is 0."""
    return DIMENSION_OFFSET + DIMENSION_PITCH * row


def dimension_space(rows: int) -> float:
    return dimension_offset(rows - 1) + NUMBER_SPACE if rows else 0.0


def text_place(start: float, end: float, text: str, crossing: Sequence[float] = ()) -> float:
    """Where the number goes along its dimension line: in the middle, or beside a short line.

    ``crossing`` are the places where lines of other dimensions pass. Keep the number off them.
    """
    length, half = abs(end - start), label_width(text) / 2
    if length >= 2 * half + 6:
        middle = (start + end) / 2
        room = length / 2 - half - 3
        for step in range(21):
            for move in (step * room / 20, -step * room / 20):
                if all(abs(place - middle - move) > half + 1 for place in crossing):
                    return middle + move
        return middle
    return end + (1 if end >= start else -1) * (label_width(text) / 2 + 6)


def scale_text(scale: float) -> str:
    return f"{round(scale)} : 1" if scale >= 1 else f"1 : {round(1 / scale)}"


def _iso_fit(
    cells: Sequence[tuple[float, float, float, float]], size: tuple[float, float], scale: float
) -> tuple[float, tuple[float, float]] | None:
    """The largest scale, up to that of the views, at which the 3D view fits in a free area."""
    best = None
    for left, bottom, right, top in cells:
        for candidate in SCALES:
            if candidate > scale or (best is not None and candidate <= best[0]):
                continue
            if size[0] * candidate <= right - left and size[1] * candidate <= top - bottom:
                best = (candidate, ((left + right) / 2, (bottom + top) / 2))
                break
    return best


def arrange(
    size: tuple[float, float, float],
    iso_size: tuple[float, float],
    labels: dict[str, Sequence[str]],
    third_angle: bool,
    rows: dict[str, tuple[int, int]] | None = None,
) -> Layout:
    """Place the views at the largest standard scale that fits.

    ``size`` is the width, height and depth of the part as the front view shows it, and ``labels``
    has the hole labels of each view, which go to its right. ``rows`` has how many dimensions each
    view has below it (the top view: on its outer side) and to its left.
    """
    rows = rows or {"front": (1, 1), "right": (1, 0)}
    width, height, depth = size
    left, bottom, right_edge, top_edge = AREA

    def beside(view: str) -> float:
        texts = labels.get(view, ())
        # The number of a short dimension can stand beside the view.
        return LABEL_GAP + max(map(label_width, texts)) if texts else 12.0

    def below(view: str) -> float:
        return dimension_space(rows.get(view, (0, 0))[0])

    def before(view: str) -> float:
        # The line of a diameter goes on a little on the other side of its circle.
        return dimension_space(rows.get(view, (0, 0))[1]) or (8.0 if labels.get(view) else 0.0)

    def tall(view: str, extent: float) -> float:
        """Many labels can need more height than their view."""
        return max(extent, LABEL_PITCH * len(labels.get(view, ())))

    # A wide 3D view is still useful if it is small, but not a speck.
    for scale in SCALES:
        w, h, d = width * scale, height * scale, depth * scale
        front_row = max(tall("front", h), tall("right", h))
        top_row = tall("top", d)
        middle = max(beside("front"), beside("top"))
        if third_angle:
            front_x = left + max(before("front"), before("top")) + w / 2
            front_right = front_x + w / 2 + middle
            right_x = front_right + VIEW_GAP + before("right") + d / 2
            used_right = right_x + d / 2 + beside("right")
            front_y = bottom + max(below("front"), below("right")) + front_row / 2
            front_top = front_y + front_row / 2
            top_y = front_top + VIEW_GAP + top_row / 2
            used_top = top_y + top_row / 2 + below("top")
            cells = [
                (front_right + VIEW_GAP, front_top + VIEW_GAP, right_edge, top_edge),
                (left, used_top + VIEW_GAP, right_edge, top_edge),
                (used_right + VIEW_GAP, bottom, right_edge, top_edge),
            ]
        else:
            right_x = left + before("right") + d / 2
            front_x = (
                right_x + d / 2 + beside("right") + VIEW_GAP
                + max(before("front"), before("top")) + w / 2
            )
            used_right = front_x + w / 2 + middle
            top_y = bottom + below("top") + top_row / 2
            top_top = top_y + top_row / 2
            front_y = (
                top_top + VIEW_GAP + max(below("front"), below("right")) + front_row / 2
            )
            used_top = front_y + front_row / 2
            cells = [
                (used_right + VIEW_GAP, bottom, right_edge, top_edge),
                (left, used_top + VIEW_GAP, right_edge, top_edge),
            ]
        if used_right > right_edge or used_top > top_edge:
            continue
        iso = _iso_fit(cells, iso_size, scale)
        if iso is None:
            continue
        largest = max(iso_size)
        if largest * iso[0] < min(MIN_ISO_SIZE, largest * scale) - 1e-9:
            continue
        return Layout(
            scale, (front_x, front_y), (front_x, top_y), (right_x, front_y), iso[1], iso[0]
        )
    raise ValueError("The part and its dimensions do not fit on an A3 sheet")


@dataclass(frozen=True)
class Label:
    """A hole label: which hole of the group its line points at, and where its text goes."""

    hole: int
    x: float
    y: float


def _distance_to_line(
    point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]
) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = dx * dx + dy * dy
    along = 0.0 if not length else max(
        0.0, min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length)
    )
    x, y = start[0] + along * dx - point[0], start[1] + along * dy - point[1]
    return (x * x + y * y) ** 0.5


def place_labels(
    groups: Sequence[tuple[str, Sequence[tuple[float, float, float]]]], half_width: float
) -> list[Label]:
    """Stack the labels to the right of a view, with as few lines across other holes as possible.

    Each group has its text and its circles (x, y, radius), in mm on the sheet from the center of
    the view.
    """
    if not groups:
        return []
    circles = [circle for _text, group in groups for circle in group]
    text_x = half_width + LABEL_GAP

    def height(circle: tuple[float, float, float], level: float, x: float) -> float:
        """How high the line of a circle is at ``x``, if it is at ``level`` where its text starts."""
        return circle[1] + (level - circle[1]) * (x - circle[0]) / (text_x - circle[0])

    def crossings(circle: tuple[float, float, float], level: float, text: str) -> int:
        x, y, radius = circle
        end_x = text_x + label_width(text)  # The line goes on below the text.
        end_y = height(circle, level, end_x)
        return sum(
            1
            for other in circles
            # Leave out circles around the same center, such as a counterbore.
            if (other[0] - x) ** 2 + (other[1] - y) ** 2 > max(1e-6, other[2] - radius) ** 2
            and _distance_to_line(other[:2], (x, y), (end_x, end_y)) < other[2] + 0.5
        )

    chosen = []
    for index, (text, group) in enumerate(groups):
        hole = min(
            range(len(group)),
            key=lambda number, group=group, text=text: (
                crossings(group[number], group[number][1], text), -group[number][0], -group[number][1]
            ),
        )
        chosen.append((group[hole][1], -group[hole][2], index, hole))
    # From top to bottom in the order of the holes, so that the lines do not cross each other.
    order = sorted(chosen, reverse=True)
    levels: list[float] = []
    for y, *_rest in order:
        levels.append(min(y, levels[-1] - LABEL_PITCH) if levels else y)
    # Move the stack back when it was pushed down.
    shift = sum(entry[0] - level for entry, level in zip(order, levels, strict=True)) / len(levels)
    levels = [level + shift for level in levels]

    def crossed(move: float) -> int:
        return sum(
            crossings(groups[index][1][hole], level + move, groups[index][0])
            for (_y, _radius, index, hole), level in zip(order, levels, strict=True)
        )

    # Slanted lines can pass beside the holes in between.
    moves = sorted((step * 3.0 for step in range(-12, 13)), key=lambda move: (abs(move), move))
    move = min(moves, key=lambda value: (crossed(value), abs(value)))
    result = {}
    for (_y, _radius, index, hole), level in zip(order, levels, strict=True):
        x = text_x + label_width(groups[index][0]) / 2
        # The text is turned with its line. Its start is where the labels are closest together.
        middle = height(groups[index][1][hole], level + move, x)
        result[index] = Label(hole, x, middle + TEXT_ABOVE_LINE)
    return [result[index] for index in range(len(groups))]
