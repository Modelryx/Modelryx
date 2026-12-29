"""Released revisions, saved files and restricted components stay out of reach of later calls."""

import hashlib
import uuid

import artifact_helpers
import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Artifact,
    ArtifactFile,
    DuplicateCheck,
    ItemProject,
    Project,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshotArtifact,
    StagingFile,
    StagingSession,
)
from modelryx.services.artifact_content import current_artifact_files, latest_content_snapshot_id
from modelryx.services.staging_workflow import set_workflow
from modelryx.services.storage import get_storage
from sqlalchemy import select
from test_ai_feedback import identity
from test_cad_edit_solidedge import (  # noqa: F401 -- fixture
    drawing_with_models,
    run_edit,
    solidedge_editing,
    start_edit,
)

client = TestClient(app)


def item_of(revision_id: uuid.UUID) -> uuid.UUID:
    with SessionLocal() as db:
        return db.get(Revision, revision_id).part_id


def set_lifecycle(revision_id: uuid.UUID, state: str) -> None:
    with SessionLocal() as db:
        db.get(Revision, revision_id).lifecycle_state = state
        db.commit()


def plan_attachment(revision_id: uuid.UUID, content: bytes, name: str = "Certificate"):
    return client.post(
        f"/api/v1/items/{item_of(revision_id)}/attachments",
        headers=AUTH,
        json={
            "name": name,
            "filename": "certificate.pdf",
            "mime_type": "application/pdf",
            "byte_size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "scope": "REVISION",
            "revision_id": str(revision_id),
        },
    )


def send_attachment(planned, content: bytes):
    return client.put(
        planned.json()["versions"][0]["upload_url"],
        headers={**AUTH, "Content-Type": "application/pdf"},
        content=content,
    )


def attachment_names(revision_id: uuid.UUID) -> list[str]:
    response = client.get(
        f"/api/v1/items/{item_of(revision_id)}/revisions/{revision_id}/attachments", headers=AUTH
    )
    assert response.status_code == 200, response.text
    return [row["name"] for row in response.json()]


def add_artifact(revision_id: uuid.UUID, name: str, content: bytes, source_id=None) -> uuid.UUID:
    """Add a file to the current content: a drawing, or something made from ``source_id``."""
    key = f"t/{uuid.uuid4()}"
    get_storage(get_settings()).put_bytes(key, content)
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        artifact = Artifact(
            artifact_type="PDF" if source_id else "DRAWING",
            name=name,
            classification="DERIVED" if source_id else "AUTHORITATIVE",
            source="WORKER" if source_id else "USER",
            derived_from_artifact_id=source_id,
            state="READY",
            created_by=revision.created_by,
        )
        db.add(artifact)
        db.flush()
        relation = RevisionArtifactRelation(
            revision_id=revision_id,
            artifact_id=artifact.id,
            relation_type="REPRESENTATION" if source_id else "DRAWING",
            sequence=50,
            created_by=revision.created_by,
        )
        db.add(relation)
        db.add(
            ArtifactFile(
                artifact_id=artifact.id,
                revision_id=revision_id,
                reference_name="CONTENT",
                role="PRIMARY",
                kind="PDF" if source_id else "DRAWING",
                storage_key=key,
                original_filename=name,
                mime_type="application/octet-stream",
                byte_size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                state="VERIFIED",
            )
        )
        db.flush()
        db.add(
            RevisionContentSnapshotArtifact(
                snapshot_id=latest_content_snapshot_id(db, revision_id),
                relation_id=relation.id,
                sequence=50,
            )
        )
        db.commit()
        return artifact.id


def save_edit(session_id: str, operation: str):
    plan = client.post(f"/api/v1/cad-sessions/{session_id}/commit-plans", headers=AUTH)
    assert plan.status_code == 201, plan.text
    return client.post(
        f"/api/v1/cad-commit-plans/{plan.json()['id']}/confirm",
        headers=AUTH,
        json={
            "confirmed": True,
            "operation": operation,
            "revision_code": plan.json()["revision_code"],
            "idempotency_key": f"save-{uuid.uuid4().hex}",
        },
    )


# --- RV-01 -------------------------------------------------------------------------------------


def test_released_revision_refuses_additional_files(solidedge_editing):  # noqa: F811
    revision_id, _ = drawing_with_models()
    # Planned before the release, sent after it.
    late = plan_attachment(revision_id, b"late", "Late")
    assert late.status_code == 201, late.text
    set_lifecycle(revision_id, "RELEASED")
    assert plan_attachment(revision_id, b"new").status_code == 409
    assert send_attachment(late, b"late").status_code == 409
    assert attachment_names(revision_id) == []


