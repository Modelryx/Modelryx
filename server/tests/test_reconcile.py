"""The storage clean-up: what it deletes, what it keeps, and that it never deletes too early."""

import hashlib
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AdditionalFileStage, ContentBlob, StagingFile, StagingSession
from modelryx.services.reconcile import reconcile
from modelryx.services.storage import get_storage
from sqlalchemy import select, update
from test_items_attachments import ready_item

client = TestClient(app)
STAGING = "/api/v1/additional-files/staging"


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    # The tests change the age of files on disk, so they use the local backend.
    settings = get_settings()
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    return get_storage(settings)


def upload(content: bytes) -> str:
    """An additional file that is uploaded but not committed."""
    created = client.post(
        f"/api/v1/items/{ready_item()['id']}/additional-files/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "name": "Notes",
            "attachment_type": "OTHER",
            "filename": "notes.bin",
            "mime_type": "application/octet-stream",
            "byte_size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        },
    )
    assert created.status_code == 201, created.text
    put = client.put(
        created.json()["upload_url"],
        headers={**AUTH, "Content-Type": "application/octet-stream"},
        content=content,
    )
    assert put.status_code == 200, put.text
    return created.json()["id"]


def blob_of(content: bytes) -> ContentBlob | None:
    with SessionLocal() as db:
        return db.scalar(
            select(ContentBlob).where(ContentBlob.sha256 == hashlib.sha256(content).hexdigest())
        )


def change_stage(stage_id: str, **values) -> None:
    with SessionLocal() as db:
        db.execute(
            update(AdditionalFileStage)
            .where(AdditionalFileStage.id == uuid.UUID(stage_id))
            .values(**values)
        )
        db.commit()


@pytest.mark.parametrize("cancelled_before_the_update", [False, True])
def test_the_file_of_a_cancelled_upload_goes_with_its_record(storage, cancelled_before_the_update):
    content = uuid.uuid4().bytes
    stage_id = upload(content)
    blob = blob_of(content)
    assert client.delete(f"{STAGING}/{stage_id}", headers=AUTH).status_code == 204
    if cancelled_before_the_update:  # Those still refer to the content.
        change_stage(stage_id, content_blob_id=blob.id)

    assert reconcile(delete=True).unreferenced_blobs >= 1

    assert blob_of(content) is None and not storage.exists(blob.storage_key)
    reconcile(delete=True)
    upload(content)
    assert storage.exists(blob_of(content).storage_key)


def test_a_record_that_lost_its_file_earlier_is_repaired(storage):
    content = uuid.uuid4().bytes
    stage_id = upload(content)
    change_stage(stage_id, status="CANCELLED")
    storage.delete(blob_of(content).storage_key)

    assert blob_of(content).storage_key not in reconcile().missing, "nothing needs this file"
    reconcile(delete=True)

    assert blob_of(content) is None
    upload(content)


def test_a_run_without_delete_changes_nothing(storage):
    content = uuid.uuid4().bytes
    stage_id = upload(content)
    change_stage(stage_id, updated_at=datetime.now(UTC) - timedelta(days=2))

    report = reconcile()

    assert report.expired_additional_file_stages >= 1 and report.unreferenced_blobs >= 1
    assert client.get(f"{STAGING}/{stage_id}", headers=AUTH).json()["status"] == "READY"
    assert storage.exists(blob_of(content).storage_key)

    key = blob_of(content).storage_key
    reconcile(delete=True)
    assert client.get(f"{STAGING}/{stage_id}", headers=AUTH).json()["status"] == "CANCELLED"
    assert blob_of(content) is None and not storage.exists(key)


def test_content_that_is_used_again_during_the_run_stays(storage):
    content = uuid.uuid4().bytes
    stage_id = upload(content)
    blob = blob_of(content)
    change_stage(stage_id, status="CANCELLED", content_blob_id=None)
    errors = []

    def run() -> None:
        try:
            reconcile(delete=True)
        except Exception as error:
            errors.append(error)

    with SessionLocal() as db:
        # Not committed yet, so the clean-up cannot see it when it lists what is unused.
        other = AdditionalFileStage(
            **{
                column.name: getattr(db.get(AdditionalFileStage, uuid.UUID(stage_id)), column.name)
                for column in AdditionalFileStage.__table__.columns
                if column.name not in {"id", "client_staging_id", "storage_key"}
            }
            | {"status": "READY", "content_blob_id": blob.id},
            client_staging_id=uuid.uuid4(),
            storage_key=f"staging/additional-files/{uuid.uuid4()}/notes.bin",
        )
        db.add(other)
        db.flush()
        worker = threading.Thread(target=run)
        worker.start()
        worker.join(2)
        assert worker.is_alive(), "the clean-up must wait for the open transaction"
        db.commit()
    worker.join(30)

    assert not worker.is_alive() and not errors
    assert blob_of(content) is not None and storage.exists(blob.storage_key)


@pytest.mark.parametrize(
    ("status", "kept"),
    [("APPROVED", True), ("FAILED", True), ("CANCELLED", False), ("PROMOTED", False)],
)
def test_files_of_closed_uploads_are_deleted_after_the_grace_period(storage, status, kept):
    content = uuid.uuid4().bytes
    created = client.post(
        "/api/v1/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "files": [
                {
                    "logical_path": "part.step",
                    "filename": "part.step",
                    "mime_type": "application/octet-stream",
                    "byte_size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            ],
        },
    ).json()
    put = client.put(
        created["files"][0]["upload_url"],
        headers={**AUTH, "Content-Type": "application/octet-stream"},
        content=content,
    )
    assert put.status_code == 200, put.text
    with SessionLocal() as db:
        db.get(StagingSession, uuid.UUID(created["id"])).status = status
        key = db.get(StagingFile, uuid.UUID(created["files"][0]["id"])).storage_key
        db.commit()

    reconcile(delete=True)
    assert storage.exists(key), "a recent file is always kept"

    old = time.time() - get_settings().orphan_grace_seconds - 60
    os.utime(get_settings().storage_root / key, (old, old))
    reconcile(delete=True)
    assert storage.exists(key) is kept
