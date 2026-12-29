import hashlib
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from modelryx.models import (
    CADExecution,
    CADOperationPlan,
    CADSession,
    Checkout,
    ProcessingJob,
    StagingSession,
)
from modelryx.services.storage import StorageProvider, join_key, validate_key

logger = logging.getLogger("modelryx.worker")

# Error code of a closed session whose files are still to be removed.
CLEANUP_PENDING = "CAD_WORKSPACE_CLEANUP_PENDING"

ACTIVE_SESSION_STATES = {
    "CREATED",
    "OPENING",
    "READY",
    "EXECUTING",
    "VERIFYING",
    "READY_TO_REVIEW",
}
TERMINAL_SESSION_STATES = {"COMMITTED", "FAILED", "DISCARDED", "CANCELLED", "EXPIRED"}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


WORKSPACE_PREFIX = "cad-sessions"


def isolated_workspace_key(session_id, filename: str) -> str:
    """Storage key of a CAD session's private copy of its native source."""
    safe_suffix = Path(filename).suffix.lower()
    if not safe_suffix or len(safe_suffix) > 20 or not safe_suffix[1:].isalnum():
        raise ValueError("CAD sessions require a filename with a safe native extension")
    return join_key(WORKSPACE_PREFIX, str(session_id), f"source{safe_suffix}")


def workspace_key_for(storage_key: str) -> str:
    """The session workspace (storage key prefix) that holds ``storage_key``."""
    return storage_key.rsplit("/", 1)[0]


def validate_workspace_key(workspace_key: str) -> str:
    """Accept only ``cad-sessions/<session>`` style workspace prefixes."""
    try:
        key = validate_key(str(workspace_key).rstrip("/"))
    except ValueError as exc:
        raise ValueError("CAD session workspace is outside the configured session root") from exc
    parts = key.split("/")
    if len(parts) < 2 or parts[0] != WORKSPACE_PREFIX:
        raise ValueError("CAD session workspace is outside the configured session root")
    return key


def workspace_object_key(workspace_key: str, relative: str) -> str:
    """Storage key of a file inside a session workspace, rejecting traversal."""
    return join_key(validate_workspace_key(workspace_key), validate_key(relative))


def copy_verified_source(
    storage: StorageProvider,
    source_key: str,
    target_key: str,
    expected_sha256: str,
    max_bytes: int,
) -> None:
    if not storage.exists(source_key):
        raise FileNotFoundError("Authoritative native artifact is unavailable")
    if storage.size(source_key) > max_bytes:
        raise ValueError("Native artifact exceeds the CAD session size limit")
    if storage.sha256(source_key) != expected_sha256:
        raise ValueError("Authoritative native artifact checksum does not match its record")
    if storage.exists(target_key):
        raise FileExistsError("CAD session workspace already holds a source")
    storage.copy(source_key, target_key)
    if storage.sha256(target_key) != expected_sha256:
        storage.delete(target_key)
        raise ValueError("CAD session source copy failed checksum verification")


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _is_due(session: CADSession) -> bool:
    return session.status in ACTIVE_SESSION_STATES and _aware(session.expires_at) <= datetime.now(
        UTC
    )


def has_active_execution(db: Session, session: CADSession) -> bool:
    """Whether an edit job of the session is waiting or running."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    CADOperationPlan.session_id == session.id,
                    CADExecution.plan_id == CADOperationPlan.id,
                    ProcessingJob.id == CADExecution.processing_job_id,
                    ProcessingJob.state.in_({"PENDING", "RUNNING"}),
                )
            )
        )
    )


def expire_session(db: Session, session: CADSession) -> bool:
    """Expire a session that is past its time, but never while its edit job is active."""
    if not _is_due(session):
        return False
    # The job may be reporting its result right now. Decide on what it committed.
    db.refresh(session, with_for_update=True)
    if has_active_execution(db, session):
        return False
    return expire_if_needed(session)


def extend_session(db: Session, session: CADSession, seconds: int) -> None:
    """Give the owner this much time from now, with the checkout that saving needs."""
    until = datetime.now(UTC) + timedelta(seconds=seconds)
    session.expires_at = max(_aware(session.expires_at), until)
    checkout = db.scalar(
        select(Checkout).where(
            Checkout.revision_id == session.revision_id, Checkout.owner_id == session.owner_id
        )
    )
    if checkout is not None:
        checkout.expires_at = max(_aware(checkout.expires_at), until)


def expire_if_needed(session: CADSession) -> bool:
    if _is_due(session):
        session.status = "EXPIRED"
        session.closed_at = datetime.now(UTC)
        session.lock_version += 1
        session.error_json = {
            "code": CLEANUP_PENDING,
            "message": "The CAD edit session expired",
            "workspace_key": session.workspace_key,
        }
        return True
    return False


def has_active_edit_staging(db: Session, revision_id) -> bool:
    return (
        db.scalar(
            select(StagingSession.id).where(
                StagingSession.base_revision_id == revision_id,
                StagingSession.operation == "EDIT_ITEM_REVISION",
                StagingSession.status.in_({"PREPARING", "READY_TO_COMMIT"}),
            )
        )
        is not None
    )


def release_checkout(db: Session, session: CADSession) -> None:
    """End the checkout of a closed session, unless an edit of the files uses it as well."""
    checkout = db.scalar(
        select(Checkout).where(
            Checkout.revision_id == session.revision_id, Checkout.owner_id == session.owner_id
        )
    )
    if checkout is not None and not has_active_edit_staging(db, session.revision_id):
        db.delete(checkout)


def clean_up_expired_sessions(db: Session, storage: StorageProvider) -> None:
    """Expire sessions that nobody opens any more, and remove the files of closed ones.

    Commits after each session, so that one failure does not undo the others.
    """
    due = db.scalars(
        select(CADSession.id).where(
            CADSession.status.in_(ACTIVE_SESSION_STATES),
            CADSession.expires_at <= datetime.now(UTC),
        )
    ).all()
    for session_id in due:
        session = db.get(CADSession, session_id)
        if session is not None and expire_session(db, session):
            release_checkout(db, session)
        db.commit()
    pending = db.scalars(
        select(CADSession.id).where(
            CADSession.status.in_({"EXPIRED", "DISCARDED"}),
            CADSession.error_json["code"].astext == CLEANUP_PENDING,
        )
    ).all()
    for session_id in pending:
        session = db.get(CADSession, session_id)
        if session is None:
            continue
        try:
            remove_workspace(storage, session.workspace_key)
        except Exception:
            logger.exception("cad_workspace_cleanup_failed session_id=%s", session_id)
            continue
        session.error_json = None
        db.commit()


def remove_workspace(storage: StorageProvider, workspace_key: str) -> None:
    try:
        key = validate_workspace_key(workspace_key)
    except ValueError as exc:
        raise ValueError("Refusing to remove an invalid CAD session workspace") from exc
    storage.delete_prefix(key)
