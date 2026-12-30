import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH  # noqa: F401 - provisions the test user and native worker
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal, engine
from modelryx.models import ProcessingJob, StagingSession, WorkerHeartbeat
from modelryx.services import general_worker
from modelryx.services.general_worker import MaintenanceLeader, WorkerClaims
from modelryx.services.processing import (
    claim_job,
    general_worker_machine_name,
    live_worker_claims,
    recover_abandoned_jobs,
)
from modelryx.services.staging_workflow import recover_staging_workflows, workflow_data
from sqlalchemy import select, update

client = TestClient(app)
LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


@contextmanager
def only_these_jobs_due(job_ids: list[uuid.UUID]):
    """Push other due jobs into the future so claims are deterministic, then restore them."""
    with SessionLocal() as db:
        others = list(
            db.execute(
                select(ProcessingJob.id, ProcessingJob.available_at).where(
                    ProcessingJob.state == "PENDING", ProcessingJob.id.notin_(job_ids)
                )
            )
        )
        if others:
            db.execute(
                update(ProcessingJob)
                .where(ProcessingJob.id.in_([row.id for row in others]))
                .values(available_at=datetime.now(UTC) + timedelta(days=1))
            )
        db.commit()
    try:
        yield
    finally:
        with SessionLocal() as db:
            for row in others:
                db.execute(
                    update(ProcessingJob)
                    .where(ProcessingJob.id == row.id)
                    .values(available_at=row.available_at)
                )
            db.execute(
                update(ProcessingJob)
                .where(ProcessingJob.id.in_(job_ids))
                .values(state="FAILED", stage="FAILED", error_detail="test cleanup")
            )
            db.commit()


def make_revision_jobs(count: int, *, revisions: int) -> list[uuid.UUID]:
    """Create ``count`` due jobs spread round-robin over ``revisions`` new revisions."""
    revision_jobs = []
    for _ in range(revisions):
        completed = commit_item(
            client,
            item_number=f"PARALLEL-{uuid.uuid4().hex}",
            name="Parallel worker test",
            files=[("parallel.FCStd", b"parallel")],
        )
        revision_jobs.append(uuid.UUID(completed["revision_id"]))
    job_ids = []
    with SessionLocal() as db:
        templates = {
            revision_id: db.scalar(
                select(ProcessingJob).where(ProcessingJob.revision_id == revision_id)
            )
            for revision_id in revision_jobs
        }
        # Park the jobs the upload created; the test adds its own.
        for template in templates.values():
            template.state = "SUCCEEDED"
        for index in range(count):
            template = templates[revision_jobs[index % revisions]]
            job = ProcessingJob(
                revision_id=template.revision_id,
                snapshot_id=template.snapshot_id,
                type=template.type,
                state="PENDING",
                available_at=LONG_AGO + timedelta(seconds=index),
                idempotency_key=f"parallel:{uuid.uuid4()}",
            )
            db.add(job)
            db.flush()
            job_ids.append(job.id)
        db.commit()
    return job_ids


