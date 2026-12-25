"""Ask Modelryx: "Export the parts list" is answered with a button for the file."""

import uuid

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.export_requests import ExportRequest, parse_export_request
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemProject, Project, Revision
from sqlalchemy import select
from test_ai_feedback import identity
from test_assembly_feature_search import _node
from test_bom_export import Gearbox

client = TestClient(app)


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Export the parts list", ExportRequest("bom")),
        ("export bom as csv", ExportRequest("bom", format="csv")),
        ("Can you give me the BOM in Excel?", ExportRequest("bom")),
        ("Download the bill of materials", ExportRequest("bom")),
        ("How do I export a BOM?", ExportRequest("bom")),
        ("Export the structure with all levels", ExportRequest("bom", "structure")),
        ("Export a multi-level BOM to a CSV file", ExportRequest("bom", "structure", "csv")),
        ("Export the direct components", ExportRequest("bom", "direct")),
        ("Save the first level of the BOM as xlsx", ExportRequest("bom", "direct")),
        ("Export the BOM of revision B", ExportRequest("bom", revision_code="B")),
        ("Export the BOM of this revision as CSV", ExportRequest("bom", format="csv")),
        ("Export the parts list as PDF", ExportRequest("bom", other_format="PDF")),
        ("Export the parts to a spreadsheet", ExportRequest("open")),
        ("Export this to Excel", ExportRequest("open")),
        ("Export the library", ExportRequest("list")),
        ("Export all released items as CSV", ExportRequest("list", format="csv")),
        # These are about something else.
        ("What components are in this assembly?", None),
        ("Give me the parts list", None),
        ("Export this assembly", None),
        ("Export the drawing", None),
        ("Export the model as STEP", None),
        ("Import the BOM from Excel", None),
        ("Who exported the BOM?", None),
        ("Why did the export of the BOM fail?", None),
        ("Compare the BOM with the Excel file", None),
        ("Download all CAD files", None),
        ("Save this view", None),
        ("Find parts that excel at high loads", None),
    ],
)
def test_what_is_to_be_exported(message, expected) -> None:
    assert parse_export_request(message) == expected
    if expected:
        assert classify_intent(message, AssistantContext()) == "EXPORT_REQUEST"


@pytest.fixture
def gearbox():
    return Gearbox()


def _ask(message, item=None, *, revision=None, headers=AUTH, conversation=None):
    pointer = {"item_id": str(item), "revision_id": str(revision) if revision else None}
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=headers,
        json={
            "message": message,
            "context": {"item": pointer} if item else {},
            **({"conversation_id": conversation} if conversation else {}),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _buttons(body) -> list[dict]:
    return [action for action in body["actions"] if action["type"] == "EXPORT_BOM"]


def test_the_answer_has_a_button_that_works(gearbox) -> None:
    box = gearbox.items["box"]
    body = _ask("Export the structure as CSV", box, revision=gearbox.revisions["box"])
    assert body["intent"] == "EXPORT_REQUEST"
    assert "structure of" in body["answer"] and "can still change" in body["answer"]
    [button] = _buttons(body)
    assert button == {
        "type": "EXPORT_BOM",
        "item_id": str(box),
        "revision_id": str(gearbox.revisions["box"]),
        "item_number": gearbox.number,
        "revision_code": "A",
        "contents": "structure",
        "format": "csv",
    }
    # Asking alone exports nothing.
    exports = select(AuditLog).where(
        AuditLog.action == "bom.export", AuditLog.entity_id == gearbox.revisions["box"]
    )
    with SessionLocal() as db:
        assert db.scalar(exports) is None
    file = gearbox.get(contents=button["contents"], format=button["format"])
    assert file.status_code == 200
    with SessionLocal() as db:
        assert db.scalar(exports) is not None


def test_an_assembly_can_be_named(gearbox) -> None:
    # With nothing open, and with another item open.
    for opened in (None, gearbox.items["bolt"]):
        [button] = _buttons(_ask(f"Export the parts list of {gearbox.number}", opened))
        assert (button["item_number"], button["contents"]) == (gearbox.number, "parts")
    missing = _ask("Export the parts list of ASM-NOT-THERE-9", gearbox.items["box"])
    assert "can't find an item ASM-NOT-THERE-9" in missing["answer"] and not _buttons(missing)


def test_a_revision_can_be_named(gearbox) -> None:
    with SessionLocal() as db:
        box = db.get(Item, gearbox.items["box"])
        _, second = _node(db, assembly=True, item=box, code="B")
        db.commit()
        second_id = second.id
    # The open revision, and not the current one.
    first_id = gearbox.revisions["box"]
    [button] = _buttons(_ask("Export the BOM", gearbox.items["box"], revision=first_id))
    assert button["revision_id"] == str(first_id)
    empty = _ask("Export the BOM of revision B", gearbox.items["box"], revision=first_id)
    assert "nothing to export" in empty["answer"] and not _buttons(empty)
    [button] = _buttons(_ask("Export the BOM of rev a", gearbox.items["box"], revision=second_id))
    assert button["revision_code"] == "A"
    unknown = _ask("Export the BOM of revision Q", gearbox.items["box"])
    assert "no revision Q" in unknown["answer"] and "A, B" in unknown["answer"]


def test_when_there_is_no_button(gearbox) -> None:
    part = _ask("Export the parts list", gearbox.items["bolt"])
    assert "is a part" in part["answer"] and not _buttons(part)
    assert "Which BOM" in _ask("Export the parts list")["answer"]
    for listed in (
        _ask("Export the library", gearbox.items["box"]),
        _ask("Export this to CSV"),
    ):
        assert "Library page" in listed["answer"] and not _buttons(listed)
    pdf = _ask("Export the parts list as PDF", gearbox.items["box"])
    assert "no export as PDF" in pdf["answer"] and _buttons(pdf)[0]["format"] == "xlsx"


def test_a_part_that_the_user_may_not_read(gearbox) -> None:
    with SessionLocal() as db:
        owner = db.get(Item, gearbox.items["cover"]).created_by
        key = uuid.uuid4().hex[:12].upper()
        project = Project(key=key, name=f"Secret {key}", created_by=owner)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=gearbox.items["cover"], project_id=project.id))
        db.commit()
    refused = _ask("Export the BOM", gearbox.items["box"], headers=identity("reader")[2])
    assert "not authorized" in refused["answer"] and not _buttons(refused)


def test_a_released_bom_is_called_released(gearbox) -> None:
    with SessionLocal() as db:
        db.get(Revision, gearbox.revisions["box"]).lifecycle_state = "RELEASED"
        db.commit()
    assert "is released" in _ask("Export the BOM", gearbox.items["box"])["answer"]


def test_it_can_follow_another_question(gearbox) -> None:
    first = _ask(f"What components are in the BOM of {gearbox.number}?")
    follow = _ask("Now export it as CSV", conversation=first["conversation_id"])
    [button] = _buttons(follow)
    assert (button["item_number"], button["format"]) == (gearbox.number, "csv")
