"""Making a drawing of a FreeCAD part, and keeping the drawing and STEP file of an edited one.

Everything here runs without FreeCAD; the worker's own tests make real drawings.
"""

import hashlib
import json
import uuid

import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.cad.execution import process_cad_execution
from modelryx.cad.inspection import inspect_metadata_snapshot
from modelryx.cad.plans import drawing_values
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import CADExecution, Item, MetadataExtraction, ProcessingJob, Revision, User
from modelryx.services import processing
from modelryx.services.artifact_content import current_artifact_files
from part_metadata_samples import from_v1
from test_cad_edit_parameters import plate_metadata
from test_metadata_schema import valid_metadata
from test_size_families import package

client = TestClient(app)
GLB = b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")
PDF = b"%PDF-1.4 drawing"
STEP = b"ISO-10303-21; step"
PREVIEW = {
    "schemaVersion": 1,
    "rootOccurrenceId": "root",
    "items": [{"occurrenceId": "root", "partId": "root", "name": "Plate", "nodeType": "part"}],
}
WORKER = {
    "id": "freecad",
    "name": "FreeCAD",
    "url": "http://freecad.invalid",
    "enabled": True,
    "capabilities": {
        "cadSystem": "freecad",
        "workerVersion": "1.0",
        "sourceExtensions": [".fcstd"],
        "outputRoles": ["modelryx-preview", "edited-source", "edit-report", "step", "drawing-pdf"],
        "editing": {
            "version": "1",
            "documentKinds": ["part"],
            "operations": ["drawing.create", "feature.parameter.set_value"],
        },
    },
}


@pytest.fixture
def editing(monkeypatch):
    from modelryx.api import cad
    from modelryx.cad import registry

    monkeypatch.setattr(registry, "editing_workers", lambda *_: [WORKER])
    monkeypatch.setattr(
        cad,
        "_revision_inspection",
        lambda db, revision: inspect_metadata_snapshot(
            from_v1(plate_metadata("Length")),
            revision_id=str(revision.id),
            source_sha256=cad._current_native_file(db, revision).sha256,
        ),
    )
    settings = get_settings()
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"cad_editing_enabled": True}
    )
    yield
    app.dependency_overrides.pop(get_settings, None)


def new_part() -> tuple[str, str]:
    number = f"DRAW-{uuid.uuid4().hex[:6]}"
    committed = commit_item(
        client,
        item_number=number,
        name="Base\tplate",
        files=[("Plate.FCStd", b"plate " + uuid.uuid4().bytes)],
    )
    return number, committed["revision_id"]


def open_session(revision_id: str) -> str:
    session = client.post(
        f"/api/v1/item-revisions/{revision_id}/cad-sessions",
        headers=AUTH,
        json={"worker_id": "freecad"},
    )
    assert session.status_code == 201, session.text
    return session.json()["id"]


def propose(session_id: str, change: dict):
    return client.post(f"/api/v1/cad-sessions/{session_id}/plans", headers=AUTH, json=change)


