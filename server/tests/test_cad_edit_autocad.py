"""Controlled editing of AutoCAD drawings: title block values and Parameters Manager variables.

AutoCAD reports title block attributes in ``native.title_block`` (tag -> text) and drawing
parameters in ``native.parameters`` with no unit (values are in drawing units). Its edit reports
describe 2D drawings with ``document_kind: drawing`` and no solids. Everything here runs without
AutoCAD.
"""

import hashlib
import json
import uuid
from pathlib import Path

import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.actions.models import EditCADArguments
from modelryx.api.main import app
from modelryx.cad.execution import process_cad_execution, run_remote_edit, validate_native_report
from modelryx.cad.inspection import inspect_metadata_snapshot
from modelryx.cad.models import CADAttributeChangeRequest, CADParameterChangeRequest
from modelryx.cad.plans import (
    describe_change,
    parameter_label,
    resolve_attribute_change,
    resolve_parameter_change,
)
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Artifact, ArtifactFile, CADExecution, ProcessingJob, Revision
from modelryx.services import processing
from modelryx.services.external_workers import validate_editing_capabilities
from part_metadata_samples import from_v1
from pydantic import ValidationError
from sqlalchemy import select
from test_metadata_schema import valid_metadata

client = TestClient(app)
SHA = "c" * 64
EDITING = {
    "version": "1",
    "documentKinds": ["part", "drawing"],
    "operations": ["attribute.set_value", "parameter.set_value"],
}
PREVIEW = {
    "schemaVersion": 1,
    "rootOccurrenceId": "autocad-root",
    "items": [
        {"occurrenceId": "autocad-root", "partId": "root", "name": "Sheet", "nodeType": "part"}
    ],
}


def autocad_native(revision: str = "A", width: float = 50.0) -> dict:
    return {
        "title_block": {"REVISION": revision, "PART_NUMBER": "BRK-100", "TITLE": "Bracket"},
        "parameters": [
            {
                "name": "Width",
                "expression": f"{width:g}",
                "parameter_type": "parameter",
                "value": width,
                "edit_value": width,
                "edit_unit": None,
                "editable": True,
            },
            {
                "name": "Height",
                "expression": "Width/2",
                "parameter_type": "parameter",
                "value": None,
                "edit_value": None,
                "edit_unit": None,
                "editable": False,
            },
            {
                "name": "d1",
                "expression": "25",
                "parameter_type": "parameter",
                "value": 25.0,
                "edit_value": 25.0,
                "edit_unit": None,
                "editable": True,
            },
        ],
    }


def autocad_metadata(revision: str = "A") -> dict:
    return {
        "source": {"system": "autocad", "worker": "modelryx-autocad"},
        "features": {"items": []},
        "native": autocad_native(revision),
        "geometry": {"topology": {"solid_count": 0}},
    }


def inspect(metadata=None):
    return inspect_metadata_snapshot(
        from_v1(metadata or autocad_metadata()),
        revision_id=str(uuid.uuid4()), source_sha256=SHA
    )


def test_editing_capabilities_accept_drawings():
    kinds = ["part", "assembly", "model", "drawing"]
    assert validate_editing_capabilities(EDITING, kinds) == EDITING
    reordered = {**EDITING, "documentKinds": ["drawing", "part"]}
    assert validate_editing_capabilities(reordered, kinds)["documentKinds"] == ["part", "drawing"]
    drawing_only = {**EDITING, "documentKinds": ["drawing"]}
    assert validate_editing_capabilities(drawing_only, kinds)["documentKinds"] == ["drawing"]
    for bad_kinds, advertised in (
        (["assembly"], kinds),
        ([], kinds),
        (["drawing", "drawing"], kinds),
        (["drawing"], ["part"]),
    ):
        with pytest.raises(ValueError):
            validate_editing_capabilities({**EDITING, "documentKinds": bad_kinds}, advertised)


