"""Ask Modelryx prepares a drawing of a part; the CAD worker makes it only after Confirm."""

import uuid

import pytest
from auth_helpers import AUTH
from modelryx.actions.audit_check import unconfirmed_writes
from modelryx.api.main import app
from modelryx.assistant.drawing_requests import DrawingRequest, parse_drawing_request
from modelryx.cad import registry as cad_registry
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import CADOperationPlan, Item, Revision
from sqlalchemy import select
from test_ai_cad_edit_action import client, fake_freecad_editing, plate, sessions_for
from test_ai_controlled_actions import propose
from test_assistant_actions import ask, model  # noqa: F401 - model is a fixture
from test_revision_approval_workflow import role_auth


@pytest.fixture
def drawings(monkeypatch):
    """A worker that makes drawings, and no AI provider."""
    fake_freecad_editing(monkeypatch)
    [worker] = cad_registry.editing_workers(None, None)
    worker["capabilities"]["editing"]["operations"].append("drawing.create")
    base = get_settings()

    def settings(**changes):
        app.dependency_overrides[get_settings] = lambda: base.model_copy(
            update={"cad_editing_enabled": True, "ai_assistant_actions_enabled": True, **changes}
        )

    settings()
    yield settings, worker
    app.dependency_overrides.pop(get_settings, None)


def context(part):
    return {"item": {"item_id": part["item_id"], "revision_id": part["revision_id"]}}


def number_of(part) -> str:
    with SessionLocal() as db:
        return db.get(Item, uuid.UUID(part["item_id"])).part_number


def confirm(proposal_id, **extra):
    return client.post(
        f"/api/v1/ai/actions/proposals/{proposal_id}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"key-{uuid.uuid4()}", **extra},
    )


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Make a drawing of this part", DrawingRequest(True)),
        ("make a drawing", DrawingRequest(True)),
        ("Please create a drawing for it.", DrawingRequest(True)),
        ("Can you generate a technical drawing of the open part?", DrawingRequest(True)),
        ("I need a drawing of this part", DrawingRequest(True)),
        ("Draw me a new drawing of the part please", DrawingRequest(True)),
        ("Make the drawing again", DrawingRequest(True)),
        ("Make a drawing of this part with hole positions", DrawingRequest(True)),
        ("Make a drawing with all dimensions please", DrawingRequest(True)),
        ("Make a drawing PDF of this revision", DrawingRequest(True)),
        ("Make a drawing of PART-000123", DrawingRequest(True, "PART-000123")),
        ("Create a drawing of part KST-1001.", DrawingRequest(True, "KST-1001")),
        # Something that Modelryx has to understand or cannot do.
        ("Make a drawing of the bracket", DrawingRequest(False)),
        ("Make a drawing of this part with tolerances", DrawingRequest(False)),
        ("Make a drawing with hole positions and a section", DrawingRequest(False)),
        ("Make a drawing of PART-1 rev B", DrawingRequest(False)),
        ("Create a drawing in A4", DrawingRequest(False)),
        # Questions, and other things that have a drawing in their name.
        ("What tolerances are on the drawing?", None),
        ("Show the drawing notes", None),
        ("Does this part have a drawing?", None),
        ("Which parts need a drawing?", None),
        ("Make a drawing change request", None),
        ("Create a change request for the drawing", None),
        ("Find the drawing of this part", None),
        ("Who made the drawing of this part?", None),
        ("How do I make a drawing?", None),
    ],
)
def test_which_messages_ask_for_a_drawing(message, expected):
    assert parse_drawing_request(message) == expected


