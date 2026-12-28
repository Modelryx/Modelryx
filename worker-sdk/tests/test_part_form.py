from __future__ import annotations

import json
import math

import pytest
from modelryx_worker_sdk.part_form import FormError, form_values, read_form, volume

PLATE = {"shape": "plate", "sizes": {"width": 120, "depth": 80, "thickness": 10}}
BRACKET = {"shape": "l_bracket", "sizes": {"width": 50, "height": 40, "depth": 30, "thickness": 5}}


def problems(form: object) -> str:
    with pytest.raises(FormError) as error:
        read_form(form)
    return "\n".join(error.value.problems)


def hole(*positions, **values):
    return {"diameter": 6, "positions": [list(position) for position in positions], **values}


def test_defaults_names_and_faces() -> None:
    form = read_form({
        **PLATE,
        "holes": [hole((10, 10), name="mounting holes"), hole((30, 10)), hole((50, 10)),
                  {"thread": "m6", "positions": [[70, 10]], "name": "tap 2"}],
        "pockets": [{"width": 30, "height": 20, "depth": 3}],
    })
    assert [item.name for item in form.holes] == ["MountingHoles", "Hole", "Hole2", "Tap2Hole"]
    assert {item.face for item in form.holes} == {"top"}
    assert form.holes[3].thread == "M6" and form.holes[3].diameter == 6
    assert form.pockets[0].center == (60, 40)  # The middle of the face.
    assert read_form(BRACKET).faces["wall"].behind == 5


def test_volumes() -> None:
    assert volume(read_form(PLATE), {}) == 96_000
    assert volume(read_form(BRACKET), {}) == (50 * 5 + 35 * 5) * 30
    channel = {"shape": "u_channel", "sizes": {"width": 60, "height": 40, "depth": 100, "thickness": 4}}
    assert volume(read_form(channel), {}) == 52_800
    disc = read_form({"shape": "disc", "sizes": {"diameter": 100, "thickness": 10}, "holes": [
        {"diameter": 10, "depth": 4, "bolt_circle": {"diameter": 60, "count": 4}},
    ]})
    assert volume(disc, {}) == pytest.approx(math.pi * (2500 * 10 - 4 * 25 * 4))
    rounded = read_form({**PLATE, "corner_radius": 10})
    assert volume(rounded, {}) == pytest.approx((9600 - (4 - math.pi) * 100) * 10)


def test_hole_in_a_pocket_removes_only_what_is_left() -> None:
    form = read_form({
        **PLATE, "pockets": [{"width": 60, "height": 40, "depth": 4}],
        "holes": [hole((60, 40)), hole((40, 40), depth=7)],
    })
    assert volume(form, {}) == pytest.approx(96_000 - 9_600 - 9 * math.pi * (6 + 3))
    # Holes from two sides can meet inside, so their volume is not known.
    two_sides = read_form({**PLATE, "holes": [hole((60, 40)), hole((60, 5), face="front", depth=5)]})
    assert volume(two_sides, {}) is None


def test_bolt_circle_positions() -> None:
    form = read_form({"shape": "disc", "sizes": {"diameter": 100, "thickness": 10}, "holes": [
        {"diameter": 8, "bolt_circle": {"diameter": 60, "count": 4, "start_angle": 45}},
    ]})
    [item] = form.holes
    assert len(item.positions) == 4
    assert item.positions[0] == (pytest.approx(30 * math.sqrt(0.5)), pytest.approx(30 * math.sqrt(0.5)))


