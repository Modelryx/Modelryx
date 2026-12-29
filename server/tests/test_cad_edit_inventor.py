"""Controlled editing on a native-contract worker (Inventor): named parameters and material.

Inventor reports its Parameters table in ``native.parameters`` with ``edit_value``/``edit_unit``
and an ``editable`` flag, and returns the conversion as separate output roles (no Modelryx preview
package) plus the edit outputs. Everything here runs without Inventor.
"""

import hashlib
import json
import uuid

import httpx
import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.cad.execution import process_cad_execution
from modelryx.cad.inspection import inspect_metadata_snapshot
from modelryx.cad.models import CADParameterChangeRequest
from modelryx.cad.plans import describe_change, resolve_parameter_change
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import CADExecution, ProcessingJob, Revision
from modelryx.services import processing
from modelryx.services.artifact_content import current_artifact_files
from modelryx.services.cad_remote import convert_remote
from modelryx.services.external_workers import validate_editing_capabilities
from part_metadata_samples import from_v1
from test_metadata_schema import valid_metadata

client = TestClient(app)
SHA = "b" * 64
EDITING = {
    "version": "1",
    "documentKinds": ["part"],
    "operations": ["material.set", "parameter.set_value"],
}
NATIVE_ROLES = ["native-snapshot", "part-metadata", "model-preview", "glb", "step"]
PREVIEW = {
    "schemaVersion": 1,
    "rootOccurrenceId": "inventor-root",
    "items": [
        {"occurrenceId": "inventor-root", "partId": "root", "name": "Bracket", "nodeType": "part"}
    ],
}


def inventor_metadata(thickness: float = 8.0) -> dict:
    """The parts of an Inventor part-metadata document that editing reads."""
    return {
        "source": {"system": "inventor", "worker": "modelryx-inventor-worker"},
        "features": {
            "items": [
                {
                    "persistent_id": "Extrusion1",
                    "name": "Extrusion1",
                    "type": "EXTRUSION",
                    "properties": {"suppressed": False, "healthy": True},
                }
            ]
        },
        "native": {
            "parameters": [
                {
                    "name": "Thickness",
                    "expression": f"{thickness:g} mm",
                    "value": thickness / 10,
                    "unit": "mm",
                    "is_key": True,
                    "is_user_parameter": True,
                    "parameter_type": "user",
                    "edit_value": thickness,
                    "edit_unit": "mm",
                    "editable": True,
                },
                {
                    "name": "Angle",
                    "expression": "30 deg",
                    "value": 0.5236,
                    "unit": "deg",
                    "is_key": False,
                    "is_user_parameter": False,
                    "parameter_type": "model",
                    "edit_value": 30.0,
                    "edit_unit": "deg",
                    "editable": True,
                },
                {
                    "name": "d3",
                    "expression": "Thickness * 2",
                    "value": 1.6,
                    "unit": "mm",
                    "is_key": False,
                    "is_user_parameter": False,
                    "parameter_type": "model",
                    "edit_value": 16.0,
                    "edit_unit": "mm",
                    "editable": False,
                },
                # Unitless parameters carry no edit value and are not offered.
                {
                    "name": "Count",
                    "expression": "4 ul",
                    "value": 4,
                    "unit": "ul",
                    "parameter_type": "user",
                },
            ]
        },
        "physical": {"material": {"name": "Steel"}},
        "geometry": {"shape": {"volume_mm3": 1000.0}, "topology": {"solid_count": 1}},
    }


def inspect(metadata=None):
    return inspect_metadata_snapshot(
        from_v1(metadata or inventor_metadata()),
        revision_id=str(uuid.uuid4()), source_sha256=SHA
    )


def test_editing_capabilities_accept_named_parameters():
    assert validate_editing_capabilities(EDITING, ["part", "assembly", "drawing"]) == EDITING


def test_inventor_parameters_become_one_editable_target():
    inspection = inspect()
    [parameters] = [f for f in inspection.features if f.id == "parameters"]
    assert parameters.type == "PARAMETERS" and parameters.name == "Parameters"
    by_name = {p.name: p for p in parameters.parameters}
    assert set(by_name) == {"Thickness", "Angle", "d3"}
    assert (by_name["Thickness"].value, by_name["Thickness"].unit) == (8.0, "mm")
    assert by_name["Thickness"].editable and by_name["Angle"].editable
    assert not by_name["d3"].editable
    assert by_name["Thickness"].label == "Thickness"
    # The feature tree is still there, and nothing else is offered for Inventor features.
    assert [f.id for f in inspection.features] == ["Extrusion1", "parameters"]
    assert not any(
        p.editable for f in inspection.features if f.id != "parameters" for p in f.parameters
    )
    assert inspection.material == "Steel"


