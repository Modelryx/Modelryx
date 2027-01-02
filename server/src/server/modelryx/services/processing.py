import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin

import httpx
from sqlalchemy import String, cast, delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from modelryx.cad.worker_adapter import MissingCADWorkerAdapter
from modelryx.core.audit import record_audit
from modelryx.core.config import Settings, get_settings
from modelryx.core.roles import user_has_permission
from modelryx.core.worker_credentials import WORKER_KEY_HEADER, outbound_worker_key
from modelryx.metadata import MetadataService, accept_part_metadata
from modelryx.metadata.reading import active_configuration, warning_texts
from modelryx.models import (
    Artifact,
    ArtifactFile,
    BomLine,
    BomViewRevision,
    Item,
    ProcessingJob,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
    WorkerHeartbeat,
)
from modelryx.services.artifact_content import (
    artifact_files_for_snapshot,
    has_published_derived_content,
    latest_content_snapshot_id,
)
from modelryx.services.cad_routing import NATIVE_JOB_TYPES, NEUTRAL_JOB_TYPES
from modelryx.services.external_worker_slots import (
    ExternalWorkerBusy,
    advertised_slot_limit,
    external_worker_slot,
)
from modelryx.services.external_workers import (
    JOB_TYPE as EXTERNAL_CAD_JOB_TYPE,
)
from modelryx.services.external_workers import (
    default_worker_unreachable,
    dispatch_order,
    matching_workers,
    supports_model_state,
    validate_capabilities,
)
from modelryx.services.glb_thumbnail import THUMBNAIL_NAME, render_glb_thumbnail, up_axis
from modelryx.services.notifications import notify_processing_failed
from modelryx.services.size_family import KEY as SIZES_KEY
from modelryx.services.size_family import PACKAGE as SIZES_PACKAGE
from modelryx.services.size_family import read_size_family, searchable, size_family
from modelryx.services.storage import StorageProvider, get_storage
from modelryx.services.worker_errors import (
    UNREACHABLE_ERRORS,
    ExternalWorkerJobFailed,
    raise_for_worker_status,
    worker_reason,
)
from modelryx.services.worker_output_policy import allowed_worker_outputs, preferred_worker_outputs
from modelryx.services.worker_polling import read_job_status

MAX_ATTEMPTS = 3
# Heartbeat timeouts without a sign of a job before it counts as lost.
LOST_JOB_HEARTBEAT_TIMEOUTS = 4
GENERAL_WORKER_TYPE = "PROCESSING"
# Advisory lock namespace that keeps two jobs of one revision from running at the same time.
REVISION_CLAIM_LOCK_NAMESPACE = 0x4D52_5631
CLAIM_CANDIDATES = 10
# Where a database session keeps the claim of its worker slot.
JOB_CLAIM = "processing_job_claim"
logger = logging.getLogger("modelryx.worker")
cad_worker_adapter = MissingCADWorkerAdapter()


def generate_revision_thumbnail(
    glb_path: Path, directory: Path, preview_path: Path | None = None, *, cad_system: str
) -> Path | None:
    """A missing thumbnail must not invalidate an otherwise usable CAD preview."""
    destination = directory / THUMBNAIL_NAME
    try:
        render_glb_thumbnail(
            glb_path, destination, preview_path=preview_path, up=up_axis(cad_system)
        )
    except Exception as exc:  # Thumbnail failure must not fail a verified CAD conversion.
        logger.warning("thumbnail_generation_failed glb=%s error=%s", glb_path, exc)
        return None
    return destination


@dataclass(frozen=True)
class ProcessingFailure:
    code: str
    retryable: bool
    suggestion: str


@dataclass(frozen=True)
class AbandonedJobRecovery:
    requeued: int = 0
    failed: int = 0


class ProcessingCancelled(RuntimeError):
    """Raised at a safe boundary after an authorized cancellation request."""


class JobClaimLost(RuntimeError):
    """The job was given to another worker, or closed, while this one still worked on it."""


class ProcessingDeferred(RuntimeError):
    """The job cannot start yet: its external worker is starting, unavailable or busy.

    The general worker puts the job back in the queue after ``delay_seconds`` without using
    one of its attempts (IV-06, IV-07).
    """

    def __init__(self, message: str, delay_seconds: int, *, limited: bool = True):
        super().__init__(message)
        self.delay_seconds = max(1, int(delay_seconds))
        self.limited = limited


class WorkerWaitExceeded(RuntimeError):
    """A worker stayed unavailable for longer than a job may wait for it."""


# Worker error codes that mean the same thing as one of our own failure codes.
EXTERNAL_WORKER_ERROR_CODES = {
    "NATIVE_TIMEOUT": "TIMEOUT",
    "INVENTOR_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "INVENTOR_UNRESPONSIVE": "WORKER_UNAVAILABLE",
    "SOLIDWORKS_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "SOLIDWORKS_UNRESPONSIVE": "WORKER_UNAVAILABLE",
    "SOLIDWORKS_LICENSE_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "SOLIDWORKS_TERMINATION_UNCONFIRMED": "WORKER_UNAVAILABLE",
    "STEP_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "STEP_CONFIGURATION": "WORKER_CONFIGURATION",
    "STEP_TIMEOUT": "TIMEOUT",
    "STEP_CONVERSION_FAILED": "PROCESSING_ERROR",
    "INVALID_OUTPUT": "PROCESSING_ERROR",
    "WORKER_STORAGE": "PROCESSING_ERROR",
    "WORKER_STOPPED": "WORKER_UNAVAILABLE",
    # The worker rejected the source itself (bad package, hash, unreadable file). A more specific
    # code from the message (a missing reference, a protected document) still wins (IV-13).
    "INVALID_INPUT": "INVALID_DOCUMENT",
    "INVALID_SOURCE": "INVALID_DOCUMENT",
    "SOURCE_TOO_LARGE": "RESOURCE_LIMIT",
    "TIMEOUT": "TIMEOUT",
    "JOB_EXPIRED": "TIMEOUT",
    "WORKER_AUTHENTICATION": "WORKER_CONFIGURATION",
    "OUT_OF_MEMORY": "OUT_OF_MEMORY",
    "NATIVE_CRASH": "NATIVE_PROCESS_CRASH",
}
# Each worker puts the name of its CAD system in front of these.
EXTERNAL_WORKER_ERROR_SUFFIXES = (
    ("_TIMEOUT", "TIMEOUT"),
    ("_UNAVAILABLE", "WORKER_UNAVAILABLE"),
    ("_UNRESPONSIVE", "WORKER_UNAVAILABLE"),
    ("_CONNECTION_LOST", "WORKER_UNAVAILABLE"),
    ("_NOT_CONFIGURED", "WORKER_CONFIGURATION"),
    ("_NOT_INSTALLED", "WORKER_CONFIGURATION"),
    ("_PROCESSING_DISABLED", "WORKER_CONFIGURATION"),
    ("_SOURCE_INVALID", "INVALID_DOCUMENT"),
)


def external_worker_error_code(code: str | None) -> str | None:
    """Our failure code for the code of a worker, or None when only its message can tell."""
    if not code:
        return None
    if code in EXTERNAL_WORKER_ERROR_CODES:
        return EXTERNAL_WORKER_ERROR_CODES[code]
    return next(
        (ours for suffix, ours in EXTERNAL_WORKER_ERROR_SUFFIXES if code.endswith(suffix)), None
    )


_WORKER_UNAVAILABLE = ProcessingFailure(
    "WORKER_UNAVAILABLE",
    True,
    "Confirm the required conversion service is running and reachable, then retry.",
)
_WORKER_CONFIGURATION = ProcessingFailure(
    "WORKER_CONFIGURATION",
    False,
    "Correct the worker endpoint or authentication configuration, then retry the stage.",
)
# Text that classify_processing_failure recognises, for codes that need no more than its advice.
_MESSAGE_FOR_CODE = {
    "RESOURCE_LIMIT": "resource limit",
    "OUT_OF_MEMORY": "out of memory",
    "NATIVE_PROCESS_CRASH": "access violation",
}
_INVALID_DOCUMENT = ProcessingFailure(
    "INVALID_DOCUMENT",
    False,
    "Open and repair the source in its CAD application, save a clean copy, and upload it again.",
)


def classify_processing_failure(error: Exception) -> ProcessingFailure:
    """Normalize native/runtime failures without exposing worker-specific internals."""
    message = str(error).casefold()
    if isinstance(error, ProcessingCancelled):
        return ProcessingFailure(
            "CANCELLED",
            False,
            "Start a new processing request if a preview is still required.",
        )
    if isinstance(error, ExternalWorkerJobFailed) and (
        isinstance(error.retryable, bool) or external_worker_error_code(error.code)
    ):
        # The worker's code says what kind of failure it was, so it is not lost to message text
        # (IV-13), and the worker knows whether a retry can help, so a failure has one retry
        # owner (IV-05). Our code and advice still come from the message when it is more specific.
        mapped = external_worker_error_code(error.code)
        base = classify_processing_failure(
            TimeoutError(str(error))
            if mapped == "TIMEOUT"
            else RuntimeError(_MESSAGE_FOR_CODE.get(mapped or "", str(error)))
        )
        if error.code == "SOLIDWORKS_TERMINATION_UNCONFIRMED":
            base = ProcessingFailure(
                "WORKER_UNAVAILABLE", False, "Inspect the SolidWorks host before restarting work."
            )
        elif error.code == "SOLIDWORKS_LICENSE_UNAVAILABLE":
            base = ProcessingFailure(
                "WORKER_UNAVAILABLE", True, "Check the SolidWorks license on the worker host."
            )
        elif mapped == "WORKER_UNAVAILABLE":
            base = _WORKER_UNAVAILABLE
        elif mapped == "WORKER_CONFIGURATION":
            base = _WORKER_CONFIGURATION
        elif mapped == "PROCESSING_ERROR":
            base = ProcessingFailure(
                mapped, False, "Check the worker diagnostics and generated output before retrying."
            )
        elif mapped == "INVALID_DOCUMENT" and base.code == "PROCESSING_ERROR":
            base = _INVALID_DOCUMENT
        retryable = error.retryable if isinstance(error.retryable, bool) else base.retryable
        suggestion = base.suggestion
        if base.code == "PROCESSING_ERROR" and not retryable:
            # The general advice is to retry, which cannot help here.
            suggestion = (
                "Read the message of the worker and correct the cause before generating again."
                if mapped is None
                else suggestion
            )
        return ProcessingFailure(base.code, retryable, suggestion)
    if "model state" in message:
        return ProcessingFailure(
            "MODEL_STATE_UNAVAILABLE",
            False,
            "Select a model state supported by this source and generate again.",
        )
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError, httpx.TimeoutException)):
        return ProcessingFailure(
            "TIMEOUT",
            True,
            "The CAD operation timed out. Retry it; if it repeats, simplify the model "
            "or increase the configured conversion timeout.",
        )
    if (
        (
            isinstance(error, httpx.HTTPStatusError)
            and (error.response.status_code == 429 or error.response.status_code >= 500)
        )
        or isinstance(error, httpx.TransportError)
        or any(
            token in message
            for token in ("connection refused", "could not be reached", "temporarily unavailable")
        )
    ):
        return ProcessingFailure(
            "WORKER_UNAVAILABLE",
            True,
            "Confirm the required conversion service is running and reachable, then retry.",
        )
    if any(
        token in message for token in ("not configured", "authentication", "invalid worker key")
    ):
        return _WORKER_CONFIGURATION
    if any(token in message for token in ("permission denied", "access is denied", "read-only")):
        return ProcessingFailure(
            "SOURCE_ACCESS_DENIED",
            False,
            "Grant the worker read access to every source and write access to its processing "
            "workspace, then retry.",
        )
    if any(token in message for token in ("password protected", "encrypted document")):
        return ProcessingFailure(
            "PROTECTED_DOCUMENT",
            False,
            "Save an unencrypted native CAD copy and upload it again.",
        )
    if any(
        token in message
        for token in (
            "dll load failed",
            "cannot open shared object file",
            "undefined symbol",
            "dependent libraries",
            "shared library",
            "image not found",
        )
    ):
        return ProcessingFailure(
            "NATIVE_DEPENDENCY_MISSING",
            False,
            "Install the missing native library in the worker image and verify that it matches "
            "the supported CAD runtime.",
        )
    if any(
        token in message
        for token in ("missing reference", "referenced file", "no such file", "file not found")
    ):
        return ProcessingFailure(
            "MISSING_REFERENCE",
            False,
            "Add or relink the missing referenced document, upload the complete assembly "
            "package, and retry.",
        )
    if any(
        token in message
        for token in ("unsupported", "workbench", "unknown document type", "no module named")
    ):
        return ProcessingFailure(
            "UNSUPPORTED_CAD_FEATURE",
            False,
            "Install the required CAD application module or convert the source to a "
            "supported assembly model.",
        )
    if any(
        token in message
        for token in (
            "too large",
            "exceeds the configured",
            "max-nodes",
            "max-triangles",
            "resource limit",
        )
    ):
        return ProcessingFailure(
            "RESOURCE_LIMIT",
            False,
            "Reduce model complexity or ask an administrator to review the configured "
            "processing limits.",
        )
    memory_errors = ("out of memory", "memoryerror", "cannot allocate memory")
    if any(token in message for token in memory_errors):
        return ProcessingFailure(
            "OUT_OF_MEMORY",
            True,
            "Retry on a worker with more memory or reduce assembly and tessellation complexity.",
        )
    if any(
        token in message
        for token in ("segmentation fault", "access violation", "process exited with code -11")
    ):
        return ProcessingFailure(
            "NATIVE_PROCESS_CRASH",
            True,
            "Retry once on a healthy worker. If it repeats, quarantine the source and review the "
            "CAD worker crash diagnostic.",
        )
    if any(
        token in message
        for token in (
            "recompute failed",
            "failed to recompute",
            "topological naming",
            "broken shape",
            "invalid shape",
        )
    ):
        return ProcessingFailure(
            "INVALID_MODEL_STATE",
            False,
            "Open the document in its authoring CAD application, repair failed features and "
            "recompute errors, then save and upload a clean copy.",
        )
    if any(
        token in message
        for token in (
            "invalid native",
            "invalid zip",
            "bad zip",
            "corrupt",
            "failed to open",
            "invalid glb",
            "invalid partmetadata",
        )
    ):
        return ProcessingFailure(
            "INVALID_DOCUMENT",
            False,
            "Open and repair the source in its CAD application, save a clean copy, and "
            "upload it again.",
        )
    return ProcessingFailure(
        "PROCESSING_ERROR",
        True,
        "Retry the stage. If it fails again, review the worker diagnostic and repair the "
        "source document.",
    )