def test_title_block_and_unitless_parameters_are_targets():
    inspection = inspect()
    by_id = {feature.id: feature for feature in inspection.features}
    assert set(by_id) == {"parameters", "title-block"}
    title_block = by_id["title-block"]
    assert (title_block.type, title_block.name) == ("TITLE_BLOCK", "Title block")
    assert {p.name: p.value for p in title_block.parameters} == {
        "REVISION": "A",
        "PART_NUMBER": "BRK-100",
        "TITLE": "Bracket",
    }
    assert all(p.editable for p in title_block.parameters)
    parameters = {p.name: p for p in by_id["parameters"].parameters}
    # Height has no plain value, so it is not listed (nothing to show or edit).
    assert set(parameters) == {"Width", "d1"}
    assert (parameters["Width"].value, parameters["Width"].unit) == (50.0, None)
    assert parameters["Width"].editable


def test_title_block_ignores_tags_and_values_autocad_cannot_take():
    metadata = autocad_metadata()
    metadata["native"]["title_block"] = {"BAD TAG": "x", "NOTE": "two\nlines", "REV": "B"}
    [title_block] = [f for f in inspect(metadata).features if f.id == "title-block"]
    assert [p.name for p in title_block.parameters] == ["REV"]


def test_attribute_change_resolves_and_describes():
    inspection = inspect()
    request = CADAttributeChangeRequest(attribute="revision", text="B")
    assert resolve_attribute_change(request, inspection) == ("REVISION", "A")
    assert parameter_label(inspection, "title-block", "REVISION") == "Title block REVISION"
    assert (
        describe_change(inspection, "title-block", "REVISION", "A", "B", None)
        == 'Change title block REVISION from "A" to "B"'
    )
    assert (
        describe_change(inspection, "title-block", "REVISION", "", "B", None)
        == 'Change title block REVISION from (empty) to "B"'
    )
    for bad, message in (
        (CADAttributeChangeRequest(attribute="CHECKED_BY", text="JS"), "no attribute named"),
        (CADAttributeChangeRequest(attribute="REVISION", text=" A "), "already reads"),
    ):
        with pytest.raises(ValueError, match=message):
            resolve_attribute_change(bad, inspection)
    without = autocad_metadata()
    without["native"].pop("title_block")
    with pytest.raises(ValueError, match="no title block"):
        resolve_attribute_change(request, inspect(without))


def test_attribute_requests_refuse_tags_with_spaces_and_multiline_text():
    with pytest.raises(ValidationError):
        CADAttributeChangeRequest(attribute="DRAWN BY", text="JS")
    with pytest.raises(ValidationError):
        CADAttributeChangeRequest(attribute="NOTE", text="a\nb")
    with pytest.raises(ValidationError):
        CADAttributeChangeRequest(target_id="parameters", attribute="REV", text="B")
    assert CADAttributeChangeRequest(attribute="REV", text="").text == ""


def test_unitless_parameter_change():
    inspection = inspect()
    request = CADParameterChangeRequest(target_id="parameters", parameter="Width", value=60)
    assert resolve_parameter_change(request, inspection) == (
        "PARAMETERS",
        50.0,
        None,
        "parameter.set_value",
    )
    assert (
        describe_change(inspection, "parameters", "Width", 50.0, 60.0, None)
        == "Change parameter Width from 50 to 60"
    )
    with pytest.raises(ValueError, match="unit does not match"):
        resolve_parameter_change(
            CADParameterChangeRequest(
                target_id="parameters", parameter="Width", value=60, unit="mm"
            ),
            inspection,
        )
    with pytest.raises(ValueError, match="no parameter named Height"):
        resolve_parameter_change(
            CADParameterChangeRequest(target_id="parameters", parameter="Height", value=30),
            inspection,
        )


def test_drawing_reports_may_have_no_solids():
    report = {
        "output_sha256": "x",
        "feature_errors": [],
        "requested_postconditions_passed": True,
        "geometry": {"all_shapes_valid": True, "solid_count": 0},
    }
    validate_native_report({**report, "document_kind": "drawing"}, "x")
    with pytest.raises(RuntimeError, match="geometry"):
        validate_native_report(report, "x")
    with pytest.raises(RuntimeError, match="geometry"):
        validate_native_report(
            {**report, "document_kind": "drawing", "geometry": {"all_shapes_valid": False}}, "x"
        )


