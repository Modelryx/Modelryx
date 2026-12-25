"""Ask Modelryx opens the views of a CAD file and says what is in them."""

import pytest
from auth_helpers import AUTH  # noqa: F401 - conftest makes the user of modules that have it
from modelryx.assistant.cad_views import (
    CURRENT,
    asks_for_views,
    find_view,
    split_view,
    view_to_open,
)
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.tools import DrawingArguments, EngineeringToolRegistry
from modelryx.assistant.view_requests import ViewRequest, parse_view_request
from modelryx.assistant.view_tool import SetViewArguments, as_arguments
from modelryx.core.auth import principal_for_user
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.services.model_annotations import AnnotationQuery
from test_drawing_questions import DRAWINGS, _owner
from test_model_annotations import Model, _view

VIEWS = [
    {"stable_id": "v1", "name": "MBD_A", "direction": [0, 0, 1], "up": "y",
     "annotations": ["d1", "p1", "a", "n"]},
    {"stable_id": "v2", "name": "Bore & seat", "direction": [1, 0, 0], "up": "-z",
     "annotations": ["f1"], "section": {"axis": "x", "position_mm": 0, "removed": "above"}},
    {"stable_id": "v3", "name": "Datums from below", "direction": [0, 0, -1], "up": "y",
     "annotations": ["a"]},
]  # fmt: skip


# ------------------------------------------------------------------ in sentences


@pytest.mark.parametrize(
    "message, name",
    [
        ("Show view MBD_B", "mbd_b"),
        ("Please show me the view MBD_B.", "mbd_b"),
        ("open the MBD_B view", "mbd_b"),
        ("Show the bore & seat view", "bore & seat"),
        ("Switch to view 'MBD B'", "mbd b"),
        ("go to the holes view of the CAD file", "holes"),
        ("Show view Datums from below", "datums from below"),
        ("Show view Bore & seat", "bore & seat"),
        ("Show view bore and seat", "bore and seat"),
        ("Show CAD view Top", "top"),
        ("show view A", "a"),
    ],
)
def test_views_to_open(message, name) -> None:
    assert parse_view_request(message) == ViewRequest(cad_view=name)


@pytest.mark.parametrize(
    "message",
    [
        "Show the top view",
        "Show view top",
        "Show the exploded view",
        "Show the section view",
        "Show a section view",
        "Show the 3D view",
        "Show the drawing view",
        "Show view A on the drawing",
        "Reset the view",
        "Look from the top",
        "Show view from the top",
        "Show the saved view",
        "Show the views",
        "Show the bolts",
    ],
)
def test_other_views_are_not_those_of_the_cad_file(message) -> None:
    assert view_to_open(message) is None
    request = parse_view_request(message)
    assert request is None or request.cad_view is None


def test_views_together_with_other_requests() -> None:
    assert parse_view_request("Show view MBD_B and color by material") == ViewRequest(
        cad_view="mbd_b", color_by="material"
    )
    position = AnnotationQuery(("position",))
    assert parse_view_request("Show the position tolerances in view MBD_B") == ViewRequest(
        cad_view="mbd_b", pmi=position
    )
    assert parse_view_request("Color by material and show the top view").cad_view is None
    assert parse_view_request("Show the PMI in the bore & seat view") == ViewRequest(
        cad_view="bore & seat", pmi=AnnotationQuery()
    )
    for request in (ViewRequest(cad_view="mbd_b"), ViewRequest(cad_view="b", pmi=position)):
        assert SetViewArguments(**as_arguments(request)).request() == request


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Which tolerances are in view MBD_B?", ("Which tolerances are", "MBD_B")),
        ("What is in the MBD_B view?", ("What is", "MBD_B")),
        ("What does view MBD_B show?", ("What", "MBD_B")),
        ("which datums does the view Holes have", ("which datums", "Holes")),
        ("Which datums are in view Datums from below?", ("Which datums are", "Datums from below")),
        ("Which tolerances are in this view?", ("Which tolerances are", CURRENT)),
        ("Which tolerances are in the 3D view?", None),
        ("Which tolerances are on this part?", None),
    ],
)
def test_the_view_in_a_question(message, expected) -> None:
    assert split_view(message) == expected


