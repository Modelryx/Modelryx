"""CAD edit sessions close after a lost worker, and stay open while the CAD system works."""

import uuid
from datetime import UTC, datetime, timedelta

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.cad.sessions import clean_up_expired_sessions, extend_session
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    CADExecution,
    CADSession,
    Checkout,
    ProcessingJob,
    Revision,
)
from modelryx.services import processing
from modelryx.services.storage import get_storage
from sqlalchemy import select
from test_cad_edit_solidedge import (  # noqa: F401 -- fixture
    drawing_with_models,
    run_edit,
    solidedge_editing,
    start_edit,
)
from test_cad_execution_reliability import queued_execution

client = TestClient(app)


def lose(job_id: uuid.UUID, attempts: int, minutes: int = 120) -> None:
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        job.state, job.attempt_count = "RUNNING", attempts
        job.started_at = datetime.now(UTC) - timedelta(minutes=minutes)
        db.commit()


def expire(session_id) -> None:
    with SessionLocal() as db:
        db.get(CADSession, uuid.UUID(str(session_id))).expires_at = datetime.now(UTC) - timedelta(
            minutes=1
        )
        db.commit()


def test_edit_closes_when_its_worker_is_lost_for_the_last_time():
    job_id, execution_id, _, session_id, *_ = queued_execution()
    lose(job_id, processing.MAX_ATTEMPTS)
    with SessionLocal() as db:
        processing.recover_abandoned_jobs(db, get_settings())
        db.commit()
        assert db.get(ProcessingJob, job_id).stage == "FAILED"
        assert db.get(CADExecution, execution_id).status == "FAILED"
        assert db.get(CADSession, session_id).status == "FAILED"


def test_conversion_lost_for_the_last_time_closes_the_revision():
    revision_id, _ = drawing_with_models()
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        revision.state = "PROCESSING"
        from modelryx.services.artifact_content import latest_content_snapshot_id

        job = ProcessingJob(
            revision_id=revision_id,
            snapshot_id=latest_content_snapshot_id(db, revision_id),
            type="STEP_TO_MODELRYX",
            idempotency_key=f"lost:{uuid.uuid4()}",
        )
        db.add(job)
        db.commit()
        job_id = job.id
    lose(job_id, processing.MAX_ATTEMPTS)
    with SessionLocal() as db:
        processing.recover_abandoned_jobs(db, get_settings())
        db.commit()
        assert db.get(Revision, revision_id).state == "FAILED"


def test_session_does_not_expire_during_the_edit_and_can_be_saved_after(
    solidedge_editing,  # noqa: F811
    monkeypatch,
):
    revision_id, _ = drawing_with_models()
    session_id, execution_id = start_edit(revision_id)
    expire(session_id)
    with SessionLocal() as db:
        checkout = db.scalar(select(Checkout).where(Checkout.revision_id == revision_id))
        checkout.expires_at = datetime.now(UTC) + timedelta(minutes=1)
        db.commit()
    shown = client.get(f"/api/v1/cad-sessions/{session_id}", headers=AUTH)
    assert shown.json()["status"] == "EXECUTING"
    with SessionLocal() as db:
        clean_up_expired_sessions(db, get_storage(get_settings()))
    run_edit(monkeypatch, execution_id, b"edited")
    shown = client.get(f"/api/v1/cad-sessions/{session_id}", headers=AUTH)
    assert shown.json()["status"] == "READY_TO_REVIEW"
    with SessionLocal() as db:
        soon = datetime.now(UTC) + timedelta(minutes=30)
        assert db.get(CADSession, uuid.UUID(session_id)).expires_at > soon
        checkout = db.scalar(select(Checkout).where(Checkout.revision_id == revision_id))
        assert checkout.expires_at > soon


def test_session_whose_job_is_gone_still_expires():
    # Left behind by a version that did not close the session with its job.
    job_id, _, _, session_id, *_ = queued_execution()
    with SessionLocal() as db:
        db.get(ProcessingJob, job_id).state = "FAILED"
        db.commit()
    expire(session_id)
    shown = client.get(f"/api/v1/cad-sessions/{session_id}", headers=AUTH)
    if shown.status_code == 404:  # The CAD editing API is off in this configuration.
        with SessionLocal() as db:
            clean_up_expired_sessions(db, get_storage(get_settings()))
    with SessionLocal() as db:
        assert db.get(CADSession, session_id).status == "EXPIRED"


def test_maintenance_removes_the_files_of_expired_sessions():
    job_id, _, _, session_id, _, source, workspace_key = queued_execution()
    with SessionLocal() as db:
        db.get(ProcessingJob, job_id).state = "SUCCEEDED"
        db.get(CADSession, session_id).status = "READY_TO_REVIEW"
        db.commit()
    storage = get_storage(get_settings())
    with SessionLocal() as db:
        clean_up_expired_sessions(db, storage)
    assert storage.exists(f"{workspace_key}/source.FCStd")
    expire(session_id)
    with SessionLocal() as db:
        clean_up_expired_sessions(db, storage)
        assert db.get(CADSession, session_id).status == "EXPIRED"
    assert not storage.exists(f"{workspace_key}/source.FCStd")
    assert storage.exists(source)


def test_extending_never_shortens_a_session():
    _, _, _, session_id, *_ = queued_execution()
    with SessionLocal() as db:
        session = db.get(CADSession, session_id)
        before = session.expires_at
        extend_session(db, session, 60)
        assert session.expires_at == before
