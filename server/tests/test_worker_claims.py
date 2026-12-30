"""Work of a lost worker is done again soon, and a late worker cannot disturb its successor."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import CADExecution, ProcessingJob, StagingSession, WorkerHeartbeat
from modelryx.services import general_worker, processing
from modelryx.services.staging_workflow import (
    MAX_ATTEMPTS,
    claim_staging_workflow,
    fail_staging_workflow,
    set_workflow,
    workflow_data,
)
from sqlalchemy import delete, select, update
from test_cad_edit_solidedge import (  # noqa: F401 -- fixture
    drawing_with_models,
    run_edit,
    solidedge_editing,
    start_edit,
)
from test_general_worker import make_revision_jobs, only_these_jobs_due

client = TestClient(app)
OLD = timedelta(minutes=3)


@pytest.fixture
def live_worker():
    """Another general worker with a fresh heartbeat, which reports no work."""
    name = f"claims-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(
            WorkerHeartbeat(
                worker_type="PROCESSING",
                machine_name=name,
                worker_version="test",
                compatibility_state="COMPATIBLE",
                capabilities_json={},
                status="IDLE",
                last_heartbeat_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        db.commit()
    yield
    with SessionLocal() as db:
        db.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.machine_name == name))
        db.commit()


# --- processing jobs ----------------------------------------------------------------------------


def give_to_another_worker(job_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(started_at=datetime.now(UTC) - timedelta(hours=2))
        )
        db.commit()
        processing.recover_abandoned_jobs(db, get_settings())
        db.commit()
        claimed = processing.claim_job(db)
        assert claimed is not None and claimed.id == job_id


def job_facts(job_id: uuid.UUID) -> tuple:
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        return job.state, job.stage, job.attempt_count, job.error_detail


@pytest.mark.parametrize("outcome", ["fail", "defer", "progress", "cancel check"])
def test_late_worker_cannot_change_the_job(outcome):
    [job_id] = make_revision_jobs(1, revisions=1)
    with only_these_jobs_due([job_id]), SessionLocal() as late:
        job = processing.claim_job(late)
        assert job.id == job_id
        give_to_another_worker(job_id)
        before = job_facts(job_id)
        assert before[0] == "RUNNING" and before[2] == 2
        if outcome == "fail":
            processing.fail_job(late, job, RuntimeError("late failure"))
        elif outcome == "defer":
            processing.defer_job(late, job, processing.ProcessingDeferred("busy", 5))
        else:
            with pytest.raises(processing.JobClaimLost):
                if outcome == "progress":
                    processing.update_stage(late, job, "PUBLISHING", 85)
                else:
                    processing.check_processing_cancelled(late, job)
            late.rollback()
        assert job_facts(job_id) == before


def test_owner_can_still_fail_its_job():
    [job_id] = make_revision_jobs(1, revisions=1)
    with only_these_jobs_due([job_id]), SessionLocal() as db:
        job = processing.claim_job(db)
        processing.update_stage(db, job, "CONVERTING", 35)
        processing.fail_job(db, job, processing.ProcessingCancelled("stopped"))
        assert job_facts(job_id)[:3] == ("FAILED", "CANCELLED", 1)


def test_late_worker_cannot_save_the_result_of_an_edit(
    solidedge_editing,  # noqa: F811
    monkeypatch,
):
    revision_id, _ = drawing_with_models()
    _, execution_id = start_edit(revision_id)
    with SessionLocal() as db:
        job_id = db.get(CADExecution, execution_id).processing_job_id
    original = processing.check_processing_cancelled
    given_away = []

    def after_the_edit(db, job):
        # The final check runs under the job lock, after the results were uploaded.
        if job.stage == "CAD_VERIFYING" and not given_away:
            given_away.append(True)
            db.rollback()
            give_to_another_worker(job_id)
        original(db, job)

    monkeypatch.setattr(processing, "check_processing_cancelled", after_the_edit)
    with only_these_jobs_due([job_id]):
        with SessionLocal() as db:
            claimed = processing.claim_job(db)
            assert claimed.id == job_id
            claim = db.info[processing.JOB_CLAIM]
        # ``run_edit`` opens a session of its own: give it the claim of this worker.
        real_session = SessionLocal

        def claimed_session():
            session = real_session()
            session.info[processing.JOB_CLAIM] = claim
            return session

        monkeypatch.setattr("test_cad_edit_solidedge.SessionLocal", claimed_session)
        with pytest.raises(processing.JobClaimLost):
            run_edit(monkeypatch, execution_id, b"edited late")
        assert given_away
        assert job_facts(job_id)[0] == "RUNNING"
        with SessionLocal() as db:
            assert db.get(CADExecution, execution_id).status != "SUCCEEDED"


# --- check-ins ----------------------------------------------------------------------------------


@pytest.fixture
def queued_checkin():
    """The only queued check-in. The rows that other tests left are put aside."""
    with SessionLocal() as db:
        for staging in db.scalars(
            select(StagingSession).where(
                StagingSession.result_json["workflow"]["state"].astext.in_(["QUEUED", "RUNNING"])
            )
        ):
            staging.result_json = {
                **staging.result_json,
                "workflow": {**staging.result_json["workflow"], "state": "FAILED"},
            }
        db.commit()
    created = client.post(
        "/api/v1/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "files": [
                {
                    "logical_path": "a.FCStd",
                    "filename": "a.FCStd",
                    "mime_type": "application/octet-stream",
                    "byte_size": 1,
                    "sha256": "0" * 64,
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    staging_id = uuid.UUID(created.json()["id"])
    with SessionLocal() as db:
        set_workflow(
            db.get(StagingSession, staging_id),
            state="QUEUED",
            stage="VALIDATION",
            progress_percent=65,
            commit_id=uuid.uuid4(),
            attempts=0,
        )
        db.commit()
    yield staging_id
    with SessionLocal() as db:
        staging = db.get(StagingSession, staging_id)
        staging.result_json = {"workflow": {**workflow_data(staging), "state": "FAILED"}}
        db.commit()


def workflow(staging_id: uuid.UUID) -> dict:
    with SessionLocal() as db:
        return workflow_data(db.get(StagingSession, staging_id))


def lose_checkin(staging_id: uuid.UUID, silent_for: timedelta) -> None:
    with SessionLocal() as db:
        db.execute(
            update(StagingSession)
            .where(StagingSession.id == staging_id)
            .values(updated_at=datetime.now(UTC) - silent_for)
        )
        db.commit()
        general_worker.run_maintenance(db, get_settings())


def test_lost_checkin_is_repeated_soon_and_only_three_times(live_worker, queued_checkin):
    for attempt in range(1, MAX_ATTEMPTS + 1):
        with SessionLocal() as db:
            assert claim_staging_workflow(db).id == queued_checkin
        assert workflow(queued_checkin)["attempts"] == attempt
        lose_checkin(queued_checkin, timedelta(seconds=30))
        assert workflow(queued_checkin)["state"] == "RUNNING"
        lose_checkin(queued_checkin, OLD)
        expected = "QUEUED" if attempt < MAX_ATTEMPTS else "FAILED"
        assert workflow(queued_checkin)["state"] == expected
    assert "Nothing was saved" in workflow(queued_checkin)["error_detail"]


def test_late_worker_cannot_fail_the_checkin(live_worker, queued_checkin):
    with SessionLocal() as late:
        claim_id = workflow_data(claim_staging_workflow(late))["claim_id"]
        lose_checkin(queued_checkin, OLD)
        with SessionLocal() as db:
            claim_staging_workflow(db)
        before = workflow(queued_checkin)
        assert before["attempts"] == 2
        fail_staging_workflow(late, queued_checkin, RuntimeError("late"), claim_id)
        late.rollback()
        assert workflow(queued_checkin) == before
        # The owner can.
        fail_staging_workflow(late, queued_checkin, RuntimeError("real"), before["claim_id"])
        assert workflow(queued_checkin)["error_detail"] == "real"


def test_checkin_does_not_wait_for_cad_jobs(monkeypatch, queued_checkin):
    settings = get_settings().model_copy(
        update={
            "general_worker_concurrency": 2,
            "general_worker_refresh_concurrency": 0,
            "worker_poll_seconds": 0.05,
        }
    )
    release, saved = threading.Event(), threading.Event()
    saving = []

    def long_job(_claims, _settings):
        release.wait(30)
        return False

    def process(_db, staging_id, _settings, claim_id):
        saving.append(staging_id)
        assert claim_id
        saved.set()

    monkeypatch.setattr(general_worker, "run_job_slot_once", long_job)
    monkeypatch.setattr(
        "modelryx.services.staging_workflow.process_staging_workflow", process
    )
    monkeypatch.setattr(general_worker, "run_maintenance", lambda db, settings: None)
    stop = threading.Event()
    runner = threading.Thread(target=general_worker.run, args=(settings, stop))
    runner.start()
    try:
        assert saved.wait(15), "the check-in waited for the CAD jobs"
        assert saving == [queued_checkin]
    finally:
        stop.set()
        release.set()
        runner.join(timeout=15)