@pytest.mark.parametrize(
    "message, intent",
    [
        ("Which tolerances are in view MBD_B?", "DRAWING_QUESTION"),
        ("What is in view MBD_B?", "DRAWING_QUESTION"),
        ("Which dimensions are in the MBD_B view?", "DRAWING_QUESTION"),
        ("Which views does the CAD file have?", "DRAWING_QUESTION"),
        ("Show the tolerances in view MBD_B", "DRAWING_QUESTION"),
        ("Show view MBD_B", "VIEWER_CHANGE"),
    ],
)
def test_where_questions_about_views_go(message, intent) -> None:
    pointer = {"item_id": "00000000-0000-0000-0000-000000000001"}
    for context in ({"item": pointer}, {"item": pointer, "assembly": pointer}):
        assert classify_intent(message, AssistantContext.model_validate(context)) == intent


def test_questions_for_the_list() -> None:
    for message in ("Which views are there?", "List the views", "What CAD views does it have?"):
        assert asks_for_views(message), message
    for message in ("Show the saved views", "Which views are on the drawing?", "Show view A"):
        assert not asks_for_views(message), message


def test_names_are_found_as_people_write_them() -> None:
    views = [{"name": name} for name in ("MBD_A", "Holes front", "Holes back", "Datums (all)")]
    for name, found in {
        "mbd a": "MBD_A",
        "Mbd-A": "MBD_A",
        "front": "Holes front",
        "holes": None,
        "mbd": "MBD_A",
        "MB": None,
        "-": None,
    }.items():
        assert (find_view(views, name) or {}).get("name") == found, name
    # The exact name goes first.
    twins = [{"name": "Mbd a"}, {"name": "MBD_A"}]
    assert find_view(twins, "MBD_A") is twins[1]


# ------------------------------------------------------------------ answers


@pytest.fixture
def model():
    return Model(views=VIEWS)


def test_a_view_is_opened(model) -> None:
    body = model.ask("Show view mbd a")
    assert body["intent"] == "VIEWER_CHANGE"
    assert body["answer"] == (
        'View "MBD_A" of the CAD file: 1 dimension, 1 geometric tolerance, 1 datum and 1 note.'
    )
    view = _view(body)
    assert (view["cad_view"], view["pmi"]) == ("MBD_A", None)
    assert view["snapshot_id"] == str(model.snapshot)
    body = model.ask("Show view bore & seat and color by material")
    assert "with its cut: 1 geometric tolerance. 3D view: colored by material." in body["answer"]
    assert (_view(body)["cad_view"], _view(body)["color_by"]) == ("Bore & seat", "material")


def test_a_question_about_a_view_lists_what_is_in_it(model) -> None:
    body = model.ask("Which tolerances are in view MBD_A?")
    assert body["answer"].splitlines() == [
        f'View "MBD_A" in the CAD file of {model.number} revision A shows '
        "1 dimension, 1 geometric tolerance, 1 datum and 1 note.",
        "Tolerances in this view:",
        "- Ø 20.00 +0.05/+0.02 mm",
        "- Position Ø 0.2 mm Ⓜ | A | B Ⓜ",
        "Values are as written in the CAD file.",
    ]
    # A question does not change the picture.
    assert _view(body) is None
    everything = model.ask("What is in the MBD_A view?")["answer"]
    # The view shows it, so it is not called hidden.
    assert '- "Remove sharp edges"\n' in everything
    # Words in the name are not what is asked for.
    below = model.ask("What is in view Datums from below?")["answer"]
    assert "shows 1 datum." in below and "- Datum A" in below
    assert "with a cut" in model.ask("What does view Bore & seat show?")["answer"]
    none = model.ask("Which datums are in view Bore & seat?")["answer"]
    assert "It has no datums." in none


def test_some_annotations_of_a_view_are_shown(model) -> None:
    body = model.ask("Show the position tolerances in view MBD_A")
    assert (_view(body)["cad_view"], _view(body)["pmi"]) == ("MBD_A", {"ids": ["p1"]})
    body = model.ask("Show the PMI in view MBD_A")
    assert (_view(body)["cad_view"], _view(body)["pmi"]) == ("MBD_A", None)
    body = model.ask("Show the flatness tolerances in view MBD_A")
    assert _view(body) is None and "It has no flatness tolerances." in body["answer"]
    body = model.ask("Show the flatness in view MBD_A and look from the top")
    assert _view(body)["cad_view"] == "MBD_A" and _view(body)["pmi"] is None
    assert "This view has no flatness tolerances." in body["answer"]