@pytest.mark.parametrize(
    ("filename", "kinds", "expected"),
    [
        ("Sheet.dwg", ["part", "drawing"], "drawing"),
        ("Sheet.DWG", ["part", "drawing"], "drawing"),
        ("Sheet.DFT", ["part", "drawing"], "drawing"),
        ("Bracket.psm", ["part", "drawing"], "part"),
        ("Bracket.ipt", ["part"], "part"),
        ("Bracket.FCStd", ["part", "drawing"], "part"),
        ("Sheet.dwg", ["drawing"], "drawing"),
    ],
)
def test_edit_jobs_send_the_document_kind(monkeypatch, filename, kinds, expected):
    sent = {}
    monkeypatch.setattr(
        "modelryx.cad.execution.convert_remote",
        lambda source, workspace, output, settings, job, kind, *a, **k: sent.update(kind=kind),
    )
    worker = {"url": "http://w", "capabilities": {"editing": {**EDITING, "documentKinds": kinds}}}
    run_remote_edit(worker, {}, Path("/tmp") / filename, None, None, None, lambda: None)
    assert sent["kind"] == expected


def test_assistant_arguments_take_title_block_text():
    item, revision = uuid.uuid4(), uuid.uuid4()
    args = EditCADArguments(
        item_id=item, revision_id=revision, target_id="title-block", parameter="REV", text="B"
    )
    assert args.text == "B"
    for bad in (
        dict(target_id="parameters", parameter="REV", text="B"),
        dict(target_id="title-block", parameter="REV", text="B", value=2),
        dict(target_id="title-block", text="B"),
        dict(target_id="title-block", parameter="REV", text="a\nb"),
    ):
        with pytest.raises(ValidationError):
            EditCADArguments(item_id=item, revision_id=revision, **bad)


# ---- end to end through the editing API ---------------------------------------------------


AUTOCAD_WORKER = {
    "id": "autocad",
    "url": "http://autocad.invalid",
    "enabled": True,
    "capabilities": {
        "cadSystem": "autocad",
        "workerVersion": "1.0.0",
        "outputRoles": ["native-snapshot", "part-metadata", "model-preview", "glb"]
        + ["edited-source", "edit-report"],
        "editing": EDITING,
    },
}


def edited_metadata() -> dict:
    value = valid_metadata()
    value["source"].update(system="autocad", worker="modelryx-autocad")
    value["native"] = autocad_native("B")
    return value


@pytest.fixture
def autocad_editing(monkeypatch):
    from modelryx.api import cad
    from modelryx.cad import registry

    monkeypatch.setattr(registry, "editing_workers", lambda *_: [AUTOCAD_WORKER])

    def inspection(db, revision):
        native = cad._current_native_file(db, revision)
        return inspect_metadata_snapshot(
            from_v1(autocad_metadata()),
            revision_id=str(revision.id),
            source_sha256=native.sha256 if native else None,
        )

    monkeypatch.setattr(cad, "_revision_inspection", inspection)
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"cad_editing_enabled": True}
    )
    yield
    app.dependency_overrides.pop(get_settings, None)


