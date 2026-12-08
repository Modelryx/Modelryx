import json
import uuid
from pathlib import Path

from artifact_helpers import commit_item
from auth_helpers import AUTH  # noqa: F401  (provisions the test user)
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import ContentBlob, Revision, RevisionContentSnapshot
from modelryx.services.artifact_content import current_artifact_files, latest_content_snapshot_id
from modelryx.services.processing import publish_worker_outputs, store_output
from modelryx.services.restore_check import run_checks
from modelryx.services.storage import LocalStorageProvider

client = TestClient(app)


def _item_with_preview(tmp_path: Path) -> uuid.UUID:
    committed = commit_item(
        client,
        item_number=f"RESTORE-CHECK-{uuid.uuid4().hex}",
        name="Restore check part",
        files=[("part.step", b"ISO-10303-21; restore check")],
    )
    revision_id = uuid.UUID(committed["revision_id"])
    storage = LocalStorageProvider(get_settings().storage_root)
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        snapshot = db.get(RevisionContentSnapshot, latest_content_snapshot_id(db, revision_id))
        outputs = []
        for kind, name, mime, content in (
            ("GLB", "model.glb", "model/gltf-binary", b"glTF restore check"),
            ("METADATA", "model-preview.json", "application/json", json.dumps({}).encode()),
        ):
            (tmp_path / name).write_bytes(content)
            outputs.append(
                store_output(
                    db, storage, revision, snapshot,
                    kind=kind, filename=name, mime_type=mime, source=tmp_path / name,
                )
            )
        publish_worker_outputs(db, revision, snapshot, outputs)
        db.commit()
    return revision_id


def _results(sample: int = 1000) -> dict:
    storage = LocalStorageProvider(get_settings().storage_root)
    with SessionLocal() as db:
        return {result.name: result for result in run_checks(db, storage, client, sample=sample)}


def _our_failures(results: dict, revision_id: uuid.UUID) -> list[str]:
    """Other tests share this database, so look only at failures about this test's records."""
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        files = current_artifact_files(db, revision_id)
        markers = {str(revision_id), str(revision.part_id)}
        for row in files:
            markers |= {str(row.id), row.storage_key}
            if row.content_blob_id is not None:
                markers.add(db.get(ContentBlob, row.content_blob_id).storage_key)
    return [
        failure
        for result in results.values()
        for failure in result.failures
        if any(marker in failure for marker in markers)
    ]


def test_restore_check_exercises_downloads_previews_and_history(tmp_path) -> None:
    revision_id = _item_with_preview(tmp_path)

    results = _results()

    assert _our_failures(results, revision_id) == []
    assert results["api_ready"].passed
    assert results["stored_objects"].checked >= 3
    assert results["downloads"].checked >= 3
    assert results["previews"].checked >= 1
    assert results["history"].checked >= 1


def test_restore_check_reports_changed_and_missing_objects(tmp_path) -> None:
    revision_id = _item_with_preview(tmp_path)
    storage = LocalStorageProvider(get_settings().storage_root)
    with SessionLocal() as db:
        files = {row.original_filename: row for row in current_artifact_files(db, revision_id)}
        glb_key = files["model.glb"].storage_key
        source = files["part.step"]
        source_key = (
            source.storage_key
            if source.content_blob_id is None
            else db.get(ContentBlob, source.content_blob_id).storage_key
        )
    glb_path = storage.path_for(glb_key)
    source_path = storage.path_for(source_key)
    original_glb = glb_path.read_bytes()
    glb_path.write_bytes(original_glb[::-1])
    moved = source_path.with_name(source_path.name + ".moved")
    source_path.rename(moved)
    try:
        results = _results()
    finally:
        glb_path.write_bytes(original_glb)
        moved.rename(source_path)

    stored = results["stored_objects"].failures
    assert any(glb_key in failure and "SHA-256" in failure for failure in stored)
    assert any(source_key in failure and "missing" in failure for failure in stored)
    assert any(str(revision_id) in failure for failure in results["previews"].failures)
    assert any(
        str(source.id) in failure for failure in results["downloads"].failures
    )
