"""L4 edit_cad_parameter: Ask Modelryx prepares a CAD edit; the CAD worker runs it only after
the user confirms, and the result is saved only after a second confirmation."""

import uuid

import pytest
from artifact_helpers import commit_item
from fastapi.testclient import TestClient
from modelryx.actions.audit_check import unconfirmed_writes
from modelryx.api.main import app
from modelryx.cad.inspection import inspect_metadata_snapshot
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    CADExecution,
    CADOperationPlan,
    CADSession,
    ProcessingJob,
)
from part_metadata_samples import from_v1
from sqlalchemy import select
from test_ai_controlled_actions import confirm, propose
from test_assistant_actions import ask, model  # noqa: F401 - model is a fixture
from test_cad_edit_parameters import plate_metadata

client = TestClient(app)


def fake_freecad_editing(monkeypatch):
    """A FreeCAD editing worker and the plate's inspection, without a real worker."""
    from modelryx.api import cad
    from modelryx.cad import registry

    freecad = {
        "id": "freecad",
        "url": "http://127.0.0.1:9",
        "enabled": True,
        "capabilities": {
            "cadSystem": "FreeCAD",
            "workerVersion": "test",
            "editing": {
                "version": "1",
                "documentKinds": ["part"],
                "operations": [
                    "feature.parameter.set_value",
                    "sketch.constraint.set_value",
                    "material.set",
                ],
            },
        },
    }
    monkeypatch.setattr(registry, "editing_workers", lambda *_: [freecad])

    def inspection(db, revision):
        native = cad._current_native_file(db, revision)
        return inspect_metadata_snapshot(
            from_v1(plate_metadata()),
            revision_id=str(revision.id),
            source_sha256=native.sha256 if native else None,
        )

    monkeypatch.setattr(cad, "_revision_inspection", inspection)


@pytest.fixture
def cad_editing(monkeypatch):
    fake_freecad_editing(monkeypatch)
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"cad_editing_enabled": True}
    )
    yield
    app.dependency_overrides.pop(get_settings, None)


def plate():
    return commit_item(
        client,
        item_number=f"AI-CAD-{uuid.uuid4().hex[:6]}",
        name="AI edited plate",
        files=[("Plate.FCStd", b"FCStd plate for AI edit " + uuid.uuid4().bytes)],
    )


def edit_args(committed, **change):
    return {"item_id": committed["item_id"], "revision_id": committed["revision_id"], **change}


def sessions_for(revision_id):
    with SessionLocal() as db:
        return list(
            db.scalars(select(CADSession).where(CADSession.revision_id == uuid.UUID(revision_id)))
        )


def test_cad_edit_runs_only_after_confirmation(cad_editing):
    committed = plate()
    response = propose(
        "edit_cad_parameter",
        edit_args(committed, target_id="Pad", parameter="length_mm", value=12, unit="mm"),
    )
    assert response.status_code == 201, response.text
    proposal = response.json()
    preview = proposal["preview"]
    assert preview["summary"].startswith("Change Pad Length from 8 mm to 12 mm on AI-CAD-")
    assert preview["changes"] == {"Pad Length": {"before": "8 mm", "after": "12 mm"}}
    assert "Nothing is saved to the revision" in preview["persistent_change"]
    # Proposing opened no CAD session and queued nothing.
    assert sessions_for(committed["revision_id"]) == []

    execution = confirm(proposal["id"])
    assert execution.status_code == 200, execution.text
    body = execution.json()
    assert body["status"] == "SUCCEEDED", body
    result = body["result"]
    assert result["status"] == "APPLYING"
    assert result["follow_path"].endswith("?section=cad-edit")
    [session] = sessions_for(committed["revision_id"])
    assert session.status == "EXECUTING" and str(session.id) == result["session_id"]
    with SessionLocal() as db:
        plan = db.scalar(select(CADOperationPlan).where(CADOperationPlan.session_id == session.id))
        assert (plan.status, plan.parameter, plan.new_value_json) == (
            "CONFIRMED",
            "length_mm",
            {"value": 12.0},
        )
        cad_execution = db.get(CADExecution, uuid.UUID(result["execution_id"]))
        job = db.get(ProcessingJob, cad_execution.processing_job_id)
        assert job.type == "CAD_SESSION_EXECUTE"
        audits = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action.in_(
                        ["cad_session.created", "cad_plan.proposed", "cad_plan.confirmed"]
                    ),
                    AuditLog.details_json["ai_action_proposal_id"].astext == proposal["id"],
                )
            )
        )
        assert {row.action for row in audits} == {
            "cad_session.created",
            "cad_plan.proposed",
            "cad_plan.confirmed",
        }
        report = unconfirmed_writes(db)
    assert [row for row in report["unconfirmed"] if row["proposal_id"] == proposal["id"]] == []


