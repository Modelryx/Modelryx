"""Ask Modelryx answers from the dimensions and tolerances on a 3D model, and shows them there."""

import uuid

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.drawing_questions import question_focus, requested_values_mm
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import UnsupportedQuestion, classify_intent
from modelryx.assistant.tools import DrawingArguments, EngineeringToolRegistry
from modelryx.assistant.view_requests import ViewRequest, parse_view_request
from modelryx.assistant.view_tool import SetViewArguments, as_arguments
from modelryx.core.auth import principal_for_user
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Item, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.model_annotations import (
    AnnotationQuery,
    annotation_lines,
    annotation_text,
    count_text,
    is_length,
    named_kinds,
    number_text,
    parse_annotations,
)
from modelryx.services.viewer_parts import PartQuery
from pydantic import ValidationError
from test_drawing_questions import DRAWINGS, _owner, _revision
from test_part_data import _item, _preview

client = TestClient(app)

TOLERANCES = ("geometric_tolerance", "toleranced_dimension")
MM = {"unit": "mm", "decimals": 2}
PMI = [
    {"stable_id": "d1", "type": "DIMENSION", "subtype": "diameter", "value": 20, **MM,
     "upper": 0.05, "lower": 0.02},
    {"stable_id": "d2", "type": "DIMENSION", "subtype": "linear_distance", "value": 80, **MM},
    {"stable_id": "d3", "type": "DIMENSION", "subtype": "linear_distance", "value": 0.5,
     "unit": "in"},
    {"stable_id": "p1", "type": "GDT", "subtype": "position", "value": 0.2, "unit": "mm",
     "zone": "diameter", "modifiers": ["maximum_material_requirement"],
     "datums": [{"label": "A"}, {"label": "B", "modifiers": ["maximum_material_requirement"]}]},
    {"stable_id": "f1", "type": "GDT", "subtype": "flatness", "value": 0.05, "unit": "mm"},
    {"stable_id": "f2", "type": "GDT", "subtype": "flatness", "value": 0.05, "unit": "mm"},
    {"stable_id": "a", "type": "DATUM", "subtype": "feature", "text": "A"},
    {"stable_id": "n", "type": "NOTE", "text": "Remove  sharp\nedges", "hidden": True},
]  # fmt: skip


def _line(**entry) -> str:
    return annotation_text({"stable_id": "x", "type": "DIMENSION", **entry})


# ------------------------------------------------------------------ as words


def test_annotations_as_words() -> None:
    """The same as in the preview, see front/src/pages/pmiText.test.ts."""
    boss = {"subtype": "diameter", "value": 20, **MM}
    assert _line(**boss, upper=0.05, lower=0.02) == "Ø 20.00 +0.05/+0.02 mm"
    assert _line(**boss, upper=0, lower=-0.2) == "Ø 20.00 0/-0.20 mm"
    assert _line(**boss, upper=0.2, lower=-0.2) == "Ø 20.00 ±0.20 mm"
    assert _line(**boss, fit="H7") == "Ø 20.00 H7 mm"
    assert _line(value=60, unit="deg", upper=0.5, lower=-0.5) == "60° ±0.5°"
    radius = {"subtype": "radius", "unit": "in", "decimals": 3}
    assert (
        _line(**radius, value=0.017, minimum=0.012, maximum=0.022, count=31)
        == "31 × R 0.017 (0.012 to 0.022) in"
    )
    assert _line(**radius, maximum=0.5) == "R max. 0.500 in"
    assert _line(value=1.1, unit="in", reference=True) == "(1.1 in)"
    assert _line(value=35, unit="mm", basic=True) == "35 mm (basic)"
    assert _line() == "Dimension without a value"
    assert annotation_text(PMI[3]) == "Position Ø 0.2 mm Ⓜ | A | B Ⓜ"
    tolerance = {"type": "GDT", "subtype": "surface_profile", "value": 0.5, "unequal": 0.1}
    assert _line(**tolerance) == "Profile of a surface 0.5 Ⓤ 0.1"
    assert _line(type="GDT", subtype="straightness", value=0.1, per=25) == "Straightness 0.1 / 25"
    assert _line(type="DATUM", subtype="target", text="C1") == "Datum target C1"
    assert _line(type="OTHER") == "Symbol"
    assert annotation_lines(PMI[4:]) == [
        "Flatness 0.05 mm (2 times)",
        "Datum A",
        '"Remove sharp edges" (hidden in the CAD system)',
    ]
    assert len(_line(type="NOTE", text="x" * 4000)) == 300
    assert count_text(PMI) == "3 dimensions, 3 geometric tolerances, 1 datum and 1 note"


