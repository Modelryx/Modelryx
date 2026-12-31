import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from modelryx.core.auth import Principal, principal_for_user
from modelryx.core.config import Settings
from modelryx.models import StagingFile, StagingSession, User
from modelryx.services.notifications import notify_checkin_failed

MAX_ATTEMPTS = 3


class StagingClaimLost(RuntimeError):
    """The check-in was given to another worker while this one still worked on it."""


def workflow_data(staging: StagingSession) -> dict:
    value = (staging.result_json or {}).get("workflow")
    return value if isinstance(value, dict) else {}


def set_workflow(
    staging: StagingSession,
    *,
    state: str,
    stage: str,
    progress_percent: int,
    commit_id: uuid.UUID,
    error_detail: str | None = None,
    attempts: int | None = None,
    claim_id: str | None = None,
) -> None:
    """Replace the workflow state. ``attempts`` is kept unless given; ``claim_id`` is not."""
    if attempts is None:
        attempts = int(workflow_data(staging).get("attempts", 0))
    # Keep the other results, such as the assembly analysis that the commit of an edit needs.
    staging.result_json = {
        **(staging.result_json or {}),
        "workflow": {
            "state": state,
            "stage": stage,
            "progress_percent": progress_percent,
            "commit_id": str(commit_id),
            "error_detail": error_detail,
            "attempts": attempts,
            "claim_id": claim_id,
            "updated_at": datetime.now(UTC).isoformat(),
        },
    }


def enqueue_staging_workflow(db: Session, staging: StagingSession) -> dict:
    if not staging.proposal_json:
        raise HTTPException(status_code=422, detail="Complete the Item proposal before submitting")
    files = list(db.scalars(select(StagingFile).where(StagingFile.staging_id == staging.id)))
    decisions = {
        item.get("staged_file_id"): item
        for item in staging.proposal_json.get("identity_decisions", [])
    }
    missing = [
        item.logical_path
        for item in files
        if item.state != "VERIFIED"
        and decisions.get(str(item.id), {}).get("decision") != "USE_EXISTING"
    ]
    if missing:
        raise HTTPException(
            status_code=422,
            detail={"message": "Upload all required files before submitting", "files": missing},
        )
    current = workflow_data(staging)
    if current.get("state") in {"QUEUED", "RUNNING"}:
        return current
    commit_id = uuid.UUID(current["commit_id"]) if current.get("commit_id") else uuid.uuid4()
    staging.status = "PREPARING"
    set_workflow(
        staging,
        state="QUEUED",
        stage="VALIDATION",
        progress_percent=65,
        commit_id=commit_id,
        attempts=0,
    )
    return workflow_data(staging)