def claim_concurrently(workers: int) -> list[uuid.UUID | None]:
    barrier = threading.Barrier(workers)
    results: list[uuid.UUID | None] = [None] * workers

    def claim(index: int) -> None:
        with SessionLocal() as db:
            barrier.wait()
            job = claim_job(db)
            results[index] = job.id if job else None

    threads = [threading.Thread(target=claim, args=(index,)) for index in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_concurrent_claims_take_distinct_jobs() -> None:
    job_ids = make_revision_jobs(4, revisions=4)
    with only_these_jobs_due(job_ids):
        claimed = claim_concurrently(4)
        assert sorted(map(str, claimed)) == sorted(map(str, job_ids))
        with SessionLocal() as db:
            states = db.scalars(select(ProcessingJob.state).where(ProcessingJob.id.in_(job_ids)))
            assert set(states) == {"RUNNING"}


def test_jobs_of_one_revision_never_run_together() -> None:
    job_ids = make_revision_jobs(2, revisions=1)
    with only_these_jobs_due(job_ids):
        claimed = claim_concurrently(2)
        winners = [job_id for job_id in claimed if job_id is not None]
        assert winners == [job_ids[0]]
        with SessionLocal() as db:
            # The second job waits while the first runs...
            assert claim_job(db) is None
            db.execute(
                update(ProcessingJob)
                .where(ProcessingJob.id == job_ids[0])
                .values(state="SUCCEEDED")
            )
            db.commit()
            # ...and is claimed once it finishes.
            follow_up = claim_job(db)
            assert follow_up is not None and follow_up.id == job_ids[1]


def test_recovery_leaves_every_job_a_live_general_worker_reports() -> None:
    job_ids = make_revision_jobs(3, revisions=3)
    settings = get_settings().model_copy(
        update={"processing_stale_seconds": 60, "worker_heartbeat_timeout_seconds": 30}
    )
    machine = f"parallel-test-{uuid.uuid4().hex[:8]}"
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id.in_(job_ids))
            .values(state="RUNNING", attempt_count=1, started_at=now - timedelta(minutes=10))
        )
        db.add(
            WorkerHeartbeat(
                worker_type="PROCESSING",
                machine_name=machine,
                worker_version="test",
                compatibility_state="COMPATIBLE",
                capabilities_json={"running_job_ids": [str(job_ids[0]), str(job_ids[1]), "bad"]},
                status="BUSY",
                current_job_id=job_ids[0],
                last_heartbeat_at=now,
            )
        )
        db.commit()
        try:
            live = live_worker_claims(db, settings)
            assert {job_ids[0], job_ids[1]} <= live.job_ids
            result = recover_abandoned_jobs(db, settings)
            db.commit()
            states = dict(
                db.execute(
                    select(ProcessingJob.id, ProcessingJob.state).where(
                        ProcessingJob.id.in_(job_ids)
                    )
                ).all()
            )
            assert states[job_ids[0]] == "RUNNING"
            assert states[job_ids[1]] == "RUNNING"
            assert states[job_ids[2]] == "PENDING"
            assert result.requeued >= 1
        finally:
            db.execute(
                update(ProcessingJob)
                .where(ProcessingJob.id.in_(job_ids))
                .values(state="FAILED", stage="FAILED")
            )
            db.query(WorkerHeartbeat).filter(WorkerHeartbeat.machine_name == machine).delete()
            db.commit()


def test_staging_recovery_skips_workflows_a_live_worker_reports() -> None:
    completed = [
        commit_item(
            client,
            item_number=f"STAGING-RECOVERY-{uuid.uuid4().hex}",
            name="Staging recovery",
            files=[("staging.FCStd", b"staging")],
        )
        for _ in range(2)
    ]
    with SessionLocal() as db:
        sessions = [
            db.scalar(
                select(StagingSession).where(
                    StagingSession.result_json["revision_id"].astext == row["revision_id"]
                )
            )
            for row in completed
        ]
        if any(session is None for session in sessions):
            sessions = list(
                db.scalars(
                    select(StagingSession).order_by(StagingSession.updated_at.desc()).limit(2)
                )
            )
        ids = [session.id for session in sessions]
        for session in sessions:
            result = dict(session.result_json or {})
            workflow = dict(result.get("workflow") or {})
            workflow.update(
                state="RUNNING", commit_id=workflow.get("commit_id") or str(uuid.uuid4())
            )
            result["workflow"] = workflow
            session.result_json = result
        db.commit()
        db.execute(
            update(StagingSession)
            .where(StagingSession.id.in_(ids))
            .values(updated_at=datetime.now(UTC) - timedelta(hours=2))
        )
        db.commit()

        assert recover_staging_workflows(db, 60, live_ids=[ids[0]]).requeued >= 1
        db.commit()
        db.expire_all()
        live, stale = (db.get(StagingSession, staging_id) for staging_id in ids)
        assert workflow_data(live)["state"] == "RUNNING"
        assert workflow_data(stale)["state"] == "QUEUED"
        for session in (live, stale):
            result = dict(session.result_json)
            result["workflow"] = dict(result["workflow"], state="SUCCEEDED")
            session.result_json = result
        db.commit()