def test_numbers_are_never_wrong_by_rounding() -> None:
    assert number_text(20, 2) == "20.00"
    assert number_text(0.2375, 3) == "0.238"
    assert number_text(-0.2375, 3) == "-0.238"
    assert number_text(0.0019685, 2) == "0.002"
    assert number_text(0.78740157) == "0.787402"


def test_lengths_are_compared_in_millimeters() -> None:
    assert is_length({"value": 0.5, "unit": "in"}, [12.7], 0.01)
    assert not is_length({"value": 12.7, "unit": "in"}, [12.7], 0.01)
    assert not is_length({"value": 60, "unit": "deg"}, [60], 0.01)
    assert is_length({"minimum": 5, "maximum": 6, "unit": "mm"}, [6], 0.01)
    # The limit of a dimension with a value is not that dimension.
    assert not is_length({"value": 5.5, "maximum": 6, "unit": "mm"}, [6], 0.01)
    assert requested_values_mm("Is there a 0.5 inch dimension or a 3 mm one?") == [12.7, 3.0]
    assert requested_values_mm('Is there a Ø.25" hole?') == [6.35]
    # Fractions are not read, and must not become 4 inches.
    assert requested_values_mm('Is there a 1/4" hole?') == []


# ------------------------------------------------------------------ in questions


@pytest.mark.parametrize(
    "text, kinds",
    [
        ("pmi", ()),
        ("the annotations", ()),
        ("all dimensions", ("dimension",)),
        ("the tolerances", TOLERANCES),
        ("dimensions and tolerances", ("dimension", "geometric_tolerance")),
        ("the position tolerances", ("position",)),
        ("the positional tolerances on this part", ("position",)),
        ("total runout", ("total_runout",)),
        ("runout", ("circular_runout", "total_runout")),
        ("the flatness and parallelism tolerances", ("flatness", "parallelism")),
        ("gd&t", ("geometric_tolerance",)),
        ("datums and basic dimensions", ("datum", "basic_dimension")),
        ("the diameters", ("diameter",)),
        # These can be parts, or notes of people.
        ("the position sensor", None),
        ("the angle", None),
        ("the notes", None),
        ("everything", None),
        ("the", None),
        ("the flatness and the bolts", None),
    ],
)
def test_words_that_name_annotations(text, kinds) -> None:
    found = parse_annotations(text)
    assert (found and set(found.kinds)) == (None if kinds is None else set(kinds))


@pytest.mark.parametrize(
    "message, pmi",
    [
        ("Show the position tolerances", ("position",)),
        ("Please show me only the datums", ("datum",)),
        ("turn the PMI on", ()),
        ("highlight the flatness tolerances on the model", ("flatness",)),
        ("Show the tolerances and dimensions", ("dimension", "geometric_tolerance")),
        ("Hide the PMI", "off"),
        ("turn off the dimensions and tolerances", "off"),
        ("Hide the tolerances", "off"),
    ],
)
def test_phrases_for_the_view(message, pmi) -> None:
    request = parse_view_request(message)
    if pmi == "off":
        assert request == ViewRequest(pmi="off")
    else:
        assert request.only_shows_pmi and set(request.pmi.kinds) == set(pmi)
    # The AI model can ask for the same.
    assert SetViewArguments.model_validate(as_arguments(request)).request() == request


def test_annotations_together_with_parts() -> None:
    request = parse_view_request("Isolate the cover, show the flatness and look from the top")
    assert request == ViewRequest(
        parts=(("isolate", PartQuery(kinds=(("cover",),))),),
        pmi=AnnotationQuery(("flatness",)),
        look_from="top",
    )
    assert not request.only_shows_pmi
    # Some of them cannot be switched off alone.
    assert parse_view_request("Hide the datums") is None
    assert parse_view_request("Show the tolerances and the bolts") is None
    with pytest.raises(ValidationError):
        SetViewArguments(show_pmi=[], hide_pmi=True)
    with pytest.raises(ValidationError):
        SetViewArguments(show_pmi=["bolts"])