def test_released_revision_refuses_a_cad_edit(solidedge_editing):  # noqa: F811
    revision_id, _ = drawing_with_models()
    set_lifecycle(revision_id, "RELEASED")
    response = client.post(
        f"/api/v1/item-revisions/{revision_id}/cad-sessions",
        headers=AUTH,
        json={"worker_id": "solidedge"},
    )
    assert response.status_code == 409
    assert "Released" in response.json()["detail"]


def test_edit_of_a_revision_released_meanwhile_only_becomes_a_new_revision(
    solidedge_editing,  # noqa: F811
    monkeypatch,
):
    revision_id, files = drawing_with_models()
    session_id, execution_id = start_edit(revision_id)
    run_edit(monkeypatch, execution_id, b"edited")
    set_lifecycle(revision_id, "RELEASED")
    refused = save_edit(session_id, "NEW_VERSION")
    assert refused.status_code == 409, refused.text
    saved = save_edit(session_id, "NEW_REVISION")
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision_id"] != str(revision_id)
    storage = get_storage(get_settings())
    with SessionLocal() as db:
        contents = [storage.read_bytes(f.storage_key) for f in current_artifact_files(
            db, revision_id, artifact_types={"DRAWING"})]
    assert sorted(contents) == sorted(files.values())


# --- RV-02 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["NEW_VERSION", "NEW_REVISION"])
@pytest.mark.parametrize("suffix", ["dft", "dwg"])
def test_saving_an_edit_keeps_the_other_files(
    solidedge_editing, monkeypatch, operation, suffix  # noqa: F811
):
    revision_id, files = drawing_with_models(suffix)
    planned = plan_attachment(revision_id, b"certificate " + revision_id.bytes)
    assert send_attachment(planned, b"certificate " + revision_id.bytes).status_code == 200
    with SessionLocal() as db:
        native = next(
            file
            for file in current_artifact_files(db, revision_id)
            if file.original_filename.endswith(suffix)
        )
        native_id = native.artifact_id
    second_id = add_artifact(revision_id, "second.dwg", b"second drawing")
    add_artifact(revision_id, "second.pdf", b"picture of the second", second_id)
    add_artifact(revision_id, "old.pdf", b"picture before the edit", native_id)

    session_id, execution_id = start_edit(revision_id)
    run_edit(monkeypatch, execution_id, b"edited")
    saved = save_edit(session_id, operation)
    assert saved.status_code == 200, saved.text
    saved_id = uuid.UUID(saved.json()["revision_id"])
    assert (saved_id == revision_id) == (operation == "NEW_VERSION")

    assert attachment_names(saved_id) == ["Certificate"]
    storage = get_storage(get_settings())
    with SessionLocal() as db:
        stored = current_artifact_files(db, saved_id)
        contents = {
            f.original_filename: storage.read_bytes(f.storage_key)
            for f in stored
            if f.kind != "ATTACHMENT"
        }
        assert stored[0].original_filename == f"Sheet.{suffix}"
        picture = next(f for f in stored if f.original_filename == "second.pdf")
        drawing = next(f for f in stored if f.original_filename == "second.dwg")
        source = db.get(Artifact, picture.artifact_id).derived_from_artifact_id
        assert source == drawing.artifact_id
    assert contents[f"Sheet.{suffix}"] == b"edited"
    assert contents["second.dwg"] == b"second drawing"
    assert contents["second.pdf"] == b"picture of the second"
    assert contents["Bracket.par"] == files["Parts/Bracket.par"]
    assert "old.pdf" not in contents

    if operation == "NEW_REVISION":
        # Deleting the first revision leaves the files that the new one shares with it.
        from modelryx.models import Item
        from modelryx.services.revision_purge import purge_revision_records, revision_storage_keys

        with SessionLocal() as db:
            revision = db.get(Revision, revision_id)
            keys, _ = revision_storage_keys(db, revision_id)
            purge_revision_records(db, db.get(Item, revision.part_id), revision)
            db.commit()
            for key in keys:
                storage.delete(key)
            for file in current_artifact_files(db, saved_id):
                if file.kind != "ATTACHMENT":
                    assert storage.exists(file.storage_key)
        assert attachment_names(saved_id) == ["Certificate"]


# --- RV-03 -------------------------------------------------------------------------------------