def test_heartbeat_reports_every_running_claim() -> None:
    claims = WorkerClaims()
    settings = get_settings().model_copy(
        update={"general_worker_concurrency": 3, "general_worker_refresh_concurrency": 1}
    )
    first, second, staging = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with claims.job(first), claims.job(second), claims.staging(staging), claims.refresh():
        general_worker.report_heartbeat(claims, settings)
        with SessionLocal() as db:
            row = db.get(WorkerHeartbeat, ("PROCESSING", general_worker_machine_name()))
            assert row.status == "BUSY"
            assert row.current_job_id == first
            capabilities = row.capabilities_json
            assert capabilities["running_job_ids"] == [str(first), str(second)]
            assert capabilities["running_staging_ids"] == [str(staging)]
            assert capabilities["running_refreshes"] == 1
            assert capabilities["concurrency"] == {"jobs": 3, "refresh": 1}
            live = live_worker_claims(db, settings)
            assert {first, second} <= live.job_ids
            assert staging in live.staging_ids
    general_worker.report_heartbeat(claims, settings)
    with SessionLocal() as db:
        row = db.get(WorkerHeartbeat, ("PROCESSING", general_worker_machine_name()))
        assert row.status == "IDLE"
        assert row.current_job_id is None
        assert row.capabilities_json["running_job_ids"] == []


def test_only_one_replica_runs_maintenance() -> None:
    leader = MaintenanceLeader(engine.connect)
    follower = MaintenanceLeader(engine.connect)
    try:
        assert leader.acquire()
        assert leader.acquire()  # Keeps the lock on later rounds.
        assert not follower.acquire()
        leader.release()
        assert follower.acquire()
    finally:
        leader.release()
        follower.release()


def test_worker_runs_slots_in_parallel_and_stops_cleanly(monkeypatch) -> None:
    concurrency = 3
    settings = get_settings().model_copy(
        update={
            "general_worker_concurrency": concurrency,
            "general_worker_refresh_concurrency": 1,
            "worker_poll_seconds": 0.05,
        }
    )
    together = threading.Barrier(concurrency, timeout=10)
    reached = threading.Event()
    refreshed = threading.Event()

    def job_slot(claims, _settings):
        if not reached.is_set():
            with claims.job(uuid.uuid4()):
                together.wait()  # Only passes when all slots run at the same time.
            reached.set()
            return True
        return False

    def refresh_slot(_claims, _settings):
        refreshed.set()
        return False

    monkeypatch.setattr(general_worker, "run_job_slot_once", job_slot)
    monkeypatch.setattr(general_worker, "run_save_slot_once", lambda _claims, _settings: False)
    monkeypatch.setattr(general_worker, "run_refresh_slot_once", refresh_slot)
    monkeypatch.setattr(general_worker, "run_maintenance", lambda db, settings: None)
    stop = threading.Event()
    runner = threading.Thread(target=general_worker.run, args=(settings, stop))
    runner.start()
    try:
        assert reached.wait(15), "job slots did not run concurrently"
        assert refreshed.wait(15), "the refresh lane did not run"
    finally:
        stop.set()
        runner.join(timeout=15)
    assert not runner.is_alive()


def test_slot_survives_errors(monkeypatch) -> None:
    settings = get_settings().model_copy(update={"worker_poll_seconds": 0.01})
    stop = threading.Event()
    attempts = []

    def flaky(_claims, _settings):
        attempts.append(1)
        if len(attempts) >= 3:
            stop.set()
            return False
        raise RuntimeError("database restarting")

    general_worker.slot_loop("job-1", flaky, WorkerClaims(), settings, stop)
    assert len(attempts) == 3


@pytest.mark.parametrize("value", [0, 33])
def test_concurrency_setting_is_bounded(value) -> None:
    from modelryx.core.config import Settings

    with pytest.raises(ValueError):
        Settings(general_worker_concurrency=value)
