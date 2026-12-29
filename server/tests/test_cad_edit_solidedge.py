"""Editing a Solid Edge drawing that is stored in one package with the models it shows.

Solid Edge cannot save the drawing safely without them, so an edit sends them along and the new
revision keeps them. Everything here runs without Solid Edge.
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
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Artifact, ArtifactFile, CADExecution, ProcessingJob
from modelryx.services import processing
from modelryx.services.artifact_content import current_artifact_files
from modelryx.services.storage import get_storage
from part_metadata_samples import from_v1
from sqlalchemy import select
from test_cad_edit_autocad import AUTOCAD_WORKER, PREVIEW, autocad_metadata, edited_metadata

client = TestClient(app)
WORKER = {
    **AUTOCAD_WORKER,
    "id": "solidedge",
    "capabilities": {
        **AUTOCAD_WORKER["capabilities"],
        "cadSystem": "solidedge",
        "sourceExtensions": [".par", ".psm", ".asm", ".dft"],
    },
}


@pytest.fixture
def solidedge_editing(monkeypatch):
    from modelryx.api import cad
    from modelryx.cad import registry

    monkeypatch.setattr(registry, "editing_workers", lambda *_: [WORKER])
    monkeypatch.setattr(
        cad,
        "_revision_inspection",
        lambda db, revision: inspect_metadata_snapshot(
            from_v1(autocad_metadata()),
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


def drawing_with_models(suffix: str = "dft") -> tuple[uuid.UUID, dict[str, bytes]]:
    """A committed drawing package, as the check-in page stores an uploaded folder."""
    files = {
        f"Drawings/Sheet.{suffix}": b"drawing " + uuid.uuid4().bytes,
        "Parts/Bracket.par": b"bracket " + uuid.uuid4().bytes,
        "Parts/Pin.par": b"pin " + uuid.uuid4().bytes,
    }
    [root, *models] = files
    committed = commit_item(
        client,
        item_number=f"SE-EDIT-{uuid.uuid4().hex[:6]}",
        name="Bracket drawing",
        files=[(root, files[root])],
        cad_system="solidedge",
        native_format=suffix.upper(),
    )
    revision_id = uuid.UUID(committed["revision_id"])
    storage = get_storage(get_settings())
    with SessionLocal() as db:
        drawing = db.scalar(select(ArtifactFile).where(ArtifactFile.revision_id == revision_id))
        drawing.reference_name = root
        db.get(Artifact, drawing.artifact_id).artifact_type = "DRAWING"
        for path in models:
            key = f"tests/{uuid.uuid4()}/{path}"
            storage.put_bytes(key, files[path])
            db.add(
                ArtifactFile(
                    artifact_id=drawing.artifact_id,
                    reference_name=path,
                    role="SECONDARY",
                    revision_id=revision_id,
                    kind="NATIVE",
                    storage_key=key,
                    original_filename=path.rsplit("/", 1)[-1],
                    mime_type="application/octet-stream",
                    byte_size=len(files[path]),
                    sha256=hashlib.sha256(files[path]).hexdigest(),
                    state="VERIFIED",
                )
            )
        db.commit()
    return revision_id, files


def start_edit(revision_id: uuid.UUID) -> tuple[str, uuid.UUID]:
    session = client.post(
        f"/api/v1/item-revisions/{revision_id}/cad-sessions",
        headers=AUTH,
        json={"worker_id": "solidedge"},
    )
    assert session.status_code == 201, session.text
    plan = client.post(
        f"/api/v1/cad-sessions/{session.json()['id']}/plans",
        headers=AUTH,
        json={"attribute": "REVISION", "text": "B"},
    )
    assert plan.status_code == 201, plan.text
    confirmed = client.post(
        f"/api/v1/cad-plans/{plan.json()['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"se-{uuid.uuid4().hex}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    return session.json()["id"], uuid.UUID(confirmed.json()["id"])


def run_edit(monkeypatch, execution_id: uuid.UUID, edited: bytes) -> dict:
    """Run the edit job; returns what the worker was sent."""
    sent = {}

    def convert(source, workspace, output, settings, job, kind, *_args, **_kwargs):
        sent.update(
            kind=kind,
            root=source.relative_to(workspace).as_posix(),
            files={
                path.relative_to(workspace).as_posix(): path.read_bytes()
                for path in workspace.rglob("*")
                if path.is_file()
            },
        )
        report = {
            "output_sha256": hashlib.sha256(edited).hexdigest(),
            "requested_postconditions_passed": True,
            "feature_errors": [],
            "document_kind": "drawing",
            "geometry": {"all_shapes_valid": True, "solid_count": 0},
            "observed_before": "A",
            "observed_after": "B",
            "saved_value": "B",
        }
        (output.parent / "edited-source.native").write_bytes(edited)
        (output.parent / "edit-report.json").write_text(json.dumps(report))
        output.with_suffix(".cad-raw-metadata.json").write_text("{}")
        output.with_suffix(".part-metadata.json").write_text(json.dumps(edited_metadata()))
        (output.parent / "model-preview.json").write_text(json.dumps(PREVIEW))

    monkeypatch.setattr("modelryx.cad.execution.convert_remote", convert)
    monkeypatch.setattr(
        processing,
        "read_worker_metadata_sidecars",
        lambda package: ({}, from_v1(edited_metadata())),
    )
    with SessionLocal() as db:
        execution = db.get(CADExecution, execution_id)
        job = db.get(ProcessingJob, execution.processing_job_id)
        job.state = "RUNNING"
        db.commit()
        process_cad_execution(db, job, get_settings())
    return sent


def commit_edit(session_id: str) -> uuid.UUID:
    plan = client.post(f"/api/v1/cad-sessions/{session_id}/commit-plans", headers=AUTH)
    assert plan.status_code == 201, plan.text
    commit = client.post(
        f"/api/v1/cad-commit-plans/{plan.json()['id']}/confirm",
        headers=AUTH,
        json={
            "confirmed": True,
            "operation": "NEW_REVISION",
            "revision_code": plan.json()["revision_code"],
            "idempotency_key": f"se-commit-{uuid.uuid4().hex}",
        },
    )
    assert commit.status_code == 200, commit.text
    return uuid.UUID(commit.json()["revision_id"])


def test_linked_models_go_with_the_drawing_and_stay_with_it(solidedge_editing, monkeypatch):
    revision_id, files = drawing_with_models()
    storage = get_storage(get_settings())
    # The second round edits the revision that the first one made.
    for edited in (b"edited once", b"edited twice"):
        session_id, execution_id = start_edit(revision_id)
        sent = run_edit(monkeypatch, execution_id, edited)
        assert sent == {"kind": "drawing", "root": "Drawings/Sheet.dft", "files": files}

        revision_id = commit_edit(session_id)
        files = {**files, "Drawings/Sheet.dft": edited}
        with SessionLocal() as db:
            stored = current_artifact_files(db, revision_id, artifact_types={"DRAWING"})
            assert {f.reference_name: storage.read_bytes(f.storage_key) for f in stored} == files
            assert [f.reference_name for f in stored if f.role == "PRIMARY"] == [
                "Drawings/Sheet.dft"
            ]
            assert len({f.artifact_id for f in stored}) == 1


def test_a_changed_linked_model_stops_the_edit(solidedge_editing, monkeypatch):
    revision_id, _ = drawing_with_models()
    _, execution_id = start_edit(revision_id)
    with SessionLocal() as db:
        model = db.scalar(
            select(ArtifactFile).where(
                ArtifactFile.revision_id == revision_id,
                ArtifactFile.reference_name == "Parts/Pin.par",
            )
        )
        get_storage(get_settings()).put_bytes(model.storage_key, b"something else")
    with pytest.raises(RuntimeError, match="Linked file failed verification: Pin.par"):
        run_edit(monkeypatch, execution_id, b"never made")


def test_other_drawings_are_still_sent_alone(solidedge_editing, monkeypatch):
    revision_id, files = drawing_with_models("dwg")
    _, execution_id = start_edit(revision_id)
    sent = run_edit(monkeypatch, execution_id, b"edited")
    assert sent["files"] == {"Sheet.dwg": files["Drawings/Sheet.dwg"]}