def test_questions_about_annotations_are_recognized() -> None:
    pointer = {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}
    for context in ({"item": pointer}, {"item": pointer, "assembly": pointer}):
        context = AssistantContext.model_validate(context)
        for message in (
            "Which tolerances are on this part?",
            "Show the position tolerances",
            "Highlight the flatness tolerances",
            "Turn on the PMI",
            "Which datums does it have?",
            "Show the 8 mm dimension",
        ):
            assert classify_intent(message, context) == "DRAWING_QUESTION", message
        assert classify_intent("Hide the PMI", context) == "VIEWER_CHANGE"
        assert classify_intent("Show the PMI from the top", context) != "VIEWER_CHANGE"
        assert classify_intent("Show the PMI and look from the top", context) == "VIEWER_CHANGE"
        # A list of them would be no answer.
        with pytest.raises(UnsupportedQuestion):
            classify_intent("Hide the datums", context)
    assert named_kinds("What is the position tolerance of the holes?") == ("position",)
    assert question_focus("Show the dimensions and tolerances") == "summary"
    assert question_focus("What PMI is on this part?") == "summary"


# ------------------------------------------------------------------ answers


class Model:
    def __init__(self, *, pmi=PMI, views=(), drawings=(), preview=True, part_type="PART"):
        self.ids = _revision(drawings=list(drawings), pmi=pmi, views=list(views))
        with SessionLocal() as db:
            revision = db.get(Revision, uuid.UUID(self.ids[1]))
            db.get(Item, revision.part_id).part_type = part_type
            self.snapshot = latest_content_snapshot_id(db, revision.id)
            self.number = db.get(Item, revision.part_id).part_number
            if preview:
                items = [_item("root", "Bracket"), _item("cover", "Cover", "root", "body")]
                _preview(db, revision, self.snapshot, items)
            db.commit()

    def ask(self, message, *, view=True, cad_view=None):
        opened = {"open": True, **({"cad_view": cad_view} if cad_view else {})}
        pointer = dict(zip(("item_id", "revision_id"), self.ids, strict=True))
        response = client.post(
            "/api/v1/ai/assistant/messages",
            headers=AUTH,
            json={
                "message": message,
                "context": {"item": pointer, **({"view": opened} if view else {})},
            },
        )
        assert response.status_code == 201, response.text
        return response.json()


def _view(body) -> dict | None:
    return next((action for action in body["actions"] if action["type"] == "SET_VIEW"), None)


@pytest.fixture(scope="module")
def model():
    return Model()


def test_a_question_is_answered_from_the_model(model) -> None:
    body = model.ask("Which tolerances are on this part?")
    assert body["intent"] == "DRAWING_QUESTION"
    assert body["answer"].splitlines() == [
        f"The 3D model of {model.number} revision A has "
        "3 dimensions, 3 geometric tolerances, 1 datum and 1 note.",
        "Tolerances on the 3D model:",
        "- Ø 20.00 +0.05/+0.02 mm",
        "- Position Ø 0.2 mm Ⓜ | A | B Ⓜ",
        "- Flatness 0.05 mm (2 times)",
        "Values are as written in the CAD file.",
    ]
    # A question does not change the picture.
    assert _view(body) is None


def test_showing_tolerances_also_shows_them_on_the_model(model) -> None:
    body = model.ask("Show the position tolerances")
    assert "Position tolerances on the 3D model:\n- Position Ø 0.2 mm" in body["answer"]
    assert _view(body)["pmi"] == {"ids": ["p1"]}
    assert _view(body)["snapshot_id"] == str(model.snapshot)
    # All of them, without a list of all IDs.
    assert _view(model.ask("Show the PMI"))["pmi"] == {"ids": []}
    assert _view(model.ask("Show the 80 mm dimension"))["pmi"] == {"ids": ["d2"]}
    # Nothing to show, or no place to show it.
    body = model.ask("Show the symmetry tolerances")
    assert "It has no symmetry tolerances." in body["answer"] and _view(body) is None
    assert _view(model.ask("Show the position tolerances", view=False)) is None
    assert _view(Model(preview=False).ask("Show the position tolerances")) is None


def test_values_and_notes_on_the_model(model) -> None:
    found = model.ask("Is there a 12.7 mm dimension?")["answer"]
    assert "Dimensions on the 3D model, 12.7 mm:\n- 0.5 in" in found
    assert "No dimension on it equals 9 mm" in model.ask("Is there a 9 mm dimension?")["answer"]
    notes = model.ask("What are the general notes?")["answer"]
    assert '- "Remove sharp edges" (hidden in the CAD system)' in notes
    body = model.ask("Show the notes on the model")
    assert body["answer"].endswith("not those that people write in Modelryx.")
    assert _view(body)["pmi"] == {"ids": ["n"]}
    answer = Model(pmi=PMI[:3]).ask("Show the notes on the model")["answer"]
    assert answer.endswith("It has no notes.\nValues are as written in the CAD file.")