def report_cad_worker_heartbeat(
    db: Session,
    settings: Settings,
    *,
    status: str,
    current_job_id: uuid.UUID | None = None,
    detail: str | None = None,
) -> None:
    application_version = cad_worker_adapter.application_version()
    compatibility_state, compatibility_detail = cad_worker_adapter.compatibility()
    compatible = compatibility_state == "COMPATIBLE"
    heartbeat = {
        "worker_type": cad_worker_adapter.worker_type,
        "machine_name": (
            os.environ.get("HOSTNAME") or os.environ.get("COMPUTERNAME") or "cad-worker"
        ),
        "worker_version": cad_worker_adapter.worker_version,
        "application_version": application_version,
        "adapter_version": cad_worker_adapter.worker_version,
        "compatibility_state": compatibility_state,
        "capabilities_json": cad_worker_adapter.capabilities(),
        "status": status if compatible else "DEGRADED",
        "current_job_id": current_job_id,
        "detail": detail or compatibility_detail,
        "last_heartbeat_at": datetime.now(UTC),
    }
    statement = insert(WorkerHeartbeat).values(**heartbeat)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_type, WorkerHeartbeat.machine_name],
            set_={
                key: value
                for key, value in heartbeat.items()
                if key not in {"worker_type", "machine_name"}
            },
        )
    )
    db.commit()


def general_worker_machine_name() -> str:
    return os.environ.get("HOSTNAME") or os.environ.get("COMPUTERNAME") or "worker"


def report_general_worker_heartbeat(
    db: Session,
    *,
    status: str,
    current_job_id: uuid.UUID | None = None,
    running_job_ids: list[uuid.UUID] | None = None,
    running_staging_ids: list[uuid.UUID] | None = None,
    running_refreshes: int = 0,
    concurrency: dict[str, int] | None = None,
) -> None:
    """Upsert this general worker process's heartbeat.

    One row per process. ``running_job_ids`` and ``running_staging_ids`` list every claim the
    process is working on, so recovery leaves them alone while the heartbeat is fresh.
    """
    job_ids = list(running_job_ids or [])
    if current_job_id is not None and current_job_id not in job_ids:
        job_ids.insert(0, current_job_id)
    heartbeat = {
        "worker_type": GENERAL_WORKER_TYPE,
        "machine_name": general_worker_machine_name(),
        "worker_version": "modelryx-server",
        "application_version": None,
        "adapter_version": None,
        "compatibility_state": "COMPATIBLE",
        "capabilities_json": {
            "job_types": [
                "STEP_TO_MODELRYX",
                EXTERNAL_CAD_JOB_TYPE,
                "ASSEMBLY_SOURCE_BUNDLE",
            ],
            "concurrency": dict(concurrency or {"jobs": 1, "refresh": 1}),
            "running_job_ids": [str(job_id) for job_id in job_ids],
            "running_staging_ids": [str(staging_id) for staging_id in running_staging_ids or []],
            "running_refreshes": running_refreshes,
        },
        "status": status,
        "current_job_id": job_ids[0] if job_ids else None,
        "detail": None,
        "last_heartbeat_at": datetime.now(UTC),
    }
    statement = insert(WorkerHeartbeat).values(**heartbeat)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WorkerHeartbeat.worker_type, WorkerHeartbeat.machine_name],
            set_={
                key: value
                for key, value in heartbeat.items()
                if key not in {"worker_type", "machine_name"}
            },
        )
    )
    db.commit()


@dataclass(frozen=True)
class LiveWorkerClaims:
    job_ids: frozenset[uuid.UUID]
    staging_ids: frozenset[uuid.UUID]
    # Whether a general worker, which runs all jobs, has a fresh heartbeat.
    general_worker: bool = False


def _uuid_list(values: object) -> set[uuid.UUID]:
    result: set[uuid.UUID] = set()
    for value in values if isinstance(values, list) else []:
        try:
            result.add(uuid.UUID(str(value)))
        except ValueError:
            continue
    return result


def live_worker_claims(
    db: Session, settings: Settings, *, heartbeat_timeouts: int = 1
) -> LiveWorkerClaims:
    """Jobs and staging workflows that a worker with a fresh heartbeat is working on.

    ``heartbeat_timeouts`` allows for heartbeats that are this many timeouts old.
    """
    cutoff = datetime.now(UTC) - timedelta(
        seconds=settings.worker_heartbeat_timeout_seconds * heartbeat_timeouts
    )
    job_ids: set[uuid.UUID] = set()
    staging_ids: set[uuid.UUID] = set()
    general_worker = False
    rows = db.execute(
        select(
            WorkerHeartbeat.worker_type,
            WorkerHeartbeat.status,
            WorkerHeartbeat.current_job_id,
            WorkerHeartbeat.capabilities_json,
        ).where(WorkerHeartbeat.last_heartbeat_at >= cutoff)
    )
    for worker_type, status, current_job_id, capabilities in rows:
        if status == "BUSY" and current_job_id is not None:
            job_ids.add(current_job_id)
        general_worker = general_worker or worker_type == GENERAL_WORKER_TYPE
        if worker_type == GENERAL_WORKER_TYPE and isinstance(capabilities, dict):
            job_ids |= _uuid_list(capabilities.get("running_job_ids"))
            staging_ids |= _uuid_list(capabilities.get("running_staging_ids"))
    return LiveWorkerClaims(
        job_ids=frozenset(job_ids),
        staging_ids=frozenset(staging_ids),
        general_worker=general_worker,
    )


def assembly_dependency_files(
    db: Session,
    revision: Revision,
    snapshot: RevisionContentSnapshot,
) -> list[ArtifactFile]:
    # Worker publication creates a later snapshot containing the native inputs
    # plus derived preview Artifacts. The assembly BOM remains the one committed
    # on the preceding source snapshot, so reprocessing must inherit it.
    bom_view = db.scalar(
        select(BomViewRevision)
        .join(
            RevisionContentSnapshot,
            RevisionContentSnapshot.id == BomViewRevision.snapshot_id,
        )
        .where(
            BomViewRevision.revision_id == revision.id,
            RevisionContentSnapshot.sequence <= snapshot.sequence,
        )
        .order_by(RevisionContentSnapshot.sequence.desc())
        .limit(1)
    )
    if bom_view is None:
        return []
    child_revision_ids = list(
        db.scalars(
            select(BomLine.child_revision_id)
            .where(BomLine.bom_view_revision_id == bom_view.id)
            .order_by(BomLine.sequence, BomLine.id)
        )
    )
    dependencies: list[ArtifactFile] = []
    seen: set[uuid.UUID] = set()
    for child_revision_id in child_revision_ids:
        if child_revision_id in seen:
            continue
        seen.add(child_revision_id)
        child_snapshot_id = latest_content_snapshot_id(db, child_revision_id)
        files = (
            artifact_files_for_snapshot(
                db,
                child_revision_id,
                child_snapshot_id,
                artifact_types={"CAD_MODEL", "CAD_ASSEMBLY"},
            )
            if child_snapshot_id
            else []
        )
        primary = next(
            (file for file in files if file.role == "PRIMARY"),
            files[0] if files else None,
        )
        if primary is None:
            raise RuntimeError(f"assembly component {child_revision_id} has no current CAD file")
        dependencies.append(primary)
    return dependencies


def index_ai_best_effort(db: Session, revision: Revision, settings: Settings) -> None:
    """Compatibility hook: publication no longer waits on embedding providers."""
    revision_id = revision.id
    try:
        from modelryx.knowledge.refresh import enqueue_refresh

        enqueue_refresh(db, revision_id)
        db.commit()
    except Exception:
        db.rollback()
        logger.error("knowledge_enqueue_failed revision_id=%s", revision_id)


def published_revision_state(metadata_status: str, warnings: list[str] | None = None) -> str:
    """Map successful publication evidence to a consistent revision lifecycle state."""
    return "READY" if metadata_status == "READY" and not warnings else "READY_WITH_WARNINGS"


def duplicate_check_best_effort(db: Session, revision: Revision, settings: Settings) -> None:
    """Create a review report after metadata is ready without blocking processing."""
    try:
        from modelryx.duplicate_detection.reasoner import GatewayDuplicateReasoner
        from modelryx.duplicate_detection.repository import DuplicateDetectionRepository
        from modelryx.duplicate_detection.service import (
            DuplicateDetectionConfig,
            DuplicateDetectionService,
        )
        from modelryx.models import User
        from modelryx.services.ai import AiGateway

        actor = db.get(User, revision.created_by)
        service = DuplicateDetectionService(
            DuplicateDetectionConfig(
                metadata_weight=settings.duplicate_metadata_weight,
                embedding_weight=settings.duplicate_embedding_weight,
                engineering_duplicate_min=settings.duplicate_engineering_min,
                likely_duplicate_min=settings.duplicate_likely_min,
                similar_min=settings.duplicate_similar_min,
            )
        )
        gateway = AiGateway(settings)
        reasoner = GatewayDuplicateReasoner(gateway) if gateway.chat_enabled else None
        check = DuplicateDetectionRepository(
            db,
            service,
            reasoner,
            ai_review_min=settings.duplicate_ai_review_min,
            ai_review_max=settings.duplicate_ai_review_max,
            max_ai_candidates=settings.duplicate_max_ai_candidates,
        ).run(
            revision,
            actor_id=revision.created_by,
            administrator=bool(actor and user_has_permission(actor, "system.administer")),
        )
        db.commit()
        logger.info(
            "duplicate_check_completed revision_id=%s check_id=%s candidates=%s",
            revision.id,
            check.id,
            check.candidate_count_after_filter,
        )
    except Exception:
        db.rollback()
        logger.exception("duplicate_check_failed revision_id=%s", revision.id)


def _revision_has_running_job(revision_id):
    running = aliased(ProcessingJob)
    return exists().where(running.revision_id == revision_id, running.state == "RUNNING")