def run(monkeypatch, plan: dict, files: dict[str, bytes]) -> tuple[CADExecution, dict]:
    """Confirm the plan and run its job on a worker that returns ``files`` beside the model."""
    confirmed = client.post(
        f"/api/v1/cad-plans/{plan['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"draw-{uuid.uuid4().hex}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    sent = {}
    edited = b"edited " + uuid.uuid4().bytes
    metadata = valid_metadata()
    stored = from_v1(metadata)

    def convert(source, workspace, output, settings, job, kind, *_args, edit_plan, **_kwargs):
        sent.update(edit_plan)
        report = {
            "output_sha256": hashlib.sha256(edited).hexdigest(),
            "requested_postconditions_passed": True,
            "feature_errors": [],
            "geometry": {"all_shapes_valid": True, "solid_count": 1},
            "drawing": {"status": "created"},
        }
        (output.parent / "edited-source.native").write_bytes(edited)
        (output.parent / "edit-report.json").write_text(json.dumps(report))
        output.with_suffix(".cad-raw-metadata.json").write_text("{}")
        output.with_suffix(".part-metadata.json").write_text(json.dumps(metadata))
        (output.parent / "model-preview.json").write_text(json.dumps(PREVIEW))
        (output.parent / "model.glb").write_bytes(GLB)
        for name, content in files.items():
            (output.parent / name).write_bytes(content)

    monkeypatch.setattr("modelryx.cad.execution.convert_remote", convert)
    monkeypatch.setattr(processing, "read_worker_metadata_sidecars", lambda _: ({}, stored))
    with SessionLocal() as db:
        execution = db.get(CADExecution, uuid.UUID(confirmed.json()["id"]))
        job = db.get(ProcessingJob, execution.processing_job_id)
        job.state = "RUNNING"
        db.commit()
        process_cad_execution(db, job, get_settings())
        db.refresh(execution)
        db.expunge(execution)
    return execution, sent


def save(session_id: str, operation: str) -> str:
    proposal = client.post(f"/api/v1/cad-sessions/{session_id}/commit-plans", headers=AUTH)
    assert proposal.status_code == 201, proposal.text
    commit = client.post(
        f"/api/v1/cad-commit-plans/{proposal.json()['id']}/confirm",
        headers=AUTH,
        json={
            "confirmed": True,
            "operation": operation,
            "revision_code": proposal.json()["revision_code"],
            "idempotency_key": f"draw-commit-{uuid.uuid4().hex}",
        },
    )
    assert commit.status_code == 200, commit.text
    return commit.json()["revision_id"]


def stored_files(revision_id: str) -> list[tuple[str, str]]:
    with SessionLocal() as db:
        return sorted(
            (file.kind, file.original_filename)
            for file in current_artifact_files(db, uuid.UUID(revision_id))
        )


@pytest.mark.parametrize("operation", ["NEW_VERSION", "NEW_REVISION"])
def test_drawing_is_reviewed_and_then_saved_with_the_part(editing, monkeypatch, operation):
    number, revision_id = new_part()
    session_id = open_session(revision_id)
    refused = propose(session_id, {"operation": "drawing.create", "date": "yesterday"})
    assert refused.status_code == 422
    plan = propose(session_id, {"operation": "drawing.create", "date": "2026-12-27"})
    assert plan.status_code == 201, plan.text
    assert plan.json()["preview"]["summary"] == f"Make a drawing of {number}"
    # Nothing to look at yet.
    path = f"/api/v1/cad-sessions/{session_id}/result/drawing"
    assert client.get(path, headers=AUTH).status_code == 409

    execution, sent = run(monkeypatch, plan.json(), {"drawing.pdf": PDF, "model.step": STEP})
    assert execution.status == "SUCCEEDED", execution.error_json
    assert set(sent) == {
        "operation",
        "target_id",
        "parameter",
        "expected_value",
        "new_value",
        "source_sha256",
    }
    assert (sent["operation"], sent["target_id"], sent["expected_value"]) == (
        "drawing.create",
        "document",
        {},
    )
    assert sent["new_value"]["number"] == number
    assert sent["new_value"]["title"] == "Base plate"
    assert sent["new_value"]["date"] == "2026-12-27"
    # Whether this becomes a new revision is decided only after the review.
    assert "revision" not in sent["new_value"]

    shown = client.get(path, headers=AUTH)
    assert shown.status_code == 200 and shown.content == PDF
    assert shown.headers["content-type"] == "application/pdf"
    assert shown.headers["content-disposition"].startswith("inline")

    saved = save(session_id, operation)
    assert (saved == revision_id) is (operation == "NEW_VERSION")
    files = stored_files(saved)
    assert ("PDF", "drawing.pdf") in files and ("OTHER", "model.step") in files
    preview = client.get(f"/api/v1/revisions/{saved}/preview/drawing", headers=AUTH)
    assert preview.status_code == 200 and preview.content == PDF


def test_edited_part_without_a_drawing_has_none_to_show(editing, monkeypatch):
    _number, revision_id = new_part()
    session_id = open_session(revision_id)
    plan = propose(session_id, {"target_id": "Pad", "parameter": "length_mm", "value": 12})
    assert plan.status_code == 201, plan.text
    execution, _sent = run(monkeypatch, plan.json(), {"model.step": STEP})
    assert execution.status == "SUCCEEDED", execution.error_json
    missing = client.get(f"/api/v1/cad-sessions/{session_id}/result/drawing", headers=AUTH)
    assert missing.status_code == 404
    files = stored_files(save(session_id, "NEW_VERSION"))
    assert ("OTHER", "model.step") in files
    assert not any(kind == "PDF" for kind, _name in files)


def test_edited_part_keeps_its_print_files_and_sizes(editing, monkeypatch):
    _number, revision_id = new_part()
    session_id = open_session(revision_id)
    plan = propose(session_id, {"target_id": "Pad", "parameter": "length_mm", "value": 12})
    made = {
        "model.stl": b"binary mesh",
        "model.3mf": b"PK\x03\x04 mesh",
        "sizes.zip": package("M6", "M8", active="M8"),
    }
    execution, _sent = run(monkeypatch, plan.json(), made)
    assert execution.status == "SUCCEEDED", execution.error_json
    saved = save(session_id, "NEW_REVISION")
    files = stored_files(saved)
    assert {("OTHER", "model.stl"), ("OTHER", "model.3mf"), ("BUNDLE", "sizes.zip")} <= set(files)
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(saved))
        url = f"/api/v1/items/{revision.part_id}/revisions/{saved}/sizes"
        assert "sizeFamily" not in revision.search_text
    sizes = client.get(url, headers=AUTH).json()["sizes"]
    assert [(size["name"], size["active"]) for size in sizes] == [("M6", False), ("M8", True)]