def test_kinds_that_are_not_there_are_named(model) -> None:
    answer = model.ask("Show the runout and flatness tolerances")["answer"]
    assert "\nFlatness tolerances on the 3D model:\n- Flatness 0.05 mm (2 times)\n" in answer
    assert "It has no circular runout tolerances or total runout tolerances." in answer


def test_hidden_ones_come_last_in_a_short_list() -> None:
    sizes = [
        {"stable_id": f"d{n}", "type": "DIMENSION", "value": n, "unit": "mm", "hidden": n < 12}
        for n in range(1, 15)
    ]
    lines = Model(pmi=sizes).ask("Show the dimensions")["answer"].splitlines()
    assert lines[2:6] == ["- 12 mm", "- 13 mm", "- 14 mm", "- 1 mm (hidden in the CAD system)"]
    assert lines[12] == "- … and 4 more in the list next to it"


def test_the_view_changes_in_one_step(model) -> None:
    body = model.ask("Isolate the cover, show the flatness and look from the top")
    assert body["intent"] == "VIEWER_CHANGE"
    view = _view(body)
    assert (view["pmi"], view["look_from"]) == ({"ids": ["f1", "f2"]}, "top")
    assert view["parts"] == [{"ids": ["cover"], "selected": False, "do": "isolate"}]
    assert (
        "The 3D model has 2 flatness tolerances: Flatness 0.05 mm (2 times)." in body["answer"]
    )
    body = model.ask("Hide the PMI")
    assert _view(body)["pmi"] == "off"
    assert body["answer"] == "3D view: without dimensions and tolerances."
    body = model.ask("Reset the view")
    assert _view(body)["pmi"] == "off" and "tolerances" not in body["answer"]
    body = model.ask("Explode it and show the symmetry tolerances")
    assert _view(body)["pmi"] is None and "has no symmetry tolerances" in body["answer"]


def test_a_drawing_and_a_model_are_both_read() -> None:
    both = Model(drawings=DRAWINGS)
    answer = both.ask("What tolerances are recorded?")["answer"]
    assert "dimension 8 mm ±0.1 (sheet 1, view Front)" in answer
    assert "- Flatness 0.05 mm (2 times)" in answer
    # One of them is named.
    assert "3D model" not in both.ask("What tolerances are on the drawing?")["answer"]
    assert "sheet" not in both.ask("What tolerances are on the model?")["answer"]
    # Without a drawing, the model answers, and says so.
    answer = Model().ask("What tolerances are on the drawing?")["answer"]
    assert answer.startswith("No structured drawing data is recorded for this revision.\nThe 3D")


def test_an_assembly_says_what_is_missing() -> None:
    answer = Model(part_type="ASSEMBLY").ask("Which tolerances are there?")["answer"]
    assert "What is on the single parts is not included" in answer


def test_the_tools_of_an_ai_model(model) -> None:
    item_id, revision_id = model.ids
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(
            db, principal_for_user(_owner(db)), settings=get_settings()
        )
        arguments = DrawingArguments(item_id=item_id, revision_id=revision_id, kinds=["position"])
        result = registry.get_drawing_annotations(arguments)
        pointer = {"item_id": item_id, "revision_id": revision_id}
        context = AssistantContext.model_validate(
            {"item": pointer, "view": {"open": True, "pmi": True}}
        )
        assert registry.enable_viewer(context)["pmi"] is True
        shown = registry.tools["set_3d_view"].handler(SetViewArguments(show_pmi=["datum"]))
        missing = registry.tools["set_3d_view"].handler(SetViewArguments(show_pmi=["symmetry"]))
    assert result.data["model_annotations"] == {
        "counts": {"dimension": 3, "geometric_tolerance": 3, "datum": 1, "note": 1},
        "matching": 1,
        "entries": [
            {
                "stable_id": "p1",
                "type": "GDT",
                "kind": "position",
                "text": "Position Ø 0.2 mm Ⓜ | A | B Ⓜ",
                "hidden_in_cad": False,
            }
        ],
        "truncated": False,
    }
    assert shown.actions[0].pmi.ids == ["a"]
    assert shown.data["parts"] == [{"annotations": 1, "texts": ["Datum A"]}]
    assert missing.actions == [] and missing.data["view_changes"] is False
    assert missing.data["parts"][0]["problem"] == "The 3D model has no symmetry tolerances."