def claim_staging_workflow(db: Session) -> StagingSession | None:
    staging = db.scalar(
        select(StagingSession)
        .where(StagingSession.result_json["workflow"]["state"].astext == "QUEUED")
        .order_by(StagingSession.updated_at, StagingSession.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if staging is None:
        return None
    current = workflow_data(staging)
    set_workflow(
        staging,
        state="RUNNING",
        stage="VALIDATION",
        progress_percent=70,
        commit_id=uuid.UUID(current["commit_id"]),
        attempts=int(current.get("attempts", 0)) + 1,
        claim_id=str(uuid.uuid4()),
    )
    db.commit()
    return staging


@dataclass(frozen=True)
class StagingRecovery:
    requeued: int = 0
    failed: int = 0


def recover_staging_workflows(
    db: Session, stale_seconds: int, live_ids: Collection[uuid.UUID] = ()
) -> StagingRecovery:
    """Requeue RUNNING workflows that went stale, except those a live worker reports.

    One that was lost ``MAX_ATTEMPTS`` times fails, so that it cannot stop the worker for ever.
    """
    cutoff = datetime.now(UTC) - timedelta(seconds=stale_seconds)
    statement = select(StagingSession).where(
        StagingSession.result_json["workflow"]["state"].astext == "RUNNING",
        StagingSession.updated_at < cutoff,
    )
    if live_ids:
        statement = statement.where(StagingSession.id.notin_(list(live_ids)))
    requeued = failed = 0
    for staging in db.scalars(statement.with_for_update(skip_locked=True)).all():
        current = workflow_data(staging)
        again = int(current.get("attempts", 0)) < MAX_ATTEMPTS
        set_workflow(
            staging,
            state="QUEUED" if again else "FAILED",
            stage=current.get("stage", "VALIDATION"),
            progress_percent=int(current.get("progress_percent", 65)),
            commit_id=uuid.UUID(current["commit_id"]),
            error_detail=(
                "Recovered after an interrupted worker run"
                if again
                else "The worker stopped repeatedly during the check-in. Nothing was saved; "
                "submit it again or contact an administrator."
            ),
        )
        if not again:
            notify_checkin_failed(db, staging)
        requeued += again
        failed += not again
    return StagingRecovery(requeued=requeued, failed=failed)


def _claimed_staging(
    db: Session, staging_id: uuid.UUID, claim_id: str | None
) -> StagingSession | None:
    """The locked upload, unless it was given to another worker after this claim."""
    staging = db.scalar(
        select(StagingSession)
        .where(StagingSession.id == staging_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if staging is None or claim_id is None:
        return staging
    current = workflow_data(staging)
    if current.get("state") != "RUNNING" or current.get("claim_id") != claim_id:
        return None
    return staging


def _request() -> Request:
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/internal/staging-workflow",
            "headers": [],
        }
    )
    request.state.request_id = f"staging-worker-{uuid.uuid4()}"
    return request


def _principal(user: User) -> Principal:
    return principal_for_user(user)


def process_staging_workflow(
    db: Session, staging_id: uuid.UUID, settings: Settings, claim_id: str | None = None
) -> None:
    """Validate and save an upload. ``claim_id`` is the one that ``claim_staging_workflow`` set."""
    # Import lazily so API modules can enqueue workflows without circular imports.
    from modelryx.api.artifact_commits import StagingCommitRequest, commit_staging_upload
    from modelryx.api.staging import StagingReadyRequest, mark_staging_ready
    from modelryx.api.validation import validate

    staging = db.get(StagingSession, staging_id)
    if staging is None:
        return
    current = workflow_data(staging)
    commit_id = uuid.UUID(current["commit_id"])
    user = db.get(User, staging.created_by)
    if user is None or not user.is_active:
        raise RuntimeError("The staging owner is unavailable")
    principal = _principal(user)
    request = _request()

    report = validate(staging.id, request, db, principal, settings)
    if report.status not in {"READY", "READY_WITH_WARNINGS"}:
        staging = _claimed_staging(db, staging_id, claim_id)
        if staging is None:
            raise StagingClaimLost("This worker no longer owns the check-in")
        blockers = [finding.title for finding in report.findings if finding.blocking]
        detail = f"Validation status is {report.status}"
        if blockers:
            detail += ": " + "; ".join(blockers[:5])
        set_workflow(
            staging,
            state="REVIEW_REQUIRED",
            stage="VALIDATION",
            progress_percent=75,
            commit_id=commit_id,
            error_detail=detail,
        )
        db.commit()
        return

    staging = _claimed_staging(db, staging_id, claim_id)
    if staging is None:
        raise StagingClaimLost("This worker no longer owns the check-in")
    set_workflow(
        staging,
        state="RUNNING",
        stage="PREPARING_COMMIT",
        progress_percent=85,
        commit_id=commit_id,
        claim_id=claim_id,
    )
    db.commit()
    ready = mark_staging_ready(
        staging.id,
        StagingReadyRequest(expected_snapshot_version=staging.snapshot_version),
        request,
        db,
        principal,
    )
    commit_staging_upload(
        staging.id,
        StagingCommitRequest(snapshot_version=ready.snapshot_version, commit_id=commit_id),
        request,
        db,
        principal,
        settings,
    )


def fail_staging_workflow(
    db: Session, staging_id: uuid.UUID, error: Exception, claim_id: str | None = None
) -> None:
    staging = _claimed_staging(db, staging_id, claim_id)
    if staging is None or staging.status in {"CANCELLED", "COMPLETED", "PROMOTED"}:
        return
    current = workflow_data(staging)
    commit_id = uuid.UUID(current["commit_id"]) if current.get("commit_id") else uuid.uuid4()
    detail = error.detail if isinstance(error, HTTPException) else str(error)
    if not isinstance(detail, str):
        detail = str(detail)
    set_workflow(
        staging,
        state="FAILED",
        stage=current.get("stage", "VALIDATION"),
        progress_percent=int(current.get("progress_percent", 65)),
        commit_id=commit_id,
        error_detail=detail[:4000],
    )
    notify_checkin_failed(db, staging)
    db.commit()