def test_title_block_edit_of_a_drawing_end_to_end(autocad_editing, monkeypatch):
    committed = commit_item(
        client,
        item_number=f"ACAD-EDIT-{uuid.uuid4().hex[:6]}",
        name="Bracket drawing",
        files=[("Sheet.dwg", b"AC1032 drawing " + uuid.uuid4().bytes)],
        cad_system="autocad",
        native_format="DWG",
    )
    revision_id = committed["revision_id"]
    with SessionLocal() as db:
        # The revision's own file is an AutoCAD drawing, not a CAD model.
        file = db.scalar(
            select(ArtifactFile).where(ArtifactFile.revision_id == uuid.UUID(revision_id))
        )
        db.get(Artifact, file.artifact_id).artifact_type = "DRAWING"
        db.commit()

    session = client.post(
        f"/api/v1/item-revisions/{revision_id}/cad-sessions",
        headers=AUTH,
        json={"worker_id": "autocad"},
    )
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]
    unknown = client.post(
        f"/api/v1/cad-sessions/{session_id}/plans",
        headers=AUTH,
        json={"attribute": "CHECKED_BY", "text": "JS"},
    )
    assert unknown.status_code == 422 and "no attribute named CHECKED_BY" in unknown.text
    plan = client.post(
        f"/api/v1/cad-sessions/{session_id}/plans",
        headers=AUTH,
        json={"attribute": "REVISION", "text": "B"},
    )
    assert plan.status_code == 201, plan.text
    assert plan.json()["operation"] == "attribute.set_value"
    assert plan.json()["preview"]["summary"] == 'Change title block REVISION from "A" to "B"'
    confirmed = client.post(
        f"/api/v1/cad-plans/{plan.json()['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"acad-{uuid.uuid4().hex}"},
    )
    assert confirmed.status_code == 200, confirmed.text

    from modelryx.cad import execution as service

    sent = {}

    def edit(worker, plan, native, package, settings, job, check_cancelled):
        sent.update(plan=plan, worker=worker["id"], source=native.name)
        edited = package.parent / "edited-source.native"
        edited.write_bytes(b"AC1032 edited drawing")
        (package.parent / "edit-report.json").write_text(
            json.dumps(
                {
                    "output_sha256": hashlib.sha256(edited.read_bytes()).hexdigest(),
                    "requested_postconditions_passed": True,
                    "feature_errors": [],
                    "document_kind": "drawing",
                    "geometry": {"all_shapes_valid": True, "solid_count": 0},
                    "observed_before": "A",
                    "observed_after": "B",
                    "saved_value": "B",
                }
            )
        )
        package.with_suffix(".cad-raw-metadata.json").write_text("{}")
        package.with_suffix(".part-metadata.json").write_text(json.dumps(edited_metadata()))
        (package.parent / "model-preview.json").write_text(json.dumps(PREVIEW))

    monkeypatch.setattr(service, "run_remote_edit", edit)
    monkeypatch.setattr(
        processing,
        "read_worker_metadata_sidecars",
        lambda package: ({}, from_v1(edited_metadata())),
    )
    execution_id = confirmed.json()["id"]
    with SessionLocal() as db:
        execution = db.get(CADExecution, uuid.UUID(execution_id))
        job = db.get(ProcessingJob, execution.processing_job_id)
        job.state = "RUNNING"
        db.commit()
        process_cad_execution(db, job, get_settings())
    assert (sent["worker"], sent["source"]) == ("autocad", "Sheet.dwg")
    assert {k: sent["plan"][k] for k in ("operation", "target_id", "parameter")} == {
        "operation": "attribute.set_value",
        "target_id": "title-block",
        "parameter": "REVISION",
    }
    assert (sent["plan"]["expected_value"], sent["plan"]["new_value"]) == ("A", "B")
    assert "unit" not in sent["plan"]
    with SessionLocal() as db:
        execution = db.get(CADExecution, uuid.UUID(execution_id))
        assert execution.status == "SUCCEEDED", execution.error_json

    commit_plan = client.post(f"/api/v1/cad-sessions/{session_id}/commit-plans", headers=AUTH)
    assert commit_plan.status_code == 201, commit_plan.text
    commit = client.post(
        f"/api/v1/cad-commit-plans/{commit_plan.json()['id']}/confirm",
        headers=AUTH,
        json={
            "confirmed": True,
            "operation": "NEW_REVISION",
            "revision_code": commit_plan.json()["revision_code"],
            "idempotency_key": f"acad-commit-{uuid.uuid4().hex}",
        },
    )
    assert commit.status_code == 200, commit.text
    new_revision = uuid.UUID(commit.json()["revision_id"])
    with SessionLocal() as db:
        native = db.scalar(
            select(ArtifactFile).where(
                ArtifactFile.revision_id == new_revision, ArtifactFile.kind == "NATIVE"
            )
        )
        assert native.original_filename == "Sheet.dwg"
        # The edited drawing stays a drawing in the new revision.
        assert db.get(Artifact, native.artifact_id).artifact_type == "DRAWING"
        assert db.get(Revision, new_revision).cad_system == "autocad"