@pytest.mark.parametrize(
    ("form", "reason"),
    [
        ([], "The form must be an object"),
        ({"shape": "gear", "sizes": {}}, "The shape must be one of plate, block"),
        ({"shape": "plate", "sizes": {"width": 100, "depth": 50}}, "The thickness is missing"),
        ({"shape": "plate", "sizes": {"width": "100", "depth": 50, "thickness": 5}}, "The width must be a number"),
        ({"shape": "plate", "sizes": {"width": -1, "depth": 50, "thickness": 5}}, "The width must be between"),
        ({"shape": "plate", "sizes": {"width": float("nan"), "depth": 50, "thickness": 5}}, "must be a number"),
        ({"shape": "plate", "sizes": {"width": True, "depth": 50, "thickness": 5}}, "must be a number"),
        ({**PLATE, "code": "import os"}, "unknown fields: code"),
        ({**PLATE, "corner_radius": 40}, "corner radius must be less than half"),
        ({**BRACKET, "corner_radius": 2}, "Only a plate or block"),
        ({**BRACKET, "sizes": {**BRACKET["sizes"], "thickness": 40}}, "no room between the walls"),
        ({**PLATE, "material": "Steel; rm"}, "The material must be a name"),
        ({**PLATE, "holes": [hole((2, 40))]}, "Hole at (2, 40) is not completely on the top face"),
        ({**PLATE, "holes": [hole((60, 40), face="wall")]}, "this shape has the faces top, front, right"),
        ({**PLATE, "holes": [hole((60, 40), depth=10)]}, "leave out the depth to go through"),
        ({**PLATE, "holes": [hole((60, 40), (64, 40))]}, "Hole 1 and Hole 2 overlap"),
        ({**PLATE, "holes": [hole((60, 40), thread="M6")]}, "a thread or a diameter, not both"),
        ({**PLATE, "holes": [{"thread": "M7", "positions": [[60, 40]]}]}, "the thread must be one of M2"),
        ({**PLATE, "holes": [{"diameter": 5}]}, "either positions or a bolt_circle"),
        ({**PLATE, "holes": [hole()]}, "between 1 and 200 positions"),
        ({**PLATE, "holes": [hole((60, 40, 1))]}, "must have two numbers"),
        ({**PLATE, "holes": [hole((60, 40), counterbore={"diameter": 5, "depth": 3})]}, "must be wider"),
        ({**PLATE, "holes": [hole((60, 40), counterbore={"diameter": 9, "depth": 10})]}, "as deep as the hole"),
        ({**PLATE, "holes": [hole((x, 40))for x in range(31)]}, "at most 30 holes"),
        ({**PLATE, "slots": [{"width": 10, "length": 10}]}, "longer than it is wide"),
        ({**PLATE, "slots": [{"width": 10, "length": 90, "angle": 90}]}, "Slot is not completely on"),
        ({**PLATE, "pockets": [{"width": 30, "height": 20, "corner_radius": 10}]}, "corner radius of Pocket"),
        ({**PLATE, "pockets": [{"width": 30, "height": 20}], "holes": [hole((60, 40))]}, "which goes through"),
        ({**PLATE, "pockets": [{"width": 30, "height": 20, "depth": 4}], "holes": [hole((75, 40))]},
         "Hole cuts the edge of Pocket"),
        ({**PLATE, "pockets": [{"width": 30, "height": 20, "depth": 4}], "holes": [hole((60, 40), depth=3)]},
         "not deeper than Pocket"),
        ({**PLATE, "slots": [{"width": 6, "length": 30}], "holes": [hole((66, 40))]}, "Hole and Slot overlap"),
        # A rounded corner has less room, on the top and on the sides.
        ({**PLATE, "corner_radius": 20, "holes": [hole((6, 6))]}, "not completely on the top face"),
        ({**PLATE, "corner_radius": 20, "holes": [hole((21, 5), face="front", depth=5)]},
         "not completely on the front face"),
        # The corner next to the wall is no place for a hole.
        ({**BRACKET, "holes": [hole((6, 15))]}, "not completely on the base face"),
    ],
)
def test_what_is_wrong_is_said_in_words(form, reason) -> None:
    assert reason in problems(form)


def test_all_problems_are_reported_at_once() -> None:
    found = problems({**PLATE, "holes": [hole((0, 0)), hole((200, 40))], "material": None})
    assert found.count("not completely on") == 2


def test_hole_fits_beside_a_rounded_corner() -> None:
    form = {**PLATE, "corner_radius": 20, "holes": [hole((12, 12)), hole((24, 5), face="front", depth=5)]}
    assert len(read_form(form).holes) == 2
    # The middle of a face stays the middle of the part.
    assert read_form({**form, "slots": [{"face": "front", "width": 4, "length": 20}]}).slots[0].center == (60, 5)


def test_holes_on_another_face_do_not_overlap() -> None:
    form = read_form({**BRACKET, "holes": [hole((25, 15)), hole((25, 15), face="wall")]})
    assert len(form.holes) == 2
    crossed = {**PLATE, "slots": [
        {"width": 4, "length": 60, "center": [60, 40]},
        {"width": 4, "length": 60, "center": [60, 40], "angle": 90},
    ]}
    assert "overlap" in problems(crossed)


@pytest.mark.parametrize("form", [
    PLATE,
    {**PLATE, "corner_radius": 8, "material": "S235JR",
     "holes": [hole((15, 15), (105, 15), name="A long name for the first of the holes"),
               hole((15, 65), name="A long name for the first of the holes", depth=4),
               {"thread": "M5", "positions": [[60, 70]], "depth": 6}],
     "pockets": [{"width": 30, "height": 20, "depth": 3, "corner_radius": 2}],
     "slots": [{"width": 5, "length": 20, "angle": -30, "center": [95, 45]}]},
    {"shape": "disc", "sizes": {"diameter": 100, "thickness": 8},
     "holes": [{"diameter": 9, "counterbore": {"diameter": 15, "depth": 4},
                "bolt_circle": {"diameter": 70, "count": 6, "start_angle": 400 - 90}}]},
    {**BRACKET, "holes": [hole((25, 15)), hole((15, 20), face="wall")]},
])
def test_checked_values_are_the_same_form(form) -> None:
    checked = read_form(form)
    values = json.loads(json.dumps(form_values(checked)))
    assert read_form(values) == checked
    assert form_values(read_form(values)) == values