def claim_job(db: Session) -> ProcessingJob | None:
    """Claim the oldest due job, safely under concurrent workers and replicas.

    Each candidate row is locked with SKIP LOCKED, so two workers never claim the same job and a
    worker never waits for another. Only the row being claimed is locked, so concurrent claimers
    move on to the next candidate. Jobs of a revision that already has a RUNNING job wait, and a
    transaction-scoped advisory lock per revision stops two workers from starting different jobs
    of the same revision at the same moment.
    """
    now = datetime.now(UTC)
    job_types = NATIVE_JOB_TYPES | NEUTRAL_JOB_TYPES | {"ASSEMBLY_SOURCE_BUNDLE"}
    if get_settings().cad_editing_enabled:
        job_types = job_types | {"CAD_SESSION_EXECUTE"}
    eligible = ProcessingJob.type.in_(job_types)
    due = (
        ProcessingJob.state == "PENDING",
        ProcessingJob.available_at <= now,
        eligible,
    )
    candidate_ids = list(
        db.scalars(
            select(ProcessingJob.id)
            .where(*due, ~_revision_has_running_job(ProcessingJob.revision_id))
            .order_by(ProcessingJob.available_at, ProcessingJob.id)
            .limit(CLAIM_CANDIDATES)
        )
    )
    job = None
    for candidate_id in candidate_ids:
        candidate = db.scalar(
            select(ProcessingJob)
            .where(ProcessingJob.id == candidate_id, *due)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if candidate is None:
            continue
        locked = db.scalar(
            select(
                func.pg_try_advisory_xact_lock(
                    REVISION_CLAIM_LOCK_NAMESPACE,
                    func.hashtext(cast(candidate.revision_id, String)),
                )
            )
        )
        # Re-check after the lock: another worker may have committed a claim since the select.
        if locked and not db.scalar(select(_revision_has_running_job(candidate.revision_id))):
            job = candidate
            break
        # Release the row lock so other workers can still take this job later.
        db.rollback()
    if job is None:
        db.rollback()
        return None
    job.state = "RUNNING"
    job.attempt_count += 1
    job.started_at = now
    job.error_detail = None
    db.commit()
    db.refresh(job)
    db.info[JOB_CLAIM] = (job.id, job.attempt_count, job.started_at)
    logger.info(
        "job_claimed job_id=%s revision_id=%s type=%s attempt=%s",
        job.id,
        job.revision_id,
        job.type,
        job.attempt_count,
    )
    return job


def hold_job_claim(db: Session, job: ProcessingJob, *, lock: bool = True) -> None:
    """Stop with ``JobClaimLost`` unless the claim that ``claim_job`` made in ``db`` still counts.

    Recovery gives a job to another worker when this one was silent for too long. Call this
    before each change to the job or its results is saved: the job stays locked until the commit,
    so it cannot be given away in between. Lock the job before other rows, as recovery does.
    """
    claim = db.info.get(JOB_CLAIM)
    if claim is None or claim[0] != job.id:
        return
    statement = select(
        ProcessingJob.state, ProcessingJob.attempt_count, ProcessingJob.started_at
    ).where(ProcessingJob.id == job.id)
    if lock:
        statement = statement.with_for_update()
    # A flush would write the changes that may not be saved.
    with db.no_autoflush:
        current = db.execute(statement).one_or_none()
    if current is None or tuple(current) != ("RUNNING", *claim[1:]):
        raise JobClaimLost("This worker no longer owns the processing job")


def _close_failed_revision(
    db: Session, job: ProcessingJob, revision: Revision | None, failed_stage: str | None
) -> None:
    """Set the state of a revision whose conversion job failed for good."""
    if revision is None or job.type not in NATIVE_JOB_TYPES | NEUTRAL_JOB_TYPES:
        return
    if latest_content_snapshot_id(db, revision.id) != job.snapshot_id:
        return
    preserve_published = revision.state in {"READY", "READY_WITH_WARNINGS"} or (
        has_published_derived_content(db, revision.id)
    )
    revision.state = "READY_WITH_WARNINGS" if preserve_published else "FAILED"
    if not preserve_published and failed_stage in {"VALIDATING", "VALIDATING_OUTPUTS"}:
        revision.metadata_status = "INVALID"


def lost_work_seconds(db: Session, settings: Settings) -> int:
    """How long after its start work that no worker reports counts as lost.

    A general worker reports its work all the time, so a crash shows within a few heartbeats.
    Without any live general worker the reports cannot be trusted, for example just after the
    database was away, and only the long limit counts.
    """
    seconds = settings.processing_stale_seconds
    if live_worker_claims(db, settings).general_worker:
        seconds = min(
            seconds, settings.worker_heartbeat_timeout_seconds * LOST_JOB_HEARTBEAT_TIMEOUTS
        )
    return seconds


def recover_abandoned_jobs(db: Session, settings: Settings) -> AbandonedJobRecovery:
    """Recover expired RUNNING leases while leaving live worker jobs untouched."""
    now = datetime.now(UTC)
    # One late heartbeat must not start a job a second time.
    live_job_ids = set(
        live_worker_claims(
            db, settings, heartbeat_timeouts=LOST_JOB_HEARTBEAT_TIMEOUTS
        ).job_ids
    )
    statement = select(ProcessingJob).where(
        ProcessingJob.state == "RUNNING",
        ProcessingJob.started_at < now - timedelta(seconds=lost_work_seconds(db, settings)),
    )
    if live_job_ids:
        statement = statement.where(ProcessingJob.id.notin_(live_job_ids))
    abandoned = list(db.scalars(statement.with_for_update(skip_locked=True)))
    requeued = 0
    failed = 0
    for job in abandoned:
        diagnostic = dict(job.diagnostics_json or {})
        file_rows = dict(diagnostic.get("files") or {})
        for row in file_rows.values():
            if row.get("status") in {"QUEUE", "PROCESSING"}:
                row.update(
                    status="QUEUE",
                    stage="RECOVERED_AFTER_WORKER_LOSS",
                    message="The previous worker stopped reporting; this file was queued again.",
                )
        warnings = list(diagnostic.get("warnings") or [])
        warnings.append("Recovered after the processing worker stopped reporting.")
        diagnostic.update(files=file_rows, warnings=warnings)
        job.diagnostics_json = diagnostic
        job.progress_percent = 0
        job.started_at = None
        if job.attempt_count < MAX_ATTEMPTS:
            job.state = "PENDING"
            job.stage = "QUEUED"
            job.error_detail = None
            job.available_at = now
            job.finished_at = None
            action = "processing.abandoned_requeued"
            requeued += 1
        else:
            from modelryx.models import DownloadBundle

            failed_stage = job.stage
            job.state = "FAILED"
            job.error_detail = "Processing stopped because the worker lease expired repeatedly"
            job.finished_at = now
            diagnostic["errors"] = [
                {
                    "stage": "ABANDONED",
                    "code": "WORKER_LEASE_EXPIRED",
                    "message": job.error_detail,
                    "retryable": True,
                    "fix_suggestion": (
                        "Confirm the CAD worker is stable and connected, then retry this stage."
                    ),
                }
            ]
            job.diagnostics_json = diagnostic
            bundle = db.scalar(
                select(DownloadBundle).where(DownloadBundle.processing_job_id == job.id)
            )
            if bundle is not None:
                bundle.state = "FAILED"
                bundle.error_detail = job.error_detail
            # Close what waits for the job, as fail_job does.
            if job.type == "CAD_SESSION_EXECUTE":
                from modelryx.cad.execution import fail_cad_execution

                fail_cad_execution(db, job)
            else:
                _close_failed_revision(db, job, db.get(Revision, job.revision_id), failed_stage)
            job.stage = "FAILED"
            if job.type != "CAD_SESSION_EXECUTE":
                notify_processing_failed(db, job)
            action = "processing.abandoned_failed"
            failed += 1
        record_audit(
            db,
            actor_id=None,
            action=action,
            entity_type="revision",
            entity_id=job.revision_id,
            request_id=f"recovery:{job.id}",
            details={"job_id": str(job.id), "attempt_count": job.attempt_count},
        )
    return AbandonedJobRecovery(requeued=requeued, failed=failed)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def run_converter(
    source: Path,
    output_pfg: Path,
    settings: Settings,
    progress_callback: Callable[[str, int, str], None] | None = None,
    cancellation_callback: Callable[[], None] | None = None,
) -> None:
    cad_worker_adapter.convert(
        source,
        output_pfg,
        timeout_seconds=settings.converter_timeout_seconds,
        max_nodes=settings.max_preview_nodes,
        max_triangles=settings.max_preview_triangles,
        progress_callback=progress_callback,
        cancellation_callback=cancellation_callback,
    )


DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class WorkerOutputTooLarge(RuntimeError):
    """A worker output exceeded the size the server is willing to accept."""


def download_worker_output(
    client: httpx.Client,
    url: str,
    destination: Path,
    *,
    headers: dict[str, str],
    max_bytes: int,
    label: str,
    cancellation_callback: Callable[[], None] | None = None,
) -> int:
    """Stream one worker output to ``destination`` without holding it in memory.

    The download is refused up front when the worker announces a larger
    ``Content-Length`` and aborted as soon as the received bytes pass
    ``max_bytes``. A partial file is removed on any failure.
    """
    received = 0
    try:
        with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            declared = response.headers.get("content-length")
            if declared is not None and declared.isdigit() and int(declared) > max_bytes:
                raise WorkerOutputTooLarge(
                    f"{label} is {int(declared)} bytes, over the {max_bytes} byte limit"
                )
            with destination.open("wb") as output_stream:
                for chunk in response.iter_bytes(DOWNLOAD_CHUNK_BYTES):
                    if cancellation_callback:
                        cancellation_callback()
                    received += len(chunk)
                    if received > max_bytes:
                        raise WorkerOutputTooLarge(f"{label} exceeds the {max_bytes} byte limit")
                    output_stream.write(chunk)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return received


PMI_FILENAME = "pmi.glb"
STEP_WORKER_OUTPUTS = {
    # link name: (filename, settings attribute holding the size limit)
    "glb": ("model.glb", "max_preview_glb_bytes"),
    "metadata": ("part-metadata.json", "max_preview_bom_bytes"),
    "preview": ("model-preview.json", "max_preview_bom_bytes"),
    "raw_metadata": ("step-raw-metadata.json", "max_preview_bom_bytes"),
    # Pictures of dimensions and tolerances. Only models that have some offer this link.
    "pmi": (PMI_FILENAME, "max_preview_glb_bytes"),
}
OPTIONAL_STEP_WORKER_OUTPUTS = {"pmi"}


class StepWorkerNotReady(RuntimeError):
    """The STEP worker cannot be reached, is starting, or has a full queue."""

    def __init__(self, response: httpx.Response | None = None):
        super().__init__("The STEP worker is not ready")
        self.response = response


def run_step_processing_job(
    source: Path,
    output_directory: Path,
    settings: Settings,
    *,
    cancellation_callback: Callable[[], None] | None = None,
    job_id: uuid.UUID | None = None,
    accepted_callback: Callable[[], None] | None = None,
) -> dict:
    """Submit a STEP document and download the worker's complete output set.

    Raises StepWorkerNotReady when the worker has not taken the document, so it can be sent later.
    """
    if cancellation_callback is not None and job_id is None:
        raise ValueError("Cancellable geometry requests require a unique processing job ID")
    step_key = outbound_worker_key(settings, settings.step_worker_url)
    if not step_key:
        raise RuntimeError("STEP worker authentication is not configured")
    base_url = settings.step_worker_url.rstrip("/") + "/"
    headers = {
        WORKER_KEY_HEADER: step_key,
        "Idempotency-Key": f"step:{job_id}:{sha256_file(source)}"
        if job_id
        else f"step:{sha256_file(source)}",
    }
    timeout = httpx.Timeout(settings.converter_timeout_seconds)
    with httpx.Client(timeout=timeout) as client, source.open("rb") as stream:
        try:
            created = client.post(
                urljoin(base_url, "api/v1/jobs"),
                headers=headers,
                files={"source": (source.name, stream, "model/step")},
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise StepWorkerNotReady() from error
        if created.status_code in {429, 503}:
            raise StepWorkerNotReady(created)
        raise_for_worker_status(created, "STEP")
        record = created.json()
        if accepted_callback:
            accepted_callback()
        status_url = urljoin(base_url, record["links"]["self"].lstrip("/"))
        deadline = time.monotonic() + settings.converter_timeout_seconds

        def check_cancelled() -> None:
            if cancellation_callback:
                try:
                    cancellation_callback()
                except ProcessingCancelled:
                    try:
                        client.post(status_url.rstrip("/") + "/cancel", headers=headers)
                    except httpx.HTTPError:
                        pass
                    raise

        def wait(seconds: float) -> None:
            time.sleep(seconds)
            check_cancelled()
            if time.monotonic() >= deadline:
                raise RuntimeError("STEP processing timed out")

        while True:
            check_cancelled()
            state = str(record.get("state", "")).upper()
            if state == "READY":
                output_directory.mkdir(parents=True, exist_ok=True)
                for link_name, (filename, limit_name) in STEP_WORKER_OUTPUTS.items():
                    if cancellation_callback:
                        cancellation_callback()
                    if (
                        link_name in OPTIONAL_STEP_WORKER_OUTPUTS
                        and link_name not in record["links"]
                    ):
                        continue
                    download_worker_output(
                        client,
                        urljoin(base_url, record["links"][link_name].lstrip("/")),
                        output_directory / filename,
                        headers=headers,
                        max_bytes=int(getattr(settings, limit_name)),
                        label=f"STEP worker output {filename}",
                        cancellation_callback=cancellation_callback,
                    )
                return record
            if state == "FAILED":
                message = str(record.get("error") or "STEP processing failed")
                raise TimeoutError(message) if record.get("timed_out") else RuntimeError(message)
            if state == "CANCELLED":
                raise ProcessingCancelled(
                    str(record.get("error") or "STEP conversion was cancelled")
                )
            if time.monotonic() >= deadline:
                raise RuntimeError("STEP processing timed out")
            time.sleep(max(0.1, settings.worker_poll_seconds))
            # Not cancelled when this gives up: a retry has the same key and joins the conversion,
            # but would get the cancelled job back.
            record = read_job_status(client, status_url, headers=headers, wait=wait)


def validate_dependency_output(report: object) -> None:
    """Validate a worker's published inventory without resolving paths on the server."""
    if not isinstance(report, dict) or report.get("contract_version") != "1.0":
        raise RuntimeError("Unsupported dependency report")
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise RuntimeError("Missing dependency report summary")
    for field, count in (
        ("files", "file_count"),
        ("references", "resolved_reference_count"),
        ("document_links", "document_link_count"),
        ("missing_references", "missing_reference_count"),
        ("duplicate_filenames", "duplicate_filename_count"),
    ):
        records = report.get(field)
        if (
            not isinstance(records, list)
            or not all(isinstance(record, dict) for record in records)
            or type(summary.get(count)) is not int
            or summary[count] != len(records)
        ):
            raise RuntimeError("Invalid dependency report inventory")
    paths = set()
    roots = []
    for entry in report["files"]:
        path = entry.get("logical_path")
        if (
            not isinstance(path, str)
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or "\\" in path
            or ":" in path
            or path in paths
        ):
            raise RuntimeError("Invalid dependency file path")
        paths.add(path)
        if entry.get("is_root") is True:
            roots.append(path)
    if roots != [report.get("root_logical_path")]:
        raise RuntimeError("Invalid dependency root")
    for collection in ("document_links", "references"):
        for edge in report[collection]:
            for field in ("parent_logical_path", "child_logical_path"):
                if not isinstance(edge.get(field), str) or edge[field] not in paths:
                    raise RuntimeError("Invalid dependency link")
    if report["missing_references"] and report.get("isolated_reopen_validated") is True:
        raise RuntimeError("Incomplete dependency report claims isolated reopening")


def external_output_filename(role: str, cad_system: str, index: int) -> str:
    """Return a safe local filename that preserves the output's meaningful suffix."""
    names = {
        "native-snapshot": f"{cad_system}.snapshot.json",
        "part-metadata": "part-metadata.json",
        "model-preview": "model-preview.json",
        "xref-dependencies": "xref-dependencies.json",
        "dependency-report": "dependency-report.json",
        "step": "model.step",
        "mesh-stl": "model.stl",
        "mesh-3mf": "model.3mf",
        "size-family": SIZES_PACKAGE,
        "glb": "model.glb",
        "drawing-pdf": "drawing.pdf",
        "component-geometry": "component-meshes.zip",
        "drawing-representations": "drawing-representations.zip",
        "presentation-representations": "presentation-representations.zip",
        "manufacturing-outputs": "manufacturing-outputs.zip",
        "pmi": PMI_FILENAME,
    }
    return names.get(role, f"output-{index}")


def prepare_external_source_upload(
    storage: StorageProvider,
    source_artifact: ArtifactFile,
    source_files: list[ArtifactFile],
    workspace: Path,
    cad_system: str,
) -> tuple[Path, str]:
    """Create a native upload preserving the authoritative package paths."""
    if not storage.exists(source_artifact.storage_key):
        raise RuntimeError("verified native source is unavailable")
    if len(source_files) <= 1:
        source_path = storage.download_to(
            source_artifact.storage_key,
            workspace / "source" / Path(source_artifact.original_filename).name,
        )
        return source_path, source_artifact.original_filename

    package_path = workspace / f"{cad_system}-package.zip"
    used: dict[str, str] = {}
    root_path: str | None = None
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for artifact in source_files:
            candidate = (
                str(artifact.reference_name or artifact.original_filename)
                .replace("\\", "/")
                .strip("/")
            )
            if candidate.upper() in {"MODEL", "PRIMARY", "SECONDARY", "AUXILIARY"}:
                candidate = Path(artifact.original_filename).name
            logical_path = PurePosixPath(candidate)
            if logical_path.is_absolute() or ".." in logical_path.parts or not logical_path.name:
                raise RuntimeError(f"assembly contains unsafe component path {candidate}")
            archive_name = logical_path.as_posix()
            normalized = archive_name.casefold()
            prior_hash = used.get(normalized)
            if prior_hash is not None:
                if prior_hash != artifact.sha256:
                    raise RuntimeError(
                        f"assembly contains different component files at {archive_name}"
                    )
                continue
            try:
                with storage.local_file(artifact.storage_key) as stored_path:
                    package.write(stored_path, archive_name)
            except FileNotFoundError as exc:
                raise RuntimeError(
                    f"verified assembly component is unavailable: {archive_name}"
                ) from exc
            used[normalized] = artifact.sha256
            if artifact.id == source_artifact.id:
                root_path = archive_name
    if root_path is None:
        raise RuntimeError("verified native assembly root is missing from its package")
    return package_path, root_path


def validate_model_preview(preview: object) -> dict:
    """Validate the CAD-worker-owned viewer navigation contract."""
    if not isinstance(preview, dict) or preview.get("schemaVersion") != 1:
        raise RuntimeError("CAD worker produced an invalid model preview schema")
    root_id = preview.get("rootOccurrenceId")
    items = preview.get("items")
    if not isinstance(root_id, str) or not root_id or not isinstance(items, list):
        raise RuntimeError("CAD worker produced an invalid model preview document")
    occurrence_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise RuntimeError("CAD worker produced an invalid model preview item")
        occurrence_id = item.get("occurrenceId")
        if not isinstance(occurrence_id, str) or not occurrence_id:
            raise RuntimeError("CAD worker preview item is missing an occurrence ID")
        if occurrence_id in occurrence_ids:
            raise RuntimeError("CAD worker preview contains duplicate occurrence IDs")
        occurrence_ids.add(occurrence_id)
        render_ids = item.get("renderOccurrenceIds")
        if render_ids is not None and (
            not isinstance(render_ids, list)
            or not render_ids
            or any(not isinstance(value, str) or not value for value in render_ids)
        ):
            raise RuntimeError("CAD worker preview contains invalid render occurrence IDs")
    if root_id not in occurrence_ids:
        raise RuntimeError("CAD worker preview root does not exist in its item list")
    for item in items:
        parent_id = item.get("parentOccurrenceId")
        if parent_id is not None and parent_id not in occurrence_ids:
            raise RuntimeError("CAD worker preview contains an unknown parent occurrence")
    return preview


def update_stage(db: Session, job: ProcessingJob, stage: str, progress: int) -> None:
    hold_job_claim(db, job)
    if stage == "PUBLISHING":
        # Serialize publication against the cancellation endpoint's job-row lock.
        db.scalar(select(ProcessingJob).where(ProcessingJob.id == job.id).with_for_update())
        check_processing_cancelled(db, job)
    job.stage = stage
    job.progress_percent = progress
    db.commit()


def check_processing_cancelled(db: Session, job: ProcessingJob) -> None:
    """Stop when somebody cancelled the job, or when it belongs to another worker."""
    hold_job_claim(db, job, lock=False)
    db.refresh(job, attribute_names=["diagnostics_json"])
    cancellation = (job.diagnostics_json or {}).get("cancellation") or {}
    if cancellation.get("requested") is True:
        raise ProcessingCancelled("Processing was cancelled by an authorized user")


def update_file_stages(
    db: Session,
    job: ProcessingJob,
    files: list[ArtifactFile],
    status: str,
    *,
    message: str | None = None,
    stage: str | None = None,
) -> None:
    hold_job_claim(db, job)
    diagnostics = dict(job.diagnostics_json or {})
    rows = dict(diagnostics.get("files") or {})
    for file in files:
        row = {
            "logical_path": file.reference_name or file.original_filename,
            "status": status,
        }
        if message:
            row["message"] = message
        if stage:
            row["stage"] = stage
        rows[str(file.id)] = row
    diagnostics["files"] = rows
    job.diagnostics_json = diagnostics
    db.commit()


def materialize_cad_workspace(
    storage: StorageProvider,
    source_artifact: ArtifactFile,
    dependencies: list[ArtifactFile],
    work_directory: Path,
) -> Path:
    """Copy a native package without flattening its logical directory structure."""
    copied_paths: dict[str, str] = {}
    converter_source: Path | None = None
    for artifact in [source_artifact, *dependencies]:
        reference_name = str(artifact.reference_name or "").replace("\\", "/")
        # reference_name may be a semantic role such as MODEL rather than a file path.
        # Preserve it only when it identifies a native CAD document; otherwise
        # materialize the stored source under its original filename and extension.
        logical_name = (
            reference_name
            if PurePosixPath(reference_name).suffix
            else Path(artifact.original_filename).name
        )
        logical_path = PurePosixPath(logical_name.replace("\\", "/"))
        if logical_path.is_absolute() or ".." in logical_path.parts or not logical_path.name:
            raise RuntimeError(f"assembly contains unsafe component path {logical_name}")
        normalized = logical_path.as_posix().casefold()
        prior_hash = copied_paths.get(normalized)
        if prior_hash is not None and prior_hash != artifact.sha256:
            raise RuntimeError(
                f"assembly contains different component files at {logical_path.as_posix()}"
            )
        destination = work_directory.joinpath(*logical_path.parts)
        if prior_hash is None:
            destination.parent.mkdir(parents=True, exist_ok=True)
            storage.download_to(artifact.storage_key, destination)
            copied_paths[normalized] = artifact.sha256
        if artifact.id == source_artifact.id:
            converter_source = destination
    if converter_source is None:
        raise RuntimeError("verified native artifact is missing")
    return converter_source


# Compatibility alias for integrations importing the old helper name.
materialize_freecad_workspace = materialize_cad_workspace


def is_valid_glb2(path: Path) -> bool:
    """Check the GLB 2.0 header against the file size without reading the body."""
    size = path.stat().st_size
    with path.open("rb") as model:
        header = model.read(12)
    return (
        size >= 12
        and header[:4] == b"glTF"
        and int.from_bytes(header[4:8], "little") == 2
        and int.from_bytes(header[8:12], "little") == size
    )


def read_converter_package(
    package_path: Path, destination: Path, settings: Settings
) -> tuple[Path, Path, dict, dict]:
    if package_path.stat().st_size > settings.max_preview_package_bytes:
        raise RuntimeError("converter package exceeds the configured size limit")
    with zipfile.ZipFile(package_path) as package:
        members = {item.filename: item for item in package.infolist()}
        missing = {"manifest.json", "model.glb", "model-preview.json"} - members.keys()
        if missing:
            raise RuntimeError(f"converter package is missing: {', '.join(sorted(missing))}")
        if members["model.glb"].file_size > settings.max_preview_glb_bytes:
            raise RuntimeError("converted GLB exceeds the configured size limit")
        if members["model-preview.json"].file_size > settings.max_preview_bom_bytes:
            raise RuntimeError("converted model preview exceeds the configured size limit")
        glb_path = destination / "model.glb"
        bom_path = destination / "model-preview.json"
        for member, target in (("model.glb", glb_path), ("model-preview.json", bom_path)):
            with package.open(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output, DOWNLOAD_CHUNK_BYTES)
        manifest = json.loads(package.read("manifest.json"))
        diagnostics = (
            json.loads(package.read("diagnostics.json"))
            if "diagnostics.json" in members
            else {"warnings": [], "statistics": {}}
        )
    if not is_valid_glb2(glb_path):
        raise RuntimeError("converter produced an invalid GLB 2.0 header")
    bom = json.loads(bom_path.read_text(encoding="utf-8"))
    if bom.get("schemaVersion") != 1 or not isinstance(bom.get("items"), list):
        raise RuntimeError("converter produced an invalid BOM document")
    if (
        manifest.get("format") != "Modelryx Graphics"
        or manifest.get("version") != 1
        or manifest.get("model") != "model.glb"
        or manifest.get("modelPreview") != "model-preview.json"
    ):
        raise RuntimeError("converter produced an invalid package manifest")
    return glb_path, bom_path, bom, diagnostics


def read_worker_metadata_sidecars(package_path: Path) -> tuple[dict, dict]:
    raw_path = package_path.with_suffix(".cad-raw-metadata.json")
    part_path = package_path.with_suffix(".part-metadata.json")
    if not raw_path.is_file() or not part_path.is_file():
        raise RuntimeError("converter did not produce CAD metadata sidecars")
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    part = json.loads(part_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError("converter produced invalid CAD raw metadata")
    if not isinstance(part, dict):
        raise RuntimeError("converter produced an invalid PartMetadata document")
    try:
        part = accept_part_metadata(part)
    except ValueError as exc:
        raise RuntimeError(f"converter produced invalid PartMetadata: {exc}") from exc
    return raw, part


def read_cad_drawing_previews(
    package_path: Path, destination: Path, settings: Settings
) -> list[Path]:
    """Extract validated optional TechDraw PNG representations from a PFG."""
    results: list[Path] = []
    with zipfile.ZipFile(package_path) as package:
        members = {item.filename: item for item in package.infolist()}
        try:
            manifest = json.loads(package.read("manifest.json"))
        except (KeyError, json.JSONDecodeError) as exc:
            raise RuntimeError("converter produced an invalid package manifest") from exc
        drawings = manifest.get("drawings", [])
        if not isinstance(drawings, list):
            raise RuntimeError("converter produced an invalid drawing preview manifest")
        for entry in drawings[:100]:
            name = entry.get("file") if isinstance(entry, dict) else None
            path = PurePosixPath(str(name or ""))
            if (
                len(path.parts) != 2
                or path.parts[0] != "drawings"
                or path.suffix.casefold() != ".png"
                or path.name != str(name).rsplit("/", 1)[-1]
                or str(path) not in members
            ):
                raise RuntimeError("converter produced an unsafe drawing preview path")
            if members[str(path)].file_size > settings.max_image_preview_bytes:
                raise RuntimeError("converted drawing preview exceeds the configured size limit")
            output = destination / path.name
            output.write_bytes(package.read(str(path)))
            if not output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("converter produced an invalid drawing preview image")
            results.append(output)
    return results


def read_worker_drawing_representations(
    package_path: Path, destination: Path, settings: Settings
) -> tuple[dict, list[Path]]:
    """Validate and extract a external worker's related drawing bundle."""
    extracted: list[Path] = []
    with zipfile.ZipFile(package_path) as package:
        members = {item.filename: item for item in package.infolist()}
        try:
            manifest = json.loads(package.read("manifest.json"))
        except (KeyError, json.JSONDecodeError) as exc:
            raise RuntimeError("external CAD worker produced an invalid drawing manifest") from exc
        drawings = manifest.get("drawings", [])
        if not isinstance(drawings, list):
            raise RuntimeError("external CAD worker produced an invalid drawing manifest")
        normalized_drawings: list[dict] = []
        for index, entry in enumerate(drawings[:100], start=1):
            if not isinstance(entry, dict):
                raise RuntimeError("external CAD worker produced an invalid drawing entry")
            member_name = str(entry.get("file") or "")
            member_path = PurePosixPath(member_name)
            if (
                len(member_path.parts) != 1
                or member_path.suffix.casefold() != ".pdf"
                or member_name not in members
            ):
                raise RuntimeError("external CAD worker produced an unsafe drawing path")
            if members[member_name].file_size > settings.max_pdf_preview_bytes:
                raise RuntimeError("external CAD drawing exceeds the configured size limit")
            source = str(entry.get("source") or member_path.stem).replace("\\", "/")
            source_name = Path(source).stem
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", source_name).strip("-._")[:80]
            output = destination / f"drawing-{index:04d}-{safe_name or 'drawing'}.pdf"
            output.write_bytes(package.read(member_name))
            if not output.read_bytes().startswith(b"%PDF-"):
                raise RuntimeError("external CAD worker produced an invalid drawing PDF")
            extracted.append(output)
            normalized_drawings.append({**entry, "file": output.name, "source": source})
        if len(drawings) > len(normalized_drawings):
            manifest["discoveryComplete"] = False
        return {**manifest, "drawings": normalized_drawings}, extracted


def _failed_drawings(failures: list) -> str:
    """The drawings that the worker could not export, and its reasons, for people."""
    named = []
    for failure in failures[:5]:
        row = failure if isinstance(failure, dict) else {}
        # Only the name: a path of the worker computer says nothing to other people.
        source = str(row.get("source") or "").replace("\\", "/").rsplit("/", 1)[-1][:255]
        reason = " ".join(str(row.get("error") or "").split())[:200].rstrip(".")
        if source or reason:
            named.append(f"{source} ({reason})" if source and reason else source or reason)
    if not named:
        return ""
    more = f", and {len(failures) - len(named)} more" if len(failures) > len(named) else ""
    return f"Not exported: {', '.join(named)}{more}. "


def merge_related_drawing_metadata(part_metadata: dict, manifest: dict) -> dict:
    """Add related drawing facts to otherwise model-centric PartMetadata 2.0."""
    from modelryx.metadata.upgrade import upgrade_drawings
    from modelryx.metadata.version2 import validate_part_metadata_v2

    drawings = manifest.get("drawings", [])
    failures = manifest.get("failures", [])
    discovered = manifest.get("discoveryComplete", True)
    if (
        not isinstance(drawings, list)
        or not isinstance(failures, list)
        or not isinstance(discovered, bool)
    ):
        raise RuntimeError("external CAD worker produced invalid drawing coverage")
    if failures or not discovered:
        # A successful PDF can have complete annotations even when other PDFs are missing.
        quality = part_metadata["quality"]
        inventory = {"status": "partial", "found": len(drawings)}
        if discovered:
            inventory["skipped"] = len(failures)
        warning = {
            "code": "RELATED_DRAWINGS_INCOMPLETE",
            "text": (
                f"Related drawings exported: {len(drawings)}. Failed: {len(failures)}. "
                + _failed_drawings(failures)
                + ("" if discovered else "Discovery was incomplete. ")
                + "The total tolerance count is unknown."
            ),
        }
        part_metadata = {
            **part_metadata,
            "quality": {
                **quality,
                "sections": {**quality["sections"], "related_drawings": inventory},
                "warnings": [*quality["warnings"], warning],
            },
        }
    if not drawings:
        return validate_part_metadata_v2(part_metadata)
    records: list[dict] = []
    sheets: list[dict] = []
    for index, drawing in enumerate(drawings, start=1):
        if not isinstance(drawing, dict):
            raise RuntimeError("external CAD worker produced an invalid drawing entry")
        source = str(drawing.get("source") or drawing.get("file") or f"drawing-{index}")
        drawing_sheets = drawing.get("sheets", [])
        if not isinstance(drawing_sheets, list):
            drawing_sheets = []
        stable_id = "related-drawing-" + hashlib.sha256(source.encode()).hexdigest()[:24]
        record = {
            "stable_id": stable_id,
            "filename": str(drawing.get("file") or f"drawing-{index:04d}.pdf"),
            "mime_type": "application/pdf",
            "entities": drawing.get("entities"),
        }
        if "toleranceCoverageComplete" in drawing:
            record["tolerance_coverage_complete"] = drawing["toleranceCoverageComplete"]
        if drawing_sheets:
            record["page_count"] = len(drawing_sheets)
        records.append(record)
        for sheet_index, sheet in enumerate(drawing_sheets, start=1):
            if isinstance(sheet, dict):
                sheets.append(
                    {
                        **sheet,
                        "stable_id": str(
                            sheet.get("id")
                            or sheet.get("stable_id")
                            or f"{stable_id}-sheet-{sheet_index}"
                        ),
                        "source_path": source,
                        "drawing_name": str(drawing.get("displayName") or Path(source).stem),
                    }
                )
    try:
        related = upgrade_drawings(records, sheets)
        return validate_part_metadata_v2(
            {**part_metadata, "drawings": [*part_metadata.get("drawings", []), *related]}
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("external CAD worker produced incompatible drawing metadata") from exc


def is_cad_drawing_preview(db: Session, artifact_file: ArtifactFile) -> bool:
    if artifact_file.kind != "IMAGE" or artifact_file.mime_type != "image/png":
        return False
    container = (
        db.get(Artifact, artifact_file.artifact_id)
        if artifact_file.artifact_id is not None
        else None
    )
    return bool(
        container is not None
        and container.classification == "DERIVED"
        and bool(container.generator)
    )


def store_output(
    db: Session,
    storage: StorageProvider,
    revision: Revision,
    source_snapshot: RevisionContentSnapshot,
    *,
    kind: str,
    filename: str,
    mime_type: str,
    source: Path,
    generator: str | None = None,
    generator_version: str | None = None,
) -> ArtifactFile:
    source_files = artifact_files_for_snapshot(
        db,
        revision.id,
        source_snapshot.id,
        artifact_types={"CAD_MODEL", "CAD_ASSEMBLY", "DRAWING", "STEP"},
    )
    source_file = next(
        (file for file in source_files if file.role == "PRIMARY"),
        source_files[0] if source_files else None,
    )
    if source_file is None:
        raise RuntimeError("verified native artifact is missing")
    source_container = (
        db.get(Artifact, source_file.artifact_id) if source_file.artifact_id else None
    )
    if source_container is None:
        source_container = Artifact(
            artifact_type="CAD_ASSEMBLY" if len(source_files) > 1 else "CAD_MODEL",
            name=source_file.original_filename,
            classification="AUTHORITATIVE",
            source="USER",
            state="READY",
            created_by=revision.created_by,
        )
        db.add(source_container)
        db.flush()
        source_file.artifact_id = source_container.id
        source_file.reference_name = source_file.reference_name or "MODEL"
        source_file.role = source_file.role or "PRIMARY"
        db.add(
            RevisionArtifactRelation(
                revision_id=revision.id,
                artifact_id=source_container.id,
                relation_type="SPECIFICATION",
                sequence=0,
                is_primary=True,
                created_by=revision.created_by,
            )
        )
        db.flush()

    container = Artifact(
        artifact_type={
            "GLB": "GLB",
            "PDF": "PDF",
            "IMAGE": "IMAGE",
            "METADATA": "METADATA",
            "OTHER": "OTHER",
            "BUNDLE": "OTHER",
        }.get(kind, "METADATA"),
        name=filename,
        classification="DERIVED",
        source="WORKER",
        derived_from_artifact_id=source_container.id,
        generator=generator or cad_worker_adapter.generator,
        generator_version=generator_version,
        state="READY",
        created_by=revision.created_by,
    )
    db.add(container)
    db.flush()
    relation = RevisionArtifactRelation(
        revision_id=revision.id,
        artifact_id=container.id,
        relation_type=(
            "REPRESENTATION" if kind in {"GLB", "PDF", "IMAGE", "BUNDLE"} else "ANALYSIS"
        ),
        sequence={
            "GLB": 100,
            "PDF": 105,
            "IMAGE": 107,
            "METADATA": 110,
            "OTHER": 120,
            "BUNDLE": 130,
        }.get(kind, 199),
        is_primary=False,
        created_by=revision.created_by,
    )
    db.add(relation)
    db.flush()
    artifact_id = uuid.uuid4()
    storage_key = (
        f"parts/{revision.part_id}/revisions/{revision.id}/artifacts/{artifact_id}/{filename}"
    )
    byte_size = source.stat().st_size
    sha256 = sha256_file(source)
    storage.put_file(storage_key, source)
    artifact = ArtifactFile(
        id=artifact_id,
        artifact_id=container.id,
        reference_name={
            "GLB": "MODEL",
            "PDF": "DRAWING",
            "IMAGE": "PRESENTATION",
            "METADATA": "PREVIEW",
            "OTHER": "RAW_METADATA",
            "BUNDLE": "BUNDLE",
        }.get(kind, "CONTENT"),
        role="PRIMARY",
        revision_id=revision.id,
        kind=kind,
        storage_key=storage_key,
        original_filename=filename,
        mime_type=mime_type,
        byte_size=byte_size,
        sha256=sha256,
        state="VERIFIED",
        required=False,
    )
    db.add(artifact)
    return artifact


def publish_worker_outputs(
    db: Session,
    revision: Revision,
    source_snapshot: RevisionContentSnapshot,
    outputs: list[ArtifactFile],
    *,
    retain_derived: bool = False,
    replace_derived_from_artifact_id: uuid.UUID | None = None,
) -> RevisionContentSnapshot | None:
    """Refresh derived associations without creating or changing a CAD source version."""
    # CAD commits lock the same Revision row. Serialize the baseline check and
    # derived replacement with commits and other worker publications.
    lifecycle = db.scalar(
        select(Revision.lifecycle_state).where(Revision.id == revision.id).with_for_update()
    )
    if lifecycle != "WORKING" or latest_content_snapshot_id(db, revision.id) != source_snapshot.id:
        return None
    existing = list(
        db.execute(
            select(
                RevisionContentSnapshotArtifact.relation_id,
                RevisionContentSnapshotArtifact.sequence,
                Artifact.classification,
                Artifact.derived_from_artifact_id,
            )
            .join(
                RevisionArtifactRelation,
                RevisionArtifactRelation.id == RevisionContentSnapshotArtifact.relation_id,
            )
            .join(Artifact, Artifact.id == RevisionArtifactRelation.artifact_id)
            .where(RevisionContentSnapshotArtifact.snapshot_id == source_snapshot.id)
        ).all()
    )
    replaced_ids = [
        relation_id
        for relation_id, _, classification, derived_from in existing
        if classification == "DERIVED"
        and (
            not retain_derived
            or (
                replace_derived_from_artifact_id is not None
                and derived_from == replace_derived_from_artifact_id
            )
        )
    ]
    artifact_ids = {output.artifact_id for output in outputs if output.artifact_id}
    output_relation_ids = list(
        db.scalars(
            select(RevisionArtifactRelation.id)
            .join(Artifact, Artifact.id == RevisionArtifactRelation.artifact_id)
            .where(
                RevisionArtifactRelation.revision_id == revision.id,
                RevisionArtifactRelation.artifact_id.in_(artifact_ids),
                Artifact.classification == "DERIVED",
            )
            .order_by(RevisionArtifactRelation.sequence, RevisionArtifactRelation.id)
        )
    )
    if len(output_relation_ids) != len(artifact_ids) or len(artifact_ids) != len(outputs):
        raise RuntimeError("Worker publication requires revision-scoped derived artifacts")
    if replaced_ids:
        db.execute(
            delete(RevisionContentSnapshotArtifact).where(
                RevisionContentSnapshotArtifact.snapshot_id == source_snapshot.id,
                RevisionContentSnapshotArtifact.relation_id.in_(replaced_ids),
            )
        )
    retained_ids = {row[0] for row in existing} - set(replaced_ids)
    sequence = max((row[1] for row in existing), default=-1) + 1
    for relation_id in output_relation_ids:
        if relation_id not in retained_ids:
            db.add(
                RevisionContentSnapshotArtifact(
                    snapshot_id=source_snapshot.id,
                    relation_id=relation_id,
                    sequence=sequence,
                )
            )
            sequence += 1
    return source_snapshot


def process_step_job(db: Session, job: ProcessingJob, settings: Settings) -> None:
    update_stage(db, job, "INSPECTING", 10)
    revision = db.get(Revision, job.revision_id)
    source_snapshot = db.get(RevisionContentSnapshot, job.snapshot_id)
    source_files = (
        artifact_files_for_snapshot(db, revision.id, source_snapshot.id, artifact_types={"STEP"})
        if revision is not None and source_snapshot is not None
        else []
    )
    source_artifact = next(
        (file for file in source_files if file.role == "PRIMARY"),
        source_files[0] if source_files else None,
    )
    if revision is None or source_snapshot is None or source_artifact is None:
        raise RuntimeError("verified STEP artifact is missing")
    storage = get_storage(settings)
    if not storage.exists(source_artifact.storage_key):
        raise RuntimeError("verified STEP source is unavailable")
    with (
        tempfile.TemporaryDirectory(prefix=f"modelryx-step-{job.id}-") as directory,
        storage.local_file(source_artifact.storage_key) as source,
    ):
        output_glb = Path(directory) / "model.glb"
        preview_path = Path(directory) / "model-preview.json"
        metadata_path = Path(directory) / "part-metadata.json"
        raw_metadata_path = Path(directory) / "step-raw-metadata.json"
        update_stage(db, job, "CONVERTING", 35)
        try:
            worker_result = run_step_processing_job(
                source,
                Path(directory),
                settings,
                cancellation_callback=lambda: check_processing_cancelled(db, job),
                job_id=job.id,
                accepted_callback=lambda: _end_wait_for_worker(db, job),
            )
        except StepWorkerNotReady as error:
            _wait_for_external_worker(job, settings, "STEP", error.response)
            raise
        worker_version = str(worker_result.get("worker_version") or "").strip()
        if not worker_version:
            raise RuntimeError("STEP worker did not report its version")
        hold_job_claim(db, job)
        job.converter_version = worker_version
        job.cache_key = hashlib.sha256(
            f"{source_artifact.sha256}:step:{worker_version}".encode()
        ).hexdigest()
        db.commit()
        update_stage(db, job, "VALIDATING", 70)
        if not is_valid_glb2(output_glb):
            raise RuntimeError("STEP converter produced an invalid GLB 2.0 file")
        glb_size = output_glb.stat().st_size
        try:
            part_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            part_metadata = accept_part_metadata(part_metadata)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"STEP converter produced invalid metadata: {exc}") from exc
        try:
            preview = json.loads(preview_path.read_text(encoding="utf-8"))
            raw_metadata = json.loads(raw_metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"STEP worker produced invalid output metadata: {exc}") from exc
        if not isinstance(preview, dict) or not isinstance(raw_metadata, dict):
            raise RuntimeError("STEP worker produced invalid output metadata")
        update_stage(db, job, "RENDERING_PREVIEW", 78)
        thumbnail = generate_revision_thumbnail(
            output_glb, Path(directory), preview_path, cad_system=revision.cad_system
        )
        update_stage(db, job, "PUBLISHING", 85)
        outputs = [
            store_output(
                db,
                storage,
                revision,
                source_snapshot,
                kind="GLB",
                filename="model.glb",
                mime_type="model/gltf-binary",
                source=output_glb,
                generator="modelryx-step-worker",
                generator_version=worker_version,
            ),
            store_output(
                db,
                storage,
                revision,
                source_snapshot,
                kind="METADATA",
                filename="model-preview.json",
                mime_type="application/json",
                source=preview_path,
                generator="modelryx-step-worker",
                generator_version=worker_version,
            ),
            store_output(
                db,
                storage,
                revision,
                source_snapshot,
                kind="METADATA",
                filename="part-metadata.json",
                mime_type="application/json",
                source=metadata_path,
                generator="modelryx-step-worker",
                generator_version=worker_version,
            ),
        ]
        raw_artifact = store_output(
            db,
            storage,
            revision,
            source_snapshot,
            kind="OTHER",
            filename="step-raw-metadata.json",
            mime_type="application/json",
            source=raw_metadata_path,
            generator="modelryx-step-worker",
            generator_version=worker_version,
        )
        outputs.append(raw_artifact)
        pmi_path = Path(directory) / PMI_FILENAME
        if pmi_path.is_file():
            if not is_valid_glb2(pmi_path):
                raise RuntimeError("STEP converter produced invalid pictures of annotations")
            outputs.append(
                store_output(
                    db,
                    storage,
                    revision,
                    source_snapshot,
                    # Not GLB, which stands for the model itself.
                    kind="OTHER",
                    filename=PMI_FILENAME,
                    mime_type="model/gltf-binary",
                    source=pmi_path,
                    generator="modelryx-step-worker",
                    generator_version=worker_version,
                )
            )
        if thumbnail is not None:
            outputs.append(
                store_output(
                    db,
                    storage,
                    revision,
                    source_snapshot,
                    kind="IMAGE",
                    filename=THUMBNAIL_NAME,
                    mime_type="image/png",
                    source=thumbnail,
                    generator="modelryx-step-worker",
                    generator_version=worker_version,
                )
            )
        hold_job_claim(db, job)
        published_snapshot = publish_worker_outputs(db, revision, source_snapshot, outputs)
        if published_snapshot is None:
            raise RuntimeError("revision content changed before CAD publication")
        job.snapshot_id = published_snapshot.id
        revision.state = "READY"
        revision.derived_metadata_json = {**preview, "partMetadata": part_metadata}
        extraction = MetadataService(db).ingest(
            revision=revision,
            snapshot=published_snapshot,
            raw_artifact=raw_artifact,
            metadata=part_metadata,
        )
        if published_snapshot is not None:
            revision.state = published_revision_state(
                extraction.status, warning_texts(part_metadata)
            )
        revision.search_text = json.dumps(
            {
                "metadata": revision.metadata_json,
                "derived": searchable(revision.derived_metadata_json),
            },
            sort_keys=True,
        )
        job.state = "SUCCEEDED"
        job.stage = "COMPLETED"
        job.progress_percent = 100
        job.diagnostics_json = {"warnings": [], "statistics": {"glb_bytes": glb_size}}
        job.finished_at = datetime.now(UTC)
        record_audit(
            db,
            actor_id=None,
            action="processing.succeeded",
            entity_type="revision",
            entity_id=revision.id,
            request_id=f"job:{job.id}",
            details={"job_id": str(job.id), "type": job.type},
        )
        db.commit()
        index_ai_best_effort(db, revision, settings)
        duplicate_check_best_effort(db, revision, settings)


def preferred_cad_outputs(
    document_kind: str,
    has_related_drawings: bool,
    supported_roles: list[str] | None = None,
    processing_profile: dict | None = None,
) -> list[str]:
    return preferred_worker_outputs(
        document_kind, has_related_drawings, supported_roles, processing_profile
    )


def process_external_cad_job(db: Session, job: ProcessingJob, settings: Settings) -> None:
    """Dispatch native processing to a standalone external CAD server and publish its result."""

    revision = db.get(Revision, job.revision_id)
    snapshot = db.get(RevisionContentSnapshot, job.snapshot_id)
    files = (
        artifact_files_for_snapshot(
            db,
            revision.id,
            snapshot.id,
            artifact_types={"CAD_MODEL", "CAD_ASSEMBLY", "DRAWING", "CAD_DRAWING"},
        )
        if revision and snapshot
        else []
    )
    primary = next((value for value in files if value.role == "PRIMARY"), None)
    if primary is None:
        raise RuntimeError("verified native artifact is missing")
    workers = matching_workers(db, primary.original_filename, revision.cad_system, settings)
    if not workers:
        if default_worker_unreachable(db, settings):
            # Which files this worker takes is only known while it runs.
            _wait_for_external_worker(job, settings, "CAD", None)
        raise RuntimeError("No enabled external worker matches the source")
    model_state = (job.diagnostics_json or {}).get("requested_model_state")
    if model_state is not None:
        workers = [w for w in workers if supports_model_state(primary.original_filename, w)]
        if not workers:
            raise ValueError("The registered worker cannot select a model state for this source")
    update_stage(db, job, "INSPECTING", 10)
    revision = db.get(Revision, job.revision_id)
    source_snapshot = db.get(RevisionContentSnapshot, job.snapshot_id)
    all_source_files = (
        artifact_files_for_snapshot(db, revision.id, source_snapshot.id)
        if revision is not None and source_snapshot is not None
        else []
    )
    source_files = [value for value in all_source_files if value.artifact_id == primary.artifact_id]
    source_artifact = next(
        (value for value in source_files if value.role == "PRIMARY"),
        source_files[0] if source_files else None,
    )
    if revision is None or source_snapshot is None or source_artifact is None:
        raise RuntimeError("verified native artifact is missing")
    item = db.get(Item, revision.part_id)
    source_container = (
        db.get(Artifact, source_artifact.artifact_id) if source_artifact.artifact_id else None
    )
    if source_container is not None and source_container.artifact_type in {
        "DRAWING",
        "CAD_DRAWING",
    }:
        document_kind = "drawing"
    else:
        document_kind = "assembly" if item is not None and item.part_type == "ASSEMBLY" else "part"
    workers = [
        worker
        for worker in workers
        if document_kind in worker["capabilities"]["documentKinds"]
        or (document_kind == "part" and "model" in worker["capabilities"]["documentKinds"])
    ]
    if not workers:
        raise RuntimeError("External worker does not support this document kind")
    remote_job_id = uuid.uuid5(job.id, f"attempt:{max(job.attempt_count, 1)}")
    with ExitStack() as slots:
        external_worker, headers = _reserve_external_worker(db, job, settings, workers, slots)
        base_url = external_worker["url"].rstrip("/")
        capabilities = external_worker["capabilities"]
        cad_system = capabilities["cadSystem"]
        processing_profile = capabilities.get("processingProfile")
        if document_kind == "part" and "part" not in capabilities["documentKinds"]:
            document_kind = "model"
        if processing_profile and processing_profile["includeRelatedDrawings"]:
            source_files.extend(
                value
                for value in all_source_files
                if value.artifact_id != primary.artifact_id
                and (container := db.get(Artifact, value.artifact_id)) is not None
                and container.classification == "AUTHORITATIVE"
                and container.artifact_type in {"DRAWING", "CAD_DRAWING"}
                and Path(value.original_filename).suffix.casefold()
                in external_worker["capabilities"]["sourceExtensions"]
            )
        storage = get_storage(settings)
        for source_file in source_files:
            if (
                not storage.exists(source_file.storage_key)
                or storage.size(source_file.storage_key) != source_file.byte_size
                or storage.sha256(source_file.storage_key).casefold()
                != source_file.sha256.casefold()
            ):
                raise RuntimeError("Verified native source bytes no longer match the snapshot")
        # Past this point a POST may have reached the worker. Never fail over an upload.
        logger.info("external_cad_dispatch job_id=%s worker_id=%s", job.id, external_worker["id"])
        _dispatch_external_cad_job(
            db,
            job,
            settings,
            revision,
            source_snapshot,
            source_artifact,
            source_files,
            all_source_files,
            primary,
            external_worker,
            processing_profile,
            cad_system,
            document_kind,
            model_state,
            remote_job_id,
            headers,
            base_url,
            storage,
        )


def _reserve_external_worker(db, job, settings, workers, slots: ExitStack) -> tuple[dict, dict]:
    """Try each eligible endpoint before deferring. Only reserve a verified, ready worker."""
    busy = waiting = failure = None
    timeout = 3.0 if len(workers) > 1 else 60.0
    for worker in dispatch_order(workers):
        check_processing_cancelled(db, job)
        cad_system = worker["capabilities"]["cadSystem"]
        base_url = worker["url"].rstrip("/")
        worker_key = outbound_worker_key(settings, worker["url"])
        if not worker_key:
            failure = RuntimeError("no worker key is configured for this external worker")
            continue
        headers = {WORKER_KEY_HEADER: worker_key}
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=False) as client:
                response = client.get(f"{base_url}/api/v1/capabilities", headers=headers)
                raise_for_worker_status(response, cad_system)
                advertised = response.json()
                if validate_capabilities(advertised) != worker["capabilities"]:
                    failure = RuntimeError(
                        "External worker capabilities changed; an administrator must re-register it"
                    )
                    continue
                readiness = client.get(f"{base_url}/ready")
                if readiness.status_code == 503:
                    waiting = (cad_system, readiness)
                    continue
                raise_for_worker_status(readiness, cad_system)
        except UNREACHABLE_ERRORS:
            # Nothing was uploaded yet. A worker that answered tells more about the wait.
            waiting = waiting or (cad_system, None)
            continue
        except (httpx.HTTPError, ExternalWorkerJobFailed, ValueError, TypeError) as exc:
            failure = exc
            continue
        try:
            slots.enter_context(external_worker_slot(base_url, advertised_slot_limit(advertised)))
        except ExternalWorkerBusy as exc:
            busy = exc
            continue
        return worker, headers

    if busy:
        raise ProcessingDeferred(
            f"{busy}; waiting for a free slot",
            settings.external_worker_busy_retry_seconds,
            limited=False,
        ) from busy
    if waiting:
        _wait_for_external_worker(job, settings, *waiting)
    if failure:
        raise failure
    raise RuntimeError("No enabled external worker matches the source")


def _refused_before_admission(response: httpx.Response, remote_job_id: uuid.UUID) -> bool:
    """Only a refusal for this exact upload is safe to return to the scheduler."""
    if response.status_code != 503:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return (
        isinstance(body, dict)
        and body.get("code") == "WORKER_NOT_ACCEPTED"
        and body.get("accepted") is False
        and body.get("jobId") == str(remote_job_id)
    )


def _dispatch_external_cad_job(
    db,
    job,
    settings,
    revision,
    source_snapshot,
    source_artifact,
    source_files,
    all_source_files,
    primary,
    external_worker,
    processing_profile,
    cad_system,
    document_kind,
    model_state,
    remote_job_id,
    headers,
    base_url,
    storage,
) -> None:
    """Upload the job to the worker (holding one of its slots), wait, then publish the result."""
    with tempfile.TemporaryDirectory(prefix=f"modelryx-{cad_system}-{job.id}-") as directory:
        workspace = Path(directory)
        source_path, root_path = prepare_external_source_upload(
            storage, source_artifact, source_files, workspace, cad_system
        )
        preferred_outputs = preferred_cad_outputs(
            document_kind,
            any(
                container.artifact_type in {"DRAWING", "CAD_DRAWING"}
                for value in (source_files if processing_profile else all_source_files)
                if (container := db.get(Artifact, value.artifact_id)) is not None
                and value.artifact_id != primary.artifact_id
            ),
            external_worker["capabilities"]["outputRoles"],
            processing_profile,
        )
        required_outputs = ["native-snapshot", "part-metadata", "model-preview"]
        request_payload = {
            "contractVersion": "1.0",
            "jobId": str(remote_job_id),
            "attempt": max(job.attempt_count, 1),
            "cadSystem": cad_system,
            "documentKind": document_kind,
            "source": {
                "snapshotId": str(source_snapshot.id),
                "sha256": sha256_file(source_path),
                "size": source_path.stat().st_size,
                "rootPath": root_path,
            },
            "configuration": {"name": model_state} if model_state is not None else None,
            "requiredOutputs": required_outputs,
            "preferredOutputs": preferred_outputs,
            "expiresAt": (
                datetime.now(UTC) + timedelta(seconds=settings.converter_timeout_seconds)
            ).isoformat(),
        }
        request_path = workspace / "request.json"
        request_path.write_text(json.dumps(request_payload), encoding="utf-8")
        update_stage(db, job, "DISPATCHING", 20)
        with httpx.Client(timeout=httpx.Timeout(60.0), follow_redirects=False) as client:
            check_processing_cancelled(db, job)
            with request_path.open("rb") as request_stream, source_path.open("rb") as source_stream:
                response = client.post(
                    f"{base_url}/api/v1/jobs",
                    headers=headers,
                    files={
                        "request": ("request.json", request_stream, "application/json"),
                        "source": (
                            source_path.name
                            if len(source_files) > 1
                            else source_artifact.original_filename,
                            source_stream,
                            "application/zip"
                            if len(source_files) > 1
                            else source_artifact.mime_type,
                        ),
                    },
                )
            if _refused_before_admission(response, remote_job_id):
                _wait_for_external_worker(job, settings, cad_system, response)
            raise_for_worker_status(response, cad_system)
            deadline = time.monotonic() + settings.converter_timeout_seconds
            remote: dict = response.json()
            status_url = f"{base_url}/api/v1/jobs/{remote_job_id}"

            def cancel_remote_job(reason: str) -> None:
                try:
                    client.post(f"{status_url}/cancel", headers=headers)
                except httpx.HTTPError:
                    logger.warning(
                        "Could not cancel %s worker job %s after %s",
                        cad_system,
                        remote_job_id,
                        reason,
                    )

            try:
                _end_wait_for_worker(db, job)
            except Exception as error:
                # The worker has the job already, but nobody will collect the result.
                cancel_remote_job(type(error).__name__)
                raise

            def wait(seconds: float) -> None:
                time.sleep(seconds)
                check_processing_cancelled(db, job)
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"{cad_system.title()} server job timed out")

            while str(remote.get("state", "")).casefold() not in {
                "readytopublish",
                "partial",
                "failed",
                "cancelled",
                "expired",
            }:
                try:
                    wait(1)
                    remote = read_job_status(client, status_url, headers=headers, wait=wait)
                except Exception as error:
                    # Nobody will collect the result, so the CAD system must not keep working.
                    cancel_remote_job(type(error).__name__)
                    raise
                hold_job_claim(db, job)
                job.stage = str(remote.get("stage") or "REMOTE_PROCESSING").upper()[:32]
                job.progress_percent = min(80, max(20, int(remote.get("progress") or 20)))
                db.commit()
            state = str(remote.get("state", "")).casefold()
            if state == "cancelled":
                raise ProcessingCancelled(f"{cad_system.title()} server job was cancelled")
            if state == "expired":
                raise TimeoutError(f"{cad_system.title()} server job expired")
            if state not in {"readytopublish", "partial"}:
                error = remote.get("error") or {}
                if not isinstance(error, dict):
                    error = {}
                raise ExternalWorkerJobFailed(
                    f"{cad_system.title()} server failed during "
                    f"{error.get('stage') or remote.get('stage')}: "
                    f"{error.get('message') or state}",
                    code=error.get("code") if isinstance(error.get("code"), str) else None,
                    retryable=error.get("retryable")
                    if isinstance(error.get("retryable"), bool)
                    else None,
                )
            result = remote.get("result") or {}
            from modelryx_worker_sdk import validate_result

            validate_result(
                request_payload,
                result,
                allowed_outputs=allowed_worker_outputs(settings, processing_profile),
            )
            manifests = result.get("outputs") or []
            check_processing_cancelled(db, job)
            downloaded: dict[str, tuple[Path, dict]] = {}
            update_stage(db, job, "VALIDATING", 82)
            for manifest in manifests:
                role = str(manifest.get("role") or "")
                download_url = str(manifest.get("downloadUrl") or "")
                if not role or not download_url:
                    raise RuntimeError("external CAD server returned an invalid output manifest")
                output_path = workspace / external_output_filename(
                    role, cad_system, len(downloaded)
                )
                try:
                    download_worker_output(
                        client,
                        urljoin(f"{base_url}/", download_url.lstrip("/")),
                        output_path,
                        headers=headers,
                        max_bytes=int(manifest["size"]),
                        label=f"CAD worker output {role}",
                        cancellation_callback=lambda: check_processing_cancelled(db, job),
                    )
                except WorkerOutputTooLarge as exc:
                    raise RuntimeError(
                        f"CAD worker output {role} exceeds its declared size"
                    ) from exc
                if output_path.stat().st_size != int(manifest.get("size") or -1):
                    raise RuntimeError(f"external CAD output size mismatch for {role}")
                if sha256_file(output_path) != str(manifest.get("sha256") or "").casefold():
                    raise RuntimeError(f"external CAD output hash mismatch for {role}")
                downloaded[role] = (output_path, manifest)
        from modelryx.services.worker_output_bundles import validate_worker_bundle

        for role, contract in (processing_profile or {}).get("outputContracts", {}).items():
            if role in downloaded:
                validate_worker_bundle(
                    downloaded[role][0],
                    role,
                    settings.max_preview_package_bytes,
                    settings.max_pdf_preview_bytes,
                    contract=contract,
                )
        sizes = (
            read_size_family(downloaded["size-family"][0], settings.max_preview_package_bytes)
            if "size-family" in downloaded
            else None
        )
        if "dependency-report" in downloaded:
            report = json.loads(downloaded["dependency-report"][0].read_text(encoding="utf-8"))
            validate_dependency_output(report)
        if "xref-dependencies" in downloaded:
            xrefs = json.loads(downloaded["xref-dependencies"][0].read_text(encoding="utf-8"))
            if (
                not isinstance(xrefs, dict)
                or xrefs.get("schemaVersion") != 1
                or not isinstance(xrefs.get("dependencies"), list)
                or xrefs.get("dependencyCount") != len(xrefs["dependencies"])
            ):
                raise RuntimeError("External CAD worker produced an invalid Xref dependency report")
        required_roles = {"part-metadata", "native-snapshot", "model-preview"}
        if missing_roles := (required_roles - downloaded.keys()):
            raise RuntimeError(
                "external CAD server omitted required outputs: " + ", ".join(sorted(missing_roles))
            )
        metadata_path = downloaded["part-metadata"][0]
        part_metadata = accept_part_metadata(json.loads(metadata_path.read_text(encoding="utf-8")))
        drawing_manifest: dict | None = None
        drawing_paths: list[Path] = []
        if "drawing-representations" in downloaded:
            drawing_manifest, drawing_paths = read_worker_drawing_representations(
                downloaded["drawing-representations"][0], workspace, settings
            )
            part_metadata = merge_related_drawing_metadata(part_metadata, drawing_manifest)
            metadata_path.write_text(json.dumps(part_metadata, indent=2), encoding="utf-8")
        actual_model_state = active_configuration(part_metadata, "model_state", "configuration")
        if model_state is not None and actual_model_state != model_state:
            raise ValueError("The worker did not confirm the requested model state")
        glb_entry = downloaded.get("glb")
        preview_path = downloaded["model-preview"][0]
        preview_document = validate_model_preview(
            json.loads(preview_path.read_text(encoding="utf-8"))
        )
        if "pmi" in downloaded and not is_valid_glb2(downloaded["pmi"][0]):
            raise RuntimeError("External CAD worker produced invalid pictures of annotations")
        thumbnail = None
        if glb_entry is not None:
            update_stage(db, job, "RENDERING_PREVIEW", 85)
            thumbnail = generate_revision_thumbnail(
                glb_entry[0], workspace, preview_path, cad_system=cad_system
            )
        update_stage(db, job, "PUBLISHING", 90)
        generator = f"modelryx-{cad_system}-server"
        generator_version = str(result.get("adapterVersion") or "1.0")
        outputs: list[ArtifactFile] = []
        if glb_entry is not None:
            outputs.append(
                store_output(
                    db,
                    storage,
                    revision,
                    source_snapshot,
                    kind="GLB",
                    filename="model.glb",
                    mime_type="model/gltf-binary",
                    source=glb_entry[0],
                    generator=generator,
                    generator_version=generator_version,
                )
            )
        if thumbnail is not None:
            outputs.append(
                store_output(
                    db,
                    storage,
                    revision,
                    source_snapshot,
                    kind="IMAGE",
                    filename=THUMBNAIL_NAME,
                    mime_type="image/png",
                    source=thumbnail,
                    generator=generator,
                    generator_version=generator_version,
                )
            )
        outputs.append(
            store_output(
                db,
                storage,
                revision,
                source_snapshot,
                kind="METADATA",
                filename="model-preview.json",
                mime_type="application/json",
                source=preview_path,
                generator=generator,
                generator_version=generator_version,
            )
        )
        metadata_artifact = store_output(
            db,
            storage,
            revision,
            source_snapshot,
            kind="METADATA",
            filename="part-metadata.json",
            mime_type="application/json",
            source=metadata_path,
            generator=generator,
            generator_version=generator_version,
        )
        outputs.append(metadata_artifact)
        native_path, native_manifest = downloaded["native-snapshot"]
        raw_artifact = store_output(
            db,
            storage,
            revision,
            source_snapshot,
            kind="OTHER",
            filename=f"{cad_system}.snapshot.json",
            mime_type=str(native_manifest.get("mediaType") or "application/json"),
            source=native_path,
            generator=generator,
            generator_version=generator_version,
        )
        outputs.append(raw_artifact)
        for role, filename, kind in (
            ("step", "model.step", "OTHER"),
            ("mesh-stl", "model.stl", "OTHER"),
            ("mesh-3mf", "model.3mf", "OTHER"),
            ("size-family", SIZES_PACKAGE, "BUNDLE"),
            ("drawing-pdf", "drawing.pdf", "PDF"),
            ("component-geometry", "component-meshes.zip", "BUNDLE"),
            ("manufacturing-outputs", "manufacturing-outputs.zip", "BUNDLE"),
            ("presentation-representations", "presentation-representations.zip", "BUNDLE"),
            ("xref-dependencies", "xref-dependencies.json", "OTHER"),
            ("pmi", PMI_FILENAME, "OTHER"),
            ("dependency-report", "dependency-report.json", "OTHER"),
        ):
            if role in downloaded:
                path, manifest = downloaded[role]
                outputs.append(
                    store_output(
                        db,
                        storage,
                        revision,
                        source_snapshot,
                        kind=kind,
                        filename=filename,
                        mime_type=str(manifest.get("mediaType") or "application/octet-stream"),
                        source=path,
                        generator=generator,
                        generator_version=generator_version,
                    )
                )
        if drawing_manifest is not None:
            drawing_manifest_path = workspace / "drawing-previews.json"
            drawing_manifest_path.write_text(
                json.dumps(drawing_manifest, indent=2), encoding="utf-8"
            )
            outputs.append(
                store_output(
                    db,
                    storage,
                    revision,
                    source_snapshot,
                    kind="METADATA",
                    filename="drawing-previews.json",
                    mime_type="application/json",
                    source=drawing_manifest_path,
                    generator=generator,
                    generator_version=generator_version,
                )
            )
            for drawing_path in drawing_paths:
                outputs.append(
                    store_output(
                        db,
                        storage,
                        revision,
                        source_snapshot,
                        kind="PDF",
                        filename=drawing_path.name,
                        mime_type="application/pdf",
                        source=drawing_path,
                        generator=generator,
                        generator_version=generator_version,
                    )
                )
        hold_job_claim(db, job)
        published_snapshot = publish_worker_outputs(db, revision, source_snapshot, outputs)
        if published_snapshot is None:
            raise RuntimeError("revision content changed before external CAD publication")
        job.snapshot_id = published_snapshot.id
        if sizes is not None and model_state is not None:
            # The worker showed another size than the one that the file was saved with.
            sizes["active"] = (size_family(revision) or {}).get("active")
        revision.derived_metadata_json = {
            **preview_document,
            "partMetadata": part_metadata,
            **({SIZES_KEY: sizes} if sizes is not None else {}),
        }
        extraction = MetadataService(db).ingest(
            revision=revision,
            snapshot=published_snapshot,
            raw_artifact=raw_artifact,
            metadata=part_metadata,
        )
        worker_warnings = list(result.get("warnings") or [])
        if document_kind == "assembly":
            from modelryx.services.bom_cycles import unresolved_native_occurrences

            components = part_metadata.get("assembly", {}).get("components", [])
            if components and unresolved_native_occurrences(db, revision.id, components):
                worker_warnings.append(
                    "The worker found components without managed BOM relationships. "
                    "Review the native assembly metadata and resolve the BOM."
                )
            bom_view = db.scalar(
                select(BomViewRevision.id)
                .where(BomViewRevision.revision_id == revision.id)
                .order_by(BomViewRevision.sequence.desc())
                .limit(1)
            )
            if bom_view is not None and any(
                (line.properties_json or {}).get("native_placement") == "unavailable"
                for line in db.scalars(
                    select(BomLine).where(BomLine.bom_view_revision_id == bom_view)
                )
            ):
                worker_warnings.append(
                    "One or more managed BOM relationships use an identity transform "
                    "because native placement was unavailable."
                )
        revision.state = published_revision_state(
            extraction.status, worker_warnings + warning_texts(part_metadata)
        )
        revision.search_text = json.dumps(
            {
                "metadata": revision.metadata_json,
                "derived": searchable(revision.derived_metadata_json),
            },
            sort_keys=True,
        )
        job.state = "SUCCEEDED"
        job.stage = "COMPLETED"
        job.progress_percent = 100
        job.converter_version = generator_version
        job.diagnostics_json = {
            "warnings": worker_warnings,
            **({"requested_model_state": model_state} if model_state is not None else {}),
            **(
                {"active_model_state": actual_model_state}
                if isinstance(actual_model_state, str)
                else {}
            ),
            "remote": {"cad_system": cad_system, "server": base_url, "job_id": str(remote_job_id)},
        }
        job.finished_at = datetime.now(UTC)
        record_audit(
            db,
            actor_id=None,
            action="processing.succeeded",
            entity_type="revision",
            entity_id=revision.id,
            request_id=f"job:{job.id}",
            details={"job_id": str(job.id), "type": job.type, "cad_system": cad_system},
        )
        db.commit()
        index_ai_best_effort(db, revision, settings)
        duplicate_check_best_effort(db, revision, settings)


def process_job(db: Session, job: ProcessingJob, settings: Settings) -> None:
    from modelryx.services.cad_routing import NATIVE_JOB_TYPES

    if job.type == "CAD_SESSION_EXECUTE":
        if not settings.cad_editing_enabled:
            raise RuntimeError("Controlled CAD editing is disabled in this release")
        from modelryx.cad.execution import process_cad_execution

        process_cad_execution(db, job, settings)
        return
    if job.type == "ASSEMBLY_SOURCE_BUNDLE":
        from modelryx.api.bundles import process_bundle_job

        process_bundle_job(db, job, settings)
    elif job.type == "STEP_TO_MODELRYX":
        process_step_job(db, job, settings)
    elif job.type in NATIVE_JOB_TYPES:
        process_external_cad_job(db, job, settings)
    else:
        raise RuntimeError(f"unsupported processing job type: {job.type}")


def _still_claimed(db: Session, job: ProcessingJob) -> bool:
    """Lock the job, unless another worker has it: then the outcome here no longer matters."""
    try:
        hold_job_claim(db, job)
    except JobClaimLost:
        db.rollback()
        logger.warning("job_claim_lost job_id=%s", job.id)
        return False
    return True


def defer_job(db: Session, job: ProcessingJob, deferral: ProcessingDeferred) -> None:
    """Put a claimed job back in the queue without using an attempt (IV-06, IV-07)."""
    job = db.get(ProcessingJob, job.id)
    if not _still_claimed(db, job):
        return
    now = datetime.now(UTC)
    diagnostics = dict(job.diagnostics_json or {})
    if deferral.limited:
        diagnostics.setdefault("waiting_for_worker_since", now.isoformat())
    diagnostics["waiting_for_worker"] = {
        "reason": str(deferral)[:500],
        "next_check_at": (now + timedelta(seconds=deferral.delay_seconds)).isoformat(),
    }
    job.diagnostics_json = diagnostics
    job.state = "PENDING"
    job.stage = "WAITING_FOR_WORKER"
    job.progress_percent = 0
    job.attempt_count = max(0, job.attempt_count - 1)
    job.started_at = None
    job.available_at = now + timedelta(seconds=deferral.delay_seconds)
    db.commit()
    logger.info(
        "job_deferred job_id=%s delay_seconds=%s reason=%s",
        job.id,
        deferral.delay_seconds,
        deferral,
    )


def _end_wait_for_worker(db: Session, job: ProcessingJob) -> None:
    """The worker takes the job, so a later wait starts from zero again."""
    if "waiting_for_worker_since" not in (job.diagnostics_json or {}):
        return
    hold_job_claim(db, job)
    diagnostics = dict(job.diagnostics_json)
    diagnostics.pop("waiting_for_worker_since", None)
    diagnostics.pop("waiting_for_worker", None)
    job.diagnostics_json = diagnostics
    db.commit()


def _retry_after_seconds(response: httpx.Response, default: int = 15) -> int:
    try:
        value = int(response.headers.get("Retry-After", default))
    except ValueError:
        value = default
    return min(120, max(5, value))


def _wait_for_external_worker(
    job: ProcessingJob, settings: Settings, cad_system: str, response: httpx.Response | None
) -> None:
    """Wait for a worker that is not ready, up to the configured limit (IV-06).

    ``response`` is its answer, or None when it cannot be reached.
    """
    if response is None:
        reason = f"The {cad_system} worker cannot be reached"
    else:
        try:
            body = response.json()
        except ValueError:
            body = None
        status = body.get("status") if isinstance(body, dict) else None
        state = (
            "busy"
            if response.status_code == 429
            else "starting"
            if status == "starting"
            else "recovering"
            if isinstance(body, dict) and body.get("recovering") is True
            else "not ready"
        )
        reason = f"The {cad_system} worker is {state}"
        if detail := worker_reason(response):
            reason += f": {detail.rstrip('.')}"
    since_text = (job.diagnostics_json or {}).get("waiting_for_worker_since")
    if since_text:
        try:
            since = datetime.fromisoformat(since_text)
        except ValueError:
            since = datetime.now(UTC)
        if datetime.now(UTC) - since > timedelta(
            seconds=settings.external_worker_ready_wait_seconds
        ):
            raise WorkerWaitExceeded(
                f"{reason}. It stayed temporarily unavailable for more than "
                f"{settings.external_worker_ready_wait_seconds} seconds."
            )
    raise ProcessingDeferred(reason, _retry_after_seconds(response) if response is not None else 15)


def fail_job(db: Session, job: ProcessingJob, error: Exception) -> None:
    job = db.get(ProcessingJob, job.id)
    if not _still_claimed(db, job):
        return
    revision = db.get(Revision, job.revision_id)
    failed_stage = job.stage
    failure = classify_processing_failure(error)
    previous_diagnostics = dict(job.diagnostics_json or {})
    file_diagnostics = dict(previous_diagnostics.get("files") or {})
    for value in file_diagnostics.values():
        if value.get("status") in {"QUEUE", "PROCESSING"}:
            value.update(
                status="ERROR" if not isinstance(error, ProcessingCancelled) else "WARNING",
                stage="CANCELLED" if isinstance(error, ProcessingCancelled) else value.get("stage"),
                message=str(error)[-4000:],
                fix_suggestion=failure.suggestion,
            )
    job.error_detail = str(error)[-4000:]
    job.diagnostics_json = {
        "files": file_diagnostics,
        **(
            {"requested_model_state": previous_diagnostics["requested_model_state"]}
            if "requested_model_state" in previous_diagnostics
            else {}
        ),
        **(
            {"cancellation": previous_diagnostics["cancellation"]}
            if "cancellation" in previous_diagnostics
            else {}
        ),
        "errors": [
            {
                "stage": failed_stage,
                "code": failure.code,
                "message": job.error_detail,
                "retryable": failure.retryable,
                "fix_suggestion": failure.suggestion,
                # The external worker's own code, kept for support and diagnostics (IV-13).
                **(
                    {"worker_code": error.code}
                    if isinstance(error, ExternalWorkerJobFailed) and error.code
                    else {}
                ),
            }
        ],
    }
    if isinstance(error, ProcessingCancelled):
        job.state = "FAILED"
        job.stage = "CANCELLED"
        job.finished_at = datetime.now(UTC)
        if job.type == "CAD_SESSION_EXECUTE":
            from modelryx.cad.execution import fail_cad_execution

            fail_cad_execution(db, job, cancelled=True)
        elif (
            revision is not None and latest_content_snapshot_id(db, revision.id) == job.snapshot_id
        ):
            revision.state = "READY_WITH_WARNINGS"
        record_audit(
            db,
            actor_id=None,
            action="processing.cancellation_completed",
            entity_type="revision",
            entity_id=job.revision_id,
            request_id=f"job:{job.id}",
            details={"job_id": str(job.id), "stage": failed_stage},
        )
        db.commit()
        return
    if job.type == "CAD_SESSION_EXECUTE":
        from modelryx.cad.execution import fail_cad_execution
        from modelryx.models import CADExecution

        execution = db.scalar(select(CADExecution).where(CADExecution.processing_job_id == job.id))
        fail_cad_execution(db, job)
        job.state = "FAILED"
        job.stage = "FAILED"
        job.finished_at = datetime.now(UTC)
        record_audit(
            db,
            actor_id=None,
            action="cad_execution.failed",
            entity_type="cad_execution",
            entity_id=execution.id if execution else job.id,
            request_id=f"job:{job.id}",
            details={"stage": job.diagnostics_json["errors"][0]["stage"]},
        )
        db.commit()
        return
    if failure.retryable and job.attempt_count < MAX_ATTEMPTS:
        job.state = "PENDING"
        job.stage = "QUEUED"
        job.progress_percent = 0
        job.available_at = datetime.now(UTC) + timedelta(seconds=2**job.attempt_count)
        since = previous_diagnostics.get("waiting_for_worker_since")
        if isinstance(error, WorkerWaitExceeded) and since:
            # The other attempts share this wait; each would otherwise wait the full time again.
            job.diagnostics_json = {**job.diagnostics_json, "waiting_for_worker_since": since}
    else:
        job.state = "FAILED"
        job.stage = "FAILED"
        job.finished_at = datetime.now(UTC)
        _close_failed_revision(db, job, revision, failed_stage)
        if job.type == "ASSEMBLY_SOURCE_BUNDLE":
            from modelryx.models import DownloadBundle

            bundle = db.scalar(
                select(DownloadBundle).where(DownloadBundle.processing_job_id == job.id)
            )
            if bundle is not None:
                bundle.state = "FAILED"
                bundle.error_detail = job.error_detail
        record_audit(
            db,
            actor_id=None,
            action="processing.failed",
            entity_type="revision",
            entity_id=job.revision_id,
            request_id=f"job:{job.id}",
            details={"job_id": str(job.id), "error": job.error_detail},
        )
        notify_processing_failed(db, job)
    db.commit()
    logger.warning(
        "job_failed job_id=%s revision_id=%s attempt=%s terminal=%s error=%s",
        job.id,
        job.revision_id,
        job.attempt_count,
        job.state == "FAILED",
        job.error_detail,
    )


# Import compatibility for extensions that used the pre-adapter helper names.
report_freecad_heartbeat = report_cad_worker_heartbeat
read_freecad_drawing_previews = read_cad_drawing_previews
is_freecad_drawing_preview = is_cad_drawing_preview


def main() -> None:
    from modelryx.core import db
    from modelryx.services.general_worker import run

    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    db.configure_process_role("general-worker")
    db.check_pool()
    run(settings)


if __name__ == "__main__":
    main()