def test_cad_edit_proposals_follow_the_edit_panel_rules(cad_editing):
    committed = plate()
    through_all = propose(
        "edit_cad_parameter",
        edit_args(committed, target_id="Pocket", parameter="depth_mm", value=3),
    )
    assert through_all.status_code == 422
    assert "does not drive Pocket" in through_all.json()["detail"]
    both = propose(
        "edit_cad_parameter",
        edit_args(committed, target_id="Pad", parameter="length_mm", value=9, material="Steel"),
    )
    assert both.status_code == 422
    material = propose("edit_cad_parameter", edit_args(committed, material="Steel"))
    assert material.status_code == 201, material.text
    assert material.json()["preview"]["changes"] == {"Material": {"before": None, "after": "Steel"}}
    # A second edit while one is running is refused, and the first proposal goes stale
    # rather than opening a second session.
    first = propose(
        "edit_cad_parameter",
        edit_args(committed, target_id="HoleSketch", parameter="Constraints[0]", value=12),
    )
    assert confirm(first.json()["id"]).json()["status"] == "SUCCEEDED"
    assert confirm(material.json()["id"]).status_code == 409
    again = propose("edit_cad_parameter", edit_args(committed, material="Steel"))
    assert again.status_code == 409
    assert len(sessions_for(committed["revision_id"])) == 1


def test_cad_edit_is_refused_while_editing_is_off():
    committed = plate()
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"cad_editing_enabled": False}
    )
    try:
        response = propose("edit_cad_parameter", edit_args(committed, material="Steel"))
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert response.status_code == 422
    assert "CAD editing is turned off" in response.json()["detail"]


def test_ask_modelryx_offers_cad_tools_only_when_editing_is_on():
    from modelryx.assistant.tools import EngineeringToolRegistry
    from modelryx.core.auth import Principal

    designer = Principal("s", "s", ("designer",))
    with SessionLocal() as db:
        for enabled in (False, True):
            settings = get_settings().model_copy(
                update={"cad_editing_enabled": enabled, "ai_assistant_actions_enabled": True}
            )
            registry = EngineeringToolRegistry(db, designer, settings)
            registry.enable_proposals("r")
            offered = {"get_cad_parameters", "propose_cad_edit"} <= set(registry.tools)
            assert offered is enabled


def test_ask_modelryx_reads_dimensions_and_prepares_the_edit(model, monkeypatch):  # noqa: F811
    fake_freecad_editing(monkeypatch)
    committed = plate()
    ids = {"item_id": committed["item_id"], "revision_id": committed["revision_id"]}
    adapter = model(
        [("get_cad_parameters", ids)],
        [
            (
                "propose_cad_edit",
                {**ids, "target_id": "Pad", "parameter": "length_mm", "value": 12, "unit": "mm"},
            )
        ],
        "The pad length change to 12 mm is prepared [T2]; press Confirm to apply it.",
        cad_editing_enabled=True,
        ai_assistant_actions_enabled=True,
    )
    body = ask("Change the pad length of this plate to 12 mm", context={"item": ids})
    assert body["intent"] == "TOOL_ASSISTED"
    assert {"get_cad_parameters", "propose_cad_edit"} <= adapter.tools[0]
    assert "Call get_cad_parameters first" in adapter.systems[0]
    [proposal] = body["proposals"]
    assert proposal["tool_name"] == "edit_cad_parameter"
    assert proposal["preview"]["changes"] == {"Pad Length": {"before": "8 mm", "after": "12 mm"}}
    # Preparing it opened no CAD session.
    assert sessions_for(committed["revision_id"]) == []