def test_parameter_change_resolves_to_parameter_set_value():
    inspection = inspect()
    request = CADParameterChangeRequest(target_id="parameters", parameter="Thickness", value=10)
    assert resolve_parameter_change(request, inspection) == (
        "PARAMETERS",
        8.0,
        "mm",
        "parameter.set_value",
    )
    assert describe_change(inspection, "parameters", "Thickness", 8.0, 10.0, "mm") == (
        "Change parameter Thickness from 8 mm to 10 mm"
    )
    angle = CADParameterChangeRequest(
        target_id="parameters", parameter="Angle", value=45, unit="deg"
    )
    assert resolve_parameter_change(angle, inspection)[2] == "deg"
    for bad, message in (
        (dict(parameter="d3", value=20), "set by a relation"),
        (dict(parameter="Count", value=5), "no parameter named Count"),
        (dict(parameter="Thickness", value=8), "already current"),
        (dict(parameter="Thickness", value=10, unit="deg"), "unit does not match"),
    ):
        with pytest.raises(ValueError, match=message):
            resolve_parameter_change(
                CADParameterChangeRequest(target_id="parameters", **bad), inspection
            )


def native_worker(monkeypatch, sent, *, glb=True, pmi=False, editing=EDITING):
    """An Inventor-style worker: separate conversion roles, edit outputs, no preview package."""
    contents = {
        "native-snapshot": b'{"document_type": "part"}',
        "part-metadata": json.dumps(inventor_metadata(10)).encode(),
        "model-preview": json.dumps(PREVIEW).encode(),
        "edited-source": b"edited inventor part",
        "edit-report": b'{"output_sha256": "x"}',
    }
    if glb:
        contents["glb"] = b"glTF-test"
    if pmi:
        contents["pmi"] = b"glTF-pictures"
    media = {
        "native-snapshot": "application/json",
        "part-metadata": "application/json",
        "model-preview": "application/json",
        "glb": "model/gltf-binary",
        "pmi": "model/gltf-binary",
        "edited-source": "application/octet-stream",
        "edit-report": "application/json",
    }

    def handle(request):
        if request.url.path == "/api/v1/capabilities":
            return httpx.Response(
                200,
                json={
                    "contractVersion": "1.0",
                    "cadSystem": "inventor",
                    "adapterVersion": "1.2.3",
                    "documentKinds": ["part", "assembly", "drawing"],
                    "outputRoles": NATIVE_ROLES
                    + ["edited-source", "edit-report"]
                    + (["pmi"] if pmi else []),
                    **({"editing": editing} if editing else {}),
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            body = request.read()
            start = body.index(b'{"contractVersion"')
            sent.update(json.loads(body[start : body.index(b"\r\n--", start)]))
            return httpx.Response(202, json={})
        if "/outputs/" in request.url.path:
            return httpx.Response(200, content=contents[request.url.path.rsplit("/", 1)[-1]])
        produced = {
            r: c
            for r, c in contents.items()
            if r in sent["requiredOutputs"] or r in sent["preferredOutputs"]
        }
        warnings = [] if glb else ["Preferred output 'glb' was not produced."]
        result = {
            **{k: sent[k] for k in ("contractVersion", "jobId", "attempt", "cadSystem")},
            "configuration": None,
            "sourceSha256": sent["source"]["sha256"],
            "adapterVersion": "1.2.3",
            "status": "partial" if warnings else "complete",
            "warnings": warnings,
            "outputs": [
                {
                    "role": role,
                    "mediaType": media[role],
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "downloadUrl": f"/api/v1/jobs/{sent['jobId']}/outputs/{role}",
                    "provenance": {"generator": "test", "source_role": "native-snapshot"},
                }
                for role, content in produced.items()
            ],
        }
        return httpx.Response(
            200,
            json={
                "id": sent["jobId"],
                "state": "Partial" if warnings else "ReadyToPublish",
                "result": result,
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        "modelryx.services.cad_remote.httpx.Client",
        lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs),
    )


PLAN = {
    "operation": "parameter.set_value",
    "target_id": "parameters",
    "parameter": "Thickness",
    "expected_value": 8.0,
    "new_value": 10.0,
    "unit": "mm",
    "source_sha256": SHA,
}


def run_convert(tmp_path, plan):
    upload = tmp_path / "upload"
    upload.mkdir()
    (upload / "Bracket.ipt").write_bytes(b"inventor part")
    output = tmp_path / "preview.pfg"
    job = type("Job", (), {"id": uuid.uuid4(), "attempt_count": 1, "snapshot_id": uuid.uuid4()})
    convert_remote(
        upload / "Bracket.ipt",
        upload,
        output,
        Settings(internal_worker_key="secret", converter_version="test"),
        job,
        "part",
        lambda: None,
        lambda *_: None,
        endpoint="http://inventor",
        edit_plan=plan,
    )
    return tmp_path


@pytest.mark.parametrize("glb", [True, False])
def test_native_contract_edit_job_downloads_separate_outputs(tmp_path, monkeypatch, glb):
    sent = {}
    native_worker(monkeypatch, sent, glb=glb)
    out = run_convert(tmp_path, PLAN)
    assert sent["editPlan"] == PLAN and sent["cadSystem"] == "inventor"
    assert sent["requiredOutputs"] == [
        "native-snapshot",
        "part-metadata",
        "model-preview",
        "edited-source",
        "edit-report",
    ]
    assert sent["preferredOutputs"] == ["glb"]
    assert (out / "edited-source.native").read_bytes() == b"edited inventor part"
    assert json.loads((out / "model-preview.json").read_text()) == PREVIEW
    assert json.loads((out / "preview.part-metadata.json").read_text())["native"]
    assert (out / "preview.cad-raw-metadata.json").is_file()
    assert (out / "model.glb").is_file() is glb
    assert not (out / "preview.pfg").exists()


def test_an_edited_part_keeps_its_annotations(tmp_path, monkeypatch):
    sent = {}
    native_worker(monkeypatch, sent, pmi=True)
    out = run_convert(tmp_path, PLAN)
    assert sent["preferredOutputs"] == ["glb", "pmi"]
    assert (out / "pmi.glb").read_bytes() == b"glTF-pictures"


def test_native_contract_worker_is_not_used_for_plain_conversion(tmp_path, monkeypatch):
    sent = {}
    native_worker(monkeypatch, sent)
    with pytest.raises(RuntimeError, match="external worker job"):
        run_convert(tmp_path, None)
    assert sent == {}


def test_native_contract_worker_without_the_operation_is_refused(tmp_path, monkeypatch):
    sent = {}
    native_worker(monkeypatch, sent, editing={**EDITING, "operations": ["material.set"]})
    with pytest.raises(RuntimeError, match="does not offer this edit"):
        run_convert(tmp_path, PLAN)
    assert sent == {}


# ---- end to end through the editing API ---------------------------------------------------


INVENTOR_WORKER = {
    "id": "inventor",
    "url": "http://inventor.invalid",
    "enabled": True,
    "capabilities": {
        "cadSystem": "inventor",
        "workerVersion": "1.2.3",
        "outputRoles": NATIVE_ROLES + ["edited-source", "edit-report"],
        "editing": EDITING,
    },
}


def edited_metadata() -> dict:
    """Valid PartMetadata for the edited bracket, with Inventor's parameter table."""
    value = valid_metadata()
    value["source"].update(system="inventor", worker="modelryx-inventor-worker")
    value["geometry"]["shape"]["volume_mm3"] = 1250.0
    value["native"] = inventor_metadata(10)["native"]
    return value


@pytest.fixture
def inventor_editing(monkeypatch):
    from modelryx.api import cad
    from modelryx.cad import registry

    monkeypatch.setattr(registry, "editing_workers", lambda *_: [INVENTOR_WORKER])

    def inspection(db, revision):
        native = cad._current_native_file(db, revision)
        return inspect_metadata_snapshot(
            from_v1(inventor_metadata()),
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


GLB = b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")
PMI = [{"stable_id": "pmi-1", "type": "DIMENSION", "value": 10, "unit": "mm", "picture": "p1"}]


@pytest.mark.parametrize(
    "glb, pictures, operation",
    [
        (None, GLB, "NEW_REVISION"),
        (GLB, GLB, "NEW_REVISION"),
        (GLB, GLB, "NEW_VERSION"),
        # The model is complete without the pictures.
        (GLB, b"broken", "NEW_VERSION"),
    ],
)
def test_inventor_parameter_edit_end_to_end(
    inventor_editing, monkeypatch, glb, pictures, operation
):
    committed = commit_item(
        client,
        item_number=f"INV-EDIT-{uuid.uuid4().hex[:6]}",
        name="Inventor bracket",
        files=[("Bracket.FCStd", b"inventor bracket " + uuid.uuid4().bytes)],
    )
    revision_id = committed["revision_id"]
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(revision_id)).cad_system = "inventor"
        db.commit()

    session = client.post(
        f"/api/v1/item-revisions/{revision_id}/cad-sessions",
        headers=AUTH,
        json={"worker_id": "inventor"},
    )
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]
    refused = client.post(
        f"/api/v1/cad-sessions/{session_id}/plans",
        headers=AUTH,
        json={"target_id": "parameters", "parameter": "d3", "value": 20},
    )
    assert refused.status_code == 422 and "relation" in refused.text
    plan = client.post(
        f"/api/v1/cad-sessions/{session_id}/plans",
        headers=AUTH,
        json={"target_id": "parameters", "parameter": "Thickness", "value": 10, "unit": "mm"},
    )
    assert plan.status_code == 201, plan.text
    assert plan.json()["operation"] == "parameter.set_value"
    assert plan.json()["preview"]["summary"] == "Change parameter Thickness from 8 mm to 10 mm"
    confirmed = client.post(
        f"/api/v1/cad-plans/{plan.json()['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"inv-{uuid.uuid4().hex}"},
    )
    assert confirmed.status_code == 200, confirmed.text

    from modelryx.cad import execution as service

    sent = {}

    def edit(worker, plan, native, package, settings, job, check_cancelled):
        # What an Inventor worker returns: separate roles, and no GLB if its conversion failed.
        if glb:
            (package.parent / "model.glb").write_bytes(glb)
        (package.parent / "pmi.glb").write_bytes(pictures)
        sent.update(plan=plan, worker=worker["id"])
        edited = package.parent / "edited-source.native"
        edited.write_bytes(b"edited inventor part")
        (package.parent / "edit-report.json").write_text(
            json.dumps(
                {
                    "output_sha256": hashlib.sha256(edited.read_bytes()).hexdigest(),
                    "requested_postconditions_passed": True,
                    "feature_errors": [],
                    "geometry": {"all_shapes_valid": True, "solid_count": 1},
                    "observed_before": 8.0,
                    "observed_after": 10.0,
                }
            )
        )
        package.with_suffix(".cad-raw-metadata.json").write_text("{}")
        package.with_suffix(".part-metadata.json").write_text(
            json.dumps({**edited_metadata(), "pmi": PMI})
        )
        (package.parent / "model-preview.json").write_text(json.dumps(PREVIEW))

    monkeypatch.setattr(service, "run_remote_edit", edit)
    monkeypatch.setattr(
        processing,
        "read_worker_metadata_sidecars",
        lambda package: ({}, from_v1({**edited_metadata(), "pmi": PMI})),
    )
    execution_id = confirmed.json()["id"]
    with SessionLocal() as db:
        execution = db.get(CADExecution, uuid.UUID(execution_id))
        job = db.get(ProcessingJob, execution.processing_job_id)
        job.state = "RUNNING"
        db.commit()
        process_cad_execution(db, job, get_settings())
    assert sent["worker"] == "inventor"
    assert {k: sent["plan"][k] for k in ("operation", "target_id", "parameter", "unit")} == {
        "operation": "parameter.set_value",
        "target_id": "parameters",
        "parameter": "Thickness",
        "unit": "mm",
    }
    assert (sent["plan"]["expected_value"], sent["plan"]["new_value"]) == (8.0, 10.0)
    with SessionLocal() as db:
        execution = db.get(CADExecution, uuid.UUID(execution_id))
        assert execution.status == "SUCCEEDED", execution.error_json
        artifacts = execution.result_json["artifacts"]
        shown = bool(glb) and pictures == GLB
        assert ("glb" in artifacts, "pmi" in artifacts) == (bool(glb), shown)
        assert execution.result_json["diagnostics"] == ({} if glb else {"glb": "not produced"})
        assert execution.result_json["comparison"]["changed"]["volume_mm3"]["after"] == 1250.0

    commit_plan = client.post(f"/api/v1/cad-sessions/{session_id}/commit-plans", headers=AUTH)
    assert commit_plan.status_code == 201, commit_plan.text
    commit = client.post(
        f"/api/v1/cad-commit-plans/{commit_plan.json()['id']}/confirm",
        headers=AUTH,
        json={
            "confirmed": True,
            "operation": operation,
            "revision_code": commit_plan.json()["revision_code"],
            "idempotency_key": f"inv-commit-{uuid.uuid4().hex}",
        },
    )
    assert commit.status_code == 200, commit.text
    new_revision = commit.json()["revision_id"]
    assert (new_revision == revision_id) is (operation == "NEW_VERSION")
    with SessionLocal() as db:
        files = sorted(
            (row.kind, row.original_filename)
            for row in current_artifact_files(db, uuid.UUID(new_revision))
        )
    assert files == sorted(
        [
            ("METADATA", "model-preview.json"),
            ("NATIVE", "Bracket.FCStd"),
            ("OTHER", "cad-raw-metadata.json"),
            ("OTHER", "part-metadata.json"),
            *([("GLB", "model.glb")] if glb else []),
            *([("OTHER", "pmi.glb")] if shown else []),
        ]
    )
    # The preview shows the dimensions of the edited part, not those from before or none.
    preview = client.get(f"/api/v1/revisions/{new_revision}/preview/pmi", headers=AUTH)
    pmi = from_v1({"pmi": PMI})["pmi"]
    assert preview.json() == {"annotations": pmi, "views": [], "pictures": shown}