@pytest.mark.parametrize(
    "files, reason",
    [({}, "no PDF of the drawing"), ({"drawing.pdf": b"<html>"}, "invalid drawing-pdf")],
)
def test_drawing_job_needs_a_valid_pdf(editing, monkeypatch, files, reason):
    _number, revision_id = new_part()
    plan = propose(open_session(revision_id), {"operation": "drawing.create"}).json()
    with pytest.raises(RuntimeError, match=reason):
        run(monkeypatch, plan, files)
    assert ("NATIVE", "Plate.FCStd") in stored_files(revision_id)


@pytest.mark.parametrize("page, status", [("Page", 422), ("AutomaticDrawing", 201)])
def test_only_a_drawing_that_modelryx_made_is_replaced(editing, monkeypatch, page, status):
    _number, revision_id = new_part()
    session_id = open_session(revision_id)
    edit = propose(session_id, {"target_id": "Pad", "parameter": "length_mm", "value": 12})
    run(monkeypatch, edit.json(), {})
    save(session_id, "NEW_VERSION")
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(revision_id))
        extraction = db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        extraction.metadata_json = {
            **extraction.metadata_json,
            "drawings": [{"id": "drawing", "sheets": [{"id": page}]}],
        }
        db.commit()
    plan = propose(open_session(revision_id), {"operation": "drawing.create"})
    assert plan.status_code == status, plan.text
    if status == 422:
        assert "already has a drawing page" in plan.text


def test_a_worker_without_drawings_is_not_asked(editing, monkeypatch):
    monkeypatch.setitem(WORKER["capabilities"]["editing"], "operations", ["material.set"])
    _number, revision_id = new_part()
    plan = propose(open_session(revision_id), {"operation": "drawing.create"})
    assert plan.status_code == 409 and "cannot perform" in plan.text


@pytest.mark.parametrize(
    "operation, offered", [("material.set", False), ("attribute.set_value", True)]
)
def test_assistant_offers_the_title_block_only_if_the_worker_can_change_it(
    editing, monkeypatch, operation, offered
):
    from modelryx.api import cad
    from modelryx.assistant.tools import EngineeringToolRegistry, RevisionArguments
    from modelryx.core.auth import Principal

    monkeypatch.setitem(WORKER["capabilities"]["editing"], "operations", [operation])
    metadata = plate_metadata()
    metadata["native"] = {**metadata.get("native", {}), "title_block": {"title": "Plate"}}
    monkeypatch.setattr(
        cad,
        "_revision_inspection",
        lambda db, revision: inspect_metadata_snapshot(
            from_v1(metadata), revision_id=str(revision.id), source_sha256="a" * 64
        ),
    )
    _number, revision_id = new_part()
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(revision_id))
        tools = EngineeringToolRegistry(db, Principal("s", "s", ("administrator",)), get_settings())
        result = tools.get_cad_parameters(
            RevisionArguments(item_id=revision.part_id, revision_id=revision.id)
        )
    assert ("title_block" in result.data) is offered
    assert result.data["editing_worker_available"] is True


def test_title_block_values_are_single_lines_and_leave_out_what_is_unknown():
    item = Item(part_number="P-1", name="Two\nlines  here" + "x" * 300)
    values = drawing_values(item, None, User(display_name="A Designer"))
    assert set(values) == {"number", "title", "created_by"}
    assert values["title"].startswith("Two lines here") and len(values["title"]) == 255