def finished_upload():
    content = b"finished " + uuid.uuid4().bytes
    committed = commit_item(
        client, item_number=f"DONE-{uuid.uuid4().hex}", name="Done", files=[("done.FCStd", content)]
    )
    return committed["staging_id"], uuid.UUID(committed["revision_id"]), content


def test_finished_upload_cannot_be_reopened():
    staging_id, revision_id, content = finished_upload()
    metadata = client.post(
        f"/api/v1/staging/{staging_id}/metadata", headers=AUTH, json={"metadata": {}}
    )
    assert metadata.status_code == 409, metadata.text
    with SessionLocal() as db:
        check = db.scalar(
            select(DuplicateCheck.id).where(
                DuplicateCheck.source_staging_id == uuid.UUID(staging_id)
            )
        )
    decided = client.post(
        f"/api/v1/duplicate-check/{check}/decision",
        headers=AUTH,
        json={"decision": "CREATE_NEW"},
    )
    assert decided.status_code == 200, decided.text
    assert client.post(f"/api/v1/staging/{staging_id}/reuse", headers=AUTH).status_code == 409
    with SessionLocal() as db:
        assert db.get(StagingSession, uuid.UUID(staging_id)).status == "COMPLETED"
        file = current_artifact_files(db, revision_id)[0]
        assert get_storage(get_settings()).read_bytes(file.storage_key) == content


def test_removing_an_upload_file_never_deletes_saved_content():
    staging_id, revision_id, content = finished_upload()
    with SessionLocal() as db:
        # As if some call had reopened the upload.
        staging = db.get(StagingSession, uuid.UUID(staging_id))
        staging.status, staging.operation, staging.proposal_json = (
            "PREPARING", "EDIT_ITEM_REVISION", {},
        )
        file_id = db.scalar(select(StagingFile.id).where(StagingFile.staging_id == staging.id))
        version = staging.snapshot_version
        db.commit()
    removed = client.delete(
        f"/api/v1/staging/{staging_id}/files/{file_id}",
        headers=AUTH,
        params={"expected_snapshot_version": version},
    )
    assert removed.status_code == 200, removed.text
    with SessionLocal() as db:
        file = current_artifact_files(db, revision_id)[0]
        assert get_storage(get_settings()).read_bytes(file.storage_key) == content


def test_workflow_state_keeps_the_assembly_analysis():
    staging = StagingSession(result_json={"assembly_analysis": {"files": []}})
    set_workflow(
        staging, state="QUEUED", stage="VALIDATION", progress_percent=1, commit_id=uuid.uuid4()
    )
    assert staging.result_json["assembly_analysis"] == {"files": []}
    assert staging.result_json["workflow"]["state"] == "QUEUED"


# --- RV-05 -------------------------------------------------------------------------------------


class LinkingClient:
    """Adds a component by its revision ID to the proposal of ``commit_item``."""

    def __init__(self, child_id: str):
        self.child_id = child_id

    def __getattr__(self, name):
        return getattr(client, name)

    def put(self, url, **kwargs):
        if url.endswith("/proposal"):
            kwargs["json"]["bom"] = [
                {
                    "parent_staged_file_id": kwargs["json"]["identity_decisions"][0][
                        "staged_file_id"
                    ],
                    "child_revision_id": self.child_id,
                    "instance_name": "linked:1",
                    "quantity": 1,
                }
            ]
        return client.put(url, **kwargs)


@pytest.mark.parametrize("restricted", [True, False])
def test_bom_links_only_components_that_the_designer_can_read(monkeypatch, restricted):
    _, child_id, _ = finished_upload()
    with SessionLocal() as db:
        revision = db.get(Revision, child_id)
        revision.state = "READY"
        if restricted:
            project = Project(
                key=uuid.uuid4().hex[:10].upper(), name="Secret", created_by=revision.created_by
            )
            db.add(project)
            db.flush()
            db.add(ItemProject(item_id=revision.part_id, project_id=project.id))
        db.commit()
    _, _, headers = identity("designer")
    monkeypatch.setattr(artifact_helpers, "AUTH", headers)

    def link():
        return commit_item(
            LinkingClient(str(child_id)),
            item_number=f"LINK-{uuid.uuid4().hex}",
            name="Linking",
            files=[("top.FCStd", b"top " + uuid.uuid4().bytes)],
            item_type="ASSEMBLY",
        )

    if restricted:
        with pytest.raises(AssertionError, match="has no resolved Item Revision"):
            link()
    else:
        assert link()["bom_view_revision_id"]
