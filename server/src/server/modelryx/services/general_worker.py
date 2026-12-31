"""General worker process: runs queued work in parallel lanes.

One process runs:

* ``general_worker_concurrency`` job slots. Each slot claims staging commits first, then new
  parts from a form, then processing jobs (STEP, external CAD, assembly bundles). Claims use
  ``SKIP LOCKED``, so slots and replicas never take the same row, and jobs of one revision never run
  at the same time.
* One save slot, which runs staging commits only. A check-in does not wait while CAD jobs hold
  all job slots.
* ``general_worker_refresh_concurrency`` knowledge refresh slots, so a slow AI provider does not
  hold up processing.
* One notification slot, which sends queued emails and webhook calls. It holds no database
  connection while it sends, so the pool's overflow is enough for it.
* One maintenance thread. Only the replica that holds a PostgreSQL advisory lock runs
  maintenance, so several replicas can share one database.
* One heartbeat thread, which reports every claim the process holds. Recovery leaves those alone
  while the heartbeat is fresh.

Several replicas (for example ``docker compose up --scale general-worker=3``) can run against one
database. Each needs the same object storage (a shared volume or the S3 backend).
"""

from __future__ import annotations

import logging
import signal
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Connection, func, select, text

from modelryx.core import db as core_db
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.core.db_pool import SAVE_SLOTS

logger = logging.getLogger("modelryx.worker")

# Advisory lock that elects the one replica that runs periodic maintenance.
MAINTENANCE_LOCK_KEY = 0x4D52_4D31
HEARTBEAT_SECONDS = 10.0


@dataclass(frozen=True)
class ClaimSnapshot:
    job_ids: list[uuid.UUID]
    staging_ids: list[uuid.UUID]
    refreshes: int
    drafts: int = 0

    @property
    def busy(self) -> bool:
        return bool(self.job_ids or self.staging_ids or self.refreshes or self.drafts)