def test_this_view_is_the_open_one(model) -> None:
    question = "Which tolerances are in this view?"
    assert "Tolerances in this view:\n- Flatness" in (
        model.ask(question, cad_view="Bore & seat")["answer"]
    )
    # Without one, the whole model is in the view.
    assert model.ask(question)["answer"].startswith("The 3D model of")


def test_an_unknown_view_names_the_others(model) -> None:
    names = 'Its views are "MBD_A", "Bore & seat", "Datums from below".'
    for message in ("Show view MBD_X", "Which tolerances are in view MBD_X?"):
        body = model.ask(message)
        assert f'has no view "{"mbd_x" if message[0] == "S" else "MBD_X"}". {names}' in (
            body["answer"]
        )
        assert _view(body) is None
    body = model.ask("Show the tolerances in view MBD_X and look from the top")
    assert _view(body)["look_from"] == "top"
    assert (_view(body)["cad_view"], _view(body)["pmi"]) == (None, None)
    assert "no other views" in Model().ask("Show view MBD_A")["answer"]


def test_hidden_parts_are_named() -> None:
    hidden = [{"id": f"step-root/{n}", "path": ["Frame:1", f"Pin:{n}"]} for n in range(1, 8)]
    model = Model(views=[{**VIEWS[0], "hidden_parts": hidden}], part_type="ASSEMBLY")
    text = "It hides 7 parts: Pin:1, Pin:2, Pin:3, Pin:4, Pin:5 and 2 more."
    assert text in model.ask("Show view MBD_A")["answer"]
    assert text in model.ask("What is in view MBD_A?")["answer"]


def test_the_views_are_listed(model) -> None:
    lines = model.ask("Which views does the CAD file have?")["answer"].splitlines()
    assert lines[0].endswith("has 3 views with dimensions and tolerances:")
    assert lines[1:4] == [
        '- "MBD_A": 4 annotations',
        '- "Bore & seat": 1 annotation, with a cut',
        '- "Datums from below": 1 annotation',
    ]
    assert "has no views" in Model().ask("Which views are there?")["answer"]


def test_a_view_of_a_drawing_is_still_found_there() -> None:
    answer = Model(pmi=(), drawings=DRAWINGS).ask("Which dimensions are in view Front?")["answer"]
    assert "dimension 8 mm ±0.1 (sheet 1, view Front)" in answer
    both = Model(views=VIEWS, drawings=DRAWINGS)
    assert "sheet" not in both.ask("Which tolerances are in view MBD_A?")["answer"]


def test_the_tools_of_an_ai_model(model) -> None:
    item_id, revision_id = model.ids
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(
            db, principal_for_user(_owner(db)), settings=get_settings()
        )
        pointer = {"item_id": item_id, "revision_id": revision_id}
        context = AssistantContext.model_validate(
            {"item": pointer, "view": {"open": True, "cad_view": "MBD_A"}}
        )
        described = registry.enable_viewer(context)
        read = registry.get_drawing_annotations(DrawingArguments(**pointer, view="MBD_A")).data
        show = registry.tools["set_3d_view"].handler
        shown = show(SetViewArguments(show_cad_view="MBD_A", show_pmi=["datum"]))
        missing = show(SetViewArguments(show_cad_view="MBD_X"))
    assert described["cad_view"] == "MBD_A"
    assert described["cad_views"] == ["MBD_A", "Bore & seat", "Datums from below"]
    assert read["cad_view"] == "MBD_A" and read["model_annotations"]["matching"] == 4
    assert read["cad_views"][1] == {
        "name": "Bore & seat",
        "annotations": 1,
        "cut": True,
        "hidden_parts": 0,
    }
    assert (shown.actions[0].cad_view, shown.actions[0].pmi.ids) == ("MBD_A", ["a"])
    assert shown.data["parts"][0] == {"cad_view": "MBD_A", "annotations": 4}
    assert missing.actions == [] and "MBD_A" in missing.data["parts"][0]["problem"]