def test_drawing_is_prepared_without_a_model_and_made_after_confirm(drawings):
    part = plate()
    body = ask("Make a drawing of this part", context=context(part))
    assert body["intent"] == "MAKE_DRAWING", body
    [proposal] = body["proposals"]
    assert proposal["tool_name"] == "make_drawing" and proposal["status"] == "PENDING"
    assert proposal["preview"]["title"] == f"Make a drawing of {number_of(part)} rev A"
    assert "Nothing is saved" in proposal["preview"]["persistent_change"]
    assert "Press Confirm" in body["answer"]
    assert [ref["revision_id"] for ref in body["references"]] == [part["revision_id"]]
    # Preparing it started nothing.
    assert sessions_for(part["revision_id"]) == []

    result = confirm(proposal["id"], local_date="2026-12-27").json()
    assert result["status"] == "SUCCEEDED", result
    assert result["result"]["follow_path"].endswith("?section=cad-drawing")
    [session] = sessions_for(part["revision_id"])
    with SessionLocal() as db:
        plan = db.scalar(select(CADOperationPlan).where(CADOperationPlan.session_id == session.id))
        assert (plan.operation, plan.status) == ("drawing.create", "CONFIRMED")
        values = plan.new_value_json["value"]
        assert (values["number"], values["date"]) == (number_of(part), "2026-12-27")
        report = unconfirmed_writes(db)
    assert [row for row in report["unconfirmed"] if row["proposal_id"] == proposal["id"]] == []
    # While it runs, a second one is refused with the reason.
    again = ask("Make a drawing of this part", context=context(part))
    assert again["proposals"] == [] and "already has an open CAD edit" in again["answer"]


def test_named_part_is_drawn_and_never_the_open_one_instead(drawings):
    opened, named = plate(), plate()
    body = ask(f"Make a drawing of {number_of(named)}", context=context(opened))
    [reference] = body["references"]
    assert reference["revision_id"] == named["revision_id"]
    unknown = ask("Make a drawing of NONE-9999", context=context(opened))
    assert unknown["proposals"] == []
    assert "can't find an item NONE-9999" in unknown["answer"]
    for message, where in (
        ("Make a drawing", {}),
        ("Make a drawing of the bracket", context(opened)),
    ):
        unclear = ask(message, context=where)
        assert unclear["proposals"] == [] and "Open the part and ask" in unclear["answer"]


def test_reasons_why_there_is_no_drawing(drawings):
    settings, worker = drawings
    part = plate()

    def answer(headers=AUTH):
        body = ask("Make a drawing of this part", headers=headers, context=context(part))
        assert body["proposals"] == [] and body["intent"] == "GUIDANCE", body
        return body["answer"]

    assert "Only designers" in answer(role_auth("reader"))
    settings(cad_editing_enabled=False)
    assert "turned off" in answer()
    settings(ai_assistant_actions_enabled=False)
    assert "turned off" in answer()
    settings()
    worker["capabilities"]["editing"]["operations"].remove("drawing.create")
    assert "worker cannot make drawings" in answer()
    worker["capabilities"]["editing"]["operations"].append("drawing.create")
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(part["item_id"])).part_type = "ASSEMBLY"
        db.commit()
    assert "not of an assembly" in answer()
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(part["item_id"])).part_type = "PART"
        db.get(Revision, uuid.UUID(part["revision_id"])).lifecycle_state = "RELEASED"
        db.commit()
    assert "Only a working revision" in answer()
    assert sessions_for(part["revision_id"]) == []


def test_model_prepares_a_drawing_that_needs_more_understanding(drawings, model):  # noqa: F811
    part = plate()
    ids = context(part)["item"]
    adapter = model(
        [("propose_drawing", ids)],
        "The drawing is prepared [T1]; add the tolerances in FreeCAD.",
        cad_editing_enabled=True,
        ai_assistant_actions_enabled=True,
    )
    body = ask("Make a drawing of this part with tolerances", context=context(part))
    assert body["intent"] == "TOOL_ASSISTED"
    assert "propose_drawing" in adapter.tools[0]
    assert "they must add that in the CAD system" in adapter.systems[0]
    assert [row["tool_name"] for row in body["proposals"]] == ["make_drawing"]
    # The plain request does not ask the model, which has no turns left here.
    assert ask("Make a drawing of this part", context=context(part))["intent"] == "MAKE_DRAWING"


def test_proposal_through_the_api_follows_the_same_rules(drawings):
    part = plate()
    ids = context(part)["item"]
    assert propose("make_drawing", {**ids, "size": "A4"}).status_code == 422
    assert propose("make_drawing", ids, headers=role_auth("reader")).status_code == 403
    first, second = propose("make_drawing", ids), propose("make_drawing", ids)
    assert (first.status_code, second.status_code) == (201, 201)
    assert confirm(first.json()["id"], local_date="soon").status_code == 422
    assert confirm(first.json()["id"]).json()["status"] == "SUCCEEDED"
    assert confirm(second.json()["id"]).status_code == 409