class WorkerClaims:
    """Thread-safe record of the work this process is doing, for the heartbeat."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[uuid.UUID, None] = {}
        self._staging: dict[uuid.UUID, None] = {}
        self._drafts: dict[uuid.UUID, None] = {}
        self._refreshes = 0
        self.changed = threading.Event()

    @contextmanager
    def job(self, job_id: uuid.UUID) -> Iterator[None]:
        with self._track(self._jobs, job_id):
            yield

    @contextmanager
    def staging(self, staging_id: uuid.UUID) -> Iterator[None]:
        with self._track(self._staging, staging_id):
            yield

    @contextmanager
    def draft(self, draft_id: uuid.UUID) -> Iterator[None]:
        """A new part. Its row has a lease of its own, so recovery does not need the heartbeat."""
        with self._track(self._drafts, draft_id):
            yield

    @contextmanager
    def refresh(self) -> Iterator[None]:
        with self._lock:
            self._refreshes += 1
        self.changed.set()
        try:
            yield
        finally:
            with self._lock:
                self._refreshes -= 1
            self.changed.set()

    @contextmanager
    def _track(self, registry: dict[uuid.UUID, None], key: uuid.UUID) -> Iterator[None]:
        with self._lock:
            registry[key] = None
        self.changed.set()
        try:
            yield
        finally:
            with self._lock:
                registry.pop(key, None)
            self.changed.set()

    def snapshot(self) -> ClaimSnapshot:
        with self._lock:
            return ClaimSnapshot(
                list(self._jobs), list(self._staging), self._refreshes, len(self._drafts)
            )


def report_heartbeat(claims: WorkerClaims, settings: Settings) -> None:
    from modelryx.services.processing import report_general_worker_heartbeat

    snapshot = claims.snapshot()
    with SessionLocal() as db:
        report_general_worker_heartbeat(
            db,
            status="BUSY" if snapshot.busy else "IDLE",
            running_job_ids=snapshot.job_ids,
            running_staging_ids=snapshot.staging_ids,
            running_refreshes=snapshot.refreshes,
            concurrency={
                "jobs": settings.general_worker_concurrency,
                "refresh": settings.general_worker_refresh_concurrency,
            },
        )


def heartbeat_loop(claims: WorkerClaims, settings: Settings, stop: threading.Event) -> None:
    """Report on start, on every claim change, and at least every ``HEARTBEAT_SECONDS``."""
    while True:
        claims.changed.clear()
        try:
            report_heartbeat(claims, settings)
        except Exception:
            logger.exception("general_worker_heartbeat_failed")
        if stop.is_set():
            return
        claims.changed.wait(HEARTBEAT_SECONDS)
        # Coalesce bursts of claim changes into one report.
        stop.wait(0.2)


def maintain_part_drafts(db, settings: Settings) -> None:
    from modelryx.cad.part_drafts import expire_part_drafts, recover_part_drafts

    try:
        recovered = recover_part_drafts(db)
        db.commit()
        expired = expire_part_drafts(db, settings)
        db.commit()
        if recovered or expired:
            logger.info("part_drafts_maintained recovered=%s expired=%s", recovered, expired)
    except Exception:
        db.rollback()
        logger.exception("part_draft_maintenance_failed")


def _maintenance_step(db, name: str, step: Callable[[], object]) -> None:
    """Run and save one step on its own, so that its failure does not stop the others."""
    try:
        step()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("maintenance_step_failed step=%s", name)


def run_maintenance(db, settings: Settings) -> None:
    from modelryx.assistant.history import expire_history
    from modelryx.cad.sessions import clean_up_expired_sessions
    from modelryx.engineering_search.feedback import expire_feedback
    from modelryx.knowledge.refresh import reconcile_refreshes
    from modelryx.services.approval_escalations import create_overdue_approval_escalations
    from modelryx.services.backup_status import notify_backup_problem
    from modelryx.services.checkout_notifications import (
        create_checkout_expiry_notifications,
        record_checkout_notification_run,
    )
    from modelryx.services.notification_delivery import remove_old_deliveries
    from modelryx.services.processing import (
        LOST_JOB_HEARTBEAT_TIMEOUTS,
        live_worker_claims,
        lost_work_seconds,
        recover_abandoned_jobs,
    )
    from modelryx.services.staging_workflow import recover_staging_workflows
    from modelryx.services.storage import get_storage

    def recover_jobs() -> None:
        recovered = recover_abandoned_jobs(db, settings)
        logger.info(
            "abandoned_job_recovery_completed requeued=%s failed=%s",
            recovered.requeued,
            recovered.failed,
        )

    def recover_workflows() -> None:
        # The same limits as for jobs.
        live = live_worker_claims(db, settings, heartbeat_timeouts=LOST_JOB_HEARTBEAT_TIMEOUTS)
        recovered = recover_staging_workflows(
            db, lost_work_seconds(db, settings), live.staging_ids
        )
        logger.info(
            "staging_workflow_recovery_completed requeued=%s failed=%s",
            recovered.requeued,
            recovered.failed,
        )

    def notify_checkouts() -> None:
        try:
            result = create_checkout_expiry_notifications(
                db, warning_seconds=settings.checkout_expiry_warning_seconds
            )
            record_checkout_notification_run(db, result=result)
        except Exception as exc:
            db.rollback()
            record_checkout_notification_run(db, failure_detail=str(exc))
            db.commit()
            raise
        logger.info(
            "checkout_expiry_notification_run_completed created=%s examined=%s",
            result.created,
            result.examined,
        )

    def escalate_approvals() -> None:
        result = create_overdue_approval_escalations(db)
        logger.info(
            "approval_escalation_run_completed created=%s overdue=%s expired=%s",
            result.created,
            result.overdue_requests,
            result.expired_emergency_requests,
        )

    # Recovery first: people wait for it.
    _maintenance_step(db, "job_recovery", recover_jobs)
    _maintenance_step(db, "staging_workflow_recovery", recover_workflows)
    _maintenance_step(db, "checkout_notifications", notify_checkouts)
    _maintenance_step(db, "approval_escalations", escalate_approvals)
    _maintenance_step(db, "backup_status", lambda: notify_backup_problem(db))
    _maintenance_step(
        db, "cad_session_cleanup", lambda: clean_up_expired_sessions(db, get_storage(settings))
    )
    _maintenance_step(db, "assistant_history", lambda: expire_history(db, settings))
    _maintenance_step(db, "search_feedback", lambda: expire_feedback(db, settings))
    _maintenance_step(db, "notification_deliveries", lambda: remove_old_deliveries(db))
    _maintenance_step(db, "knowledge_refreshes", lambda: reconcile_refreshes(db, settings))


class MaintenanceLeader:
    """Holds a session-level advisory lock on a dedicated connection.

    The replica that holds the lock runs maintenance. If its process or connection dies, the lock
    is released and another replica takes over at its next attempt.
    """

    def __init__(self, connect: Callable[[], Connection]) -> None:
        self._connect = connect
        self._connection: Connection | None = None

    def acquire(self) -> bool:
        if self._connection is not None:
            try:
                self._connection.execute(text("SELECT 1"))
                return True
            except Exception:
                logger.warning("maintenance_leader_connection_lost")
                self.release()
        connection = self._connect()
        try:
            acquired = bool(
                connection.execute(select(func.pg_try_advisory_lock(MAINTENANCE_LOCK_KEY))).scalar()
            )
            connection.commit()
        except Exception:
            connection.close()
            raise
        if not acquired:
            connection.close()
            return False
        self._connection = connection
        logger.info("maintenance_leader_acquired")
        return True

    def release(self) -> None:
        if self._connection is None:
            return
        connection, self._connection = self._connection, None
        try:
            connection.execute(select(func.pg_advisory_unlock(MAINTENANCE_LOCK_KEY)))
            connection.commit()
        except Exception:
            pass
        finally:
            connection.close()


def maintenance_loop(settings: Settings, stop: threading.Event) -> None:
    # Look the engine up at call time: the entry point may resize the pool after import.
    leader = MaintenanceLeader(core_db.engine.connect)
    try:
        while not stop.is_set():
            try:
                if leader.acquire():
                    with SessionLocal() as db:
                        run_maintenance(db, settings)
                        maintain_part_drafts(db, settings)
            except Exception:
                logger.exception("general_worker_maintenance_failed")
            stop.wait(settings.maintenance_cleanup_seconds)
    finally:
        leader.release()


def run_save_slot_once(claims: WorkerClaims, settings: Settings) -> bool:
    """Claim and run one staging commit. Returns if there was work."""
    from modelryx.services.staging_workflow import (
        StagingClaimLost,
        claim_staging_workflow,
        fail_staging_workflow,
        process_staging_workflow,
        workflow_data,
    )

    with SessionLocal() as db:
        staging = claim_staging_workflow(db)
        if staging is None:
            return False
        staging_id, claim_id = staging.id, workflow_data(staging)["claim_id"]
        logger.info("staging_workflow_claimed staging_id=%s", staging_id)
        with claims.staging(staging_id):
            try:
                process_staging_workflow(db, staging_id, settings, claim_id)
                logger.info("staging_workflow_finished staging_id=%s", staging_id)
            except StagingClaimLost:
                db.rollback()
                logger.warning("staging_workflow_claim_lost staging_id=%s", staging_id)
            except Exception as exc:
                db.rollback()
                fail_staging_workflow(db, staging_id, exc, claim_id)
                logger.exception("staging_workflow_failed staging_id=%s", staging_id)
        return True


def run_job_slot_once(claims: WorkerClaims, settings: Settings) -> bool:
    """Claim and run one staging commit, new part or processing job. Returns if there was work."""
    from modelryx.cad.part_drafts import (
        PartDraftStopped,
        claim_part_draft,
        fail_part_draft,
        process_part_draft,
    )
    from modelryx.services.processing import (
        ProcessingDeferred,
        claim_job,
        defer_job,
        fail_job,
        process_job,
    )

    if run_save_slot_once(claims, settings):
        return True
    with SessionLocal() as db:
        draft = claim_part_draft(db)
        if draft is not None:
            draft_id, attempt = draft.id, draft.attempt_count
            with claims.draft(draft_id):
                try:
                    process_part_draft(db, draft, settings)
                except Exception as exc:
                    db.rollback()
                    if isinstance(exc, PartDraftStopped):
                        logger.info("part_draft_stopped draft_id=%s", draft_id)
                    else:
                        logger.warning("part_draft_failed draft_id=%s", draft_id, exc_info=exc)
                    fail_part_draft(db, draft_id, attempt, exc, settings)
            return True
        job = claim_job(db)
        if job is None:
            return False
        with claims.job(job.id):
            try:
                process_job(db, job, settings)
            except ProcessingDeferred as deferral:
                # The external worker is starting, unavailable or busy: wait, keep the attempt.
                db.rollback()
                defer_job(db, job, deferral)
            except Exception as exc:
                db.rollback()
                fail_job(db, job, exc)
        return True


def run_refresh_slot_once(claims: WorkerClaims, settings: Settings) -> bool:
    from modelryx.knowledge.refresh import claim_refresh, run_one_refresh

    with SessionLocal() as db:
        refresh_claim = claim_refresh(db)
        if not refresh_claim:
            return False
        with claims.refresh():
            run_one_refresh(db, settings, claim=refresh_claim)
        return True


def run_notification_slot_once(claims: WorkerClaims, settings: Settings) -> bool:
    """Send the next queued emails or webhook call. Deliveries have a lease of their own."""
    from modelryx.services.notification_delivery import deliver_once

    with SessionLocal() as db:
        return deliver_once(db, settings)


def slot_loop(
    name: str,
    run_once: Callable[[WorkerClaims, Settings], bool],
    claims: WorkerClaims,
    settings: Settings,
    stop: threading.Event,
) -> None:
    while not stop.is_set():
        try:
            had_work = run_once(claims, settings)
        except Exception:
            # Keep the slot alive (for example through a database restart); recovery requeues
            # anything this slot had claimed.
            logger.exception("general_worker_slot_failed slot=%s", name)
            had_work = False
        if not had_work:
            stop.wait(settings.worker_poll_seconds)


def run(settings: Settings | None = None, stop: threading.Event | None = None) -> None:
    settings = settings or get_settings()
    stop = stop or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
    claims = WorkerClaims()
    logger.info(
        "worker_started role=%s poll_seconds=%s job_slots=%s refresh_slots=%s",
        settings.processing_worker_role,
        settings.worker_poll_seconds,
        settings.general_worker_concurrency,
        settings.general_worker_refresh_concurrency,
    )
    heartbeat_stop = threading.Event()
    heartbeat = threading.Thread(
        target=heartbeat_loop,
        args=(claims, settings, heartbeat_stop),
        name="general-worker-heartbeat",
        daemon=True,
    )
    heartbeat.start()
    threads = [
        threading.Thread(
            target=maintenance_loop,
            args=(settings, stop),
            name="general-worker-maintenance",
            daemon=True,
        )
    ]
    for index in range(SAVE_SLOTS):
        name = f"save-{index + 1}"
        threads.append(
            threading.Thread(
                target=slot_loop,
                args=(name, run_save_slot_once, claims, settings, stop),
                name=f"general-worker-{name}",
                daemon=True,
            )
        )
    for index in range(settings.general_worker_concurrency):
        name = f"job-{index + 1}"
        threads.append(
            threading.Thread(
                target=slot_loop,
                args=(name, run_job_slot_once, claims, settings, stop),
                name=f"general-worker-{name}",
                daemon=True,
            )
        )
    for index in range(settings.general_worker_refresh_concurrency):
        name = f"refresh-{index + 1}"
        threads.append(
            threading.Thread(
                target=slot_loop,
                args=(name, run_refresh_slot_once, claims, settings, stop),
                name=f"general-worker-{name}",
                daemon=True,
            )
        )
    threads.append(
        threading.Thread(
            target=slot_loop,
            args=("notification-1", run_notification_slot_once, claims, settings, stop),
            name="general-worker-notification-1",
            daemon=True,
        )
    )
    for thread in threads:
        thread.start()
    # Wake regularly so signal handlers run promptly in the main thread.
    while not stop.wait(1.0):
        pass
    logger.info("worker_stopping waiting_for_running_work=%s", claims.snapshot().busy)
    for thread in threads:
        thread.join()
    heartbeat_stop.set()
    claims.changed.set()
    heartbeat.join(timeout=5)
    logger.info("worker_stopped")
