"""New parts that a CAD worker builds from a form, before they are an Item.

A part draft has its own small queue, because a processing job always belongs to a revision and a
new part has none yet. The general worker claims a draft, sends its form to the CAD worker with the
edit operation ``part.create``, checks what comes back, and keeps the files. The draft becomes an
Item through the normal check-in, so nothing here touches managed data.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath

import httpx
from modelryx_worker_sdk.part_form import form_values, read_form
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from modelryx.cad.execution import run_remote_edit, validate_native_report
from modelryx.cad.registry import editing_worker, editing_workers
from modelryx.core.audit import record_audit
from modelryx.core.config import Settings
from modelryx.models import PartDraft
from modelryx.services.cad_remote import EDIT_EXTRA_OUTPUTS, EDIT_OUTPUTS
from modelryx.services.storage import StorageProvider, get_storage, join_key

logger = logging.getLogger("modelryx.worker")

OPERATION = "part.create"
STORAGE_PREFIX = "part-drafts"
# Of one person, waiting or being built.
MAX_OPEN_DRAFTS = 5
# The general worker renews its lease about every second while the CAD worker is busy. A draft whose
# lease ran out belongs to a process that stopped.
LEASE = timedelta(minutes=5)
RENEW_BEFORE = timedelta(minutes=4)
MAX_CRASHES = 3
# A busy or restarting CAD worker is asked again, up to about ten minutes.
MAX_ATTEMPTS = 12
MAX_RETRY_DELAY = 60


class PartDraftStopped(RuntimeError):
    """Someone discarded the draft, or another process took it over."""


@dataclass(frozen=True)
class _RemoteJob:
    """What ``convert_remote`` needs to know about a job."""

    id: uuid.UUID
    attempt_count: int
    snapshot_id: uuid.UUID


def offering_worker(db: Session, settings: Settings, worker_id: str | None = None) -> dict:
    """A worker that builds parts from a form: the given one, or the first."""
    for worker in editing_workers(db, settings):
        if worker_id is not None and worker["id"] != worker_id:
            continue
        if OPERATION in worker["capabilities"]["editing"]["operations"]:
            return worker
    raise ValueError("No CAD worker that can build new parts is available")


def file_stem(name: str) -> str:
    """The name of the part as a file name that every system accepts."""
    stem = re.sub(r'[\\/:<>"|?*\x00-\x1f\x7f]+', " ", name)
    stem = " ".join(stem.split()).strip(". ")[:120].strip(". ")
    if not stem or PureWindowsPath(stem).is_reserved():
        return "New part"
    return stem


def open_draft_count(db: Session, owner_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count())
        .select_from(PartDraft)
        .where(PartDraft.owner_id == owner_id, PartDraft.status.in_(["QUEUED", "RUNNING"]))
    )


def create_part_draft(
    db: Session,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    name: str,
    form: object,
    worker: dict,
    request_id: str,
    draft_id: uuid.UUID | None = None,
    audit_details: dict | None = None,
) -> PartDraft:
    """Check the form and queue the part. Raises ``FormError`` with everything that is wrong."""
    draft = PartDraft(
        id=draft_id or uuid.uuid4(),
        owner_id=owner_id,
        worker_id=worker["id"],
        name=" ".join(name.split()),
        file_name=file_stem(name) + worker["capabilities"]["sourceExtensions"][0],
        # Only checked values are stored and sent, never what somebody typed.
        form_json=form_values(read_form(form)),
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.part_draft_expiry_seconds),
    )
    db.add(draft)
    db.flush()
    record_audit(
        db,
        actor_id=owner_id,
        action="part_draft.created",
        entity_type="part_draft",
        entity_id=draft.id,
        request_id=request_id,
        details={
            "worker_id": draft.worker_id,
            "shape": draft.form_json["shape"],
            **(audit_details or {}),
        },
    )
    return draft


def draft_prefix(draft_id: uuid.UUID) -> str:
    return join_key(STORAGE_PREFIX, str(draft_id))


def remove_files(storage: StorageProvider, draft_id: uuid.UUID) -> None:
    storage.delete_prefix(draft_prefix(draft_id))


def file_key(draft: PartDraft, name: str) -> str | None:
    """Storage key of a result file: source, model, preview, metadata or step."""
    found = (draft.result_json or {}).get("files", {}).get(name)
    return None if found is None else join_key(draft_prefix(draft.id), found["path"])


# Queue --------------------------------------------------------------------------------------


def claim_part_draft(db: Session) -> PartDraft | None:
    now = datetime.now(UTC)
    draft = db.scalar(
        select(PartDraft)
        .where(PartDraft.status == "QUEUED", PartDraft.available_at <= now)
        .order_by(PartDraft.available_at, PartDraft.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if draft is None:
        return None
    draft.status = "RUNNING"
    draft.attempt_count += 1
    draft.started_at = now
    draft.lease_expires_at = now + LEASE
    db.commit()
    return draft


def recover_part_drafts(db: Session) -> int:
    """Queue drafts again whose general worker stopped."""
    now = datetime.now(UTC)
    drafts = db.scalars(
        select(PartDraft)
        .where(PartDraft.status == "RUNNING", PartDraft.lease_expires_at < now)
        .with_for_update(skip_locked=True)
    ).all()
    for draft in drafts:
        draft.crash_count += 1
        if draft.crash_count < MAX_CRASHES:
            draft.status, draft.available_at = "QUEUED", now
        else:
            _close_failed(draft, "The part could not be built: the worker stopped several times")
    return len(drafts)


def expire_part_drafts(db: Session, settings: Settings) -> int:
    """Delete old drafts with their files. A part that was checked in has its own copy."""
    drafts = db.scalars(
        select(PartDraft)
        .where(
            PartDraft.expires_at < datetime.now(UTC),
            or_(PartDraft.status != "RUNNING", PartDraft.lease_expires_at < datetime.now(UTC)),
        )
        .with_for_update(skip_locked=True)
        .limit(200)
    ).all()
    storage = get_storage(settings)
    for draft in drafts:
        # Files first: if this stops here, the next run finds the row again.
        remove_files(storage, draft.id)
        db.delete(draft)
    return len(drafts)


def _close_failed(draft: PartDraft, message: str) -> None:
    draft.status = "FAILED"
    draft.error_detail = message[:1000]
    draft.finished_at = datetime.now(UTC)
    draft.lease_expires_at = None


def _held(db: Session, draft_id: uuid.UUID, attempt: int) -> PartDraft:
    """The locked draft, if this attempt still owns it."""
    draft = db.scalar(
        select(PartDraft)
        .where(PartDraft.id == draft_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if draft is None or draft.status != "RUNNING" or draft.attempt_count != attempt:
        db.rollback()
        raise PartDraftStopped("The part draft is no longer being built here")
    return draft


def _keep_lease(db: Session, draft_id: uuid.UUID, attempt: int) -> Callable[[], None]:
    def check() -> None:
        state = db.execute(
            select(PartDraft.status, PartDraft.attempt_count, PartDraft.lease_expires_at).where(
                PartDraft.id == draft_id
            )
        ).one_or_none()
        # Do not hold a transaction open while the CAD worker is busy.
        db.rollback()
        if state is None or state.status != "RUNNING" or state.attempt_count != attempt:
            raise PartDraftStopped("The part draft is no longer being built here")
        if state.lease_expires_at - datetime.now(UTC) < RENEW_BEFORE:
            _held(db, draft_id, attempt).lease_expires_at = datetime.now(UTC) + LEASE
            db.commit()

    return check


def _reason(error: Exception) -> tuple[str, bool]:
    """What to tell the person who asked for the part, and whether trying again can help."""
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        return f"The CAD worker did not accept the job (HTTP {code})", code == 429 or code >= 500
    if isinstance(error, httpx.TransportError):
        return "The CAD worker could not be reached", True
    if isinstance(error, (RuntimeError, TimeoutError)):
        # Written for people, by the CAD worker or by the checks of its result.
        return str(error) or "The part could not be built", False
    return "The part could not be built", False


def fail_part_draft(
    db: Session, draft_id: uuid.UUID, attempt: int, error: Exception, settings: Settings
) -> None:
    try:
        draft = _held(db, draft_id, attempt)
    except PartDraftStopped:
        # Discarded while it was built: leave no files behind, unless another attempt has them.
        if db.scalar(select(PartDraft.status).where(PartDraft.id == draft_id)) in (
            None,
            "DISCARDED",
        ):
            remove_files(get_storage(settings), draft_id)
        db.rollback()
        return
    message, temporary = _reason(error)
    if temporary and attempt < MAX_ATTEMPTS:
        delay = min(MAX_RETRY_DELAY, 5 * 2 ** (attempt - 1))
        draft.status = "QUEUED"
        draft.available_at = datetime.now(UTC) + timedelta(seconds=delay)
        draft.lease_expires_at = None
        draft.error_detail = message
    else:
        _close_failed(draft, message)
        remove_files(get_storage(settings), draft_id)
    db.commit()


# Building -----------------------------------------------------------------------------------


def process_part_draft(db: Session, draft: PartDraft, settings: Settings) -> None:
    draft_id, attempt, name = draft.id, draft.attempt_count, draft.file_name
    form, worker_id = draft.form_json, draft.worker_id
    try:
        worker = editing_worker(db, settings, worker_id)
    except ValueError as exc:
        raise RuntimeError("The CAD worker that should build this part is not available") from exc
    db.rollback()
    check = _keep_lease(db, draft_id, attempt)
    with tempfile.TemporaryDirectory(prefix="modelryx-part-draft-") as directory:
        workspace = Path(directory)
        source = workspace / "upload" / name
        source.parent.mkdir()
        source.write_text(json.dumps(form, sort_keys=True), encoding="utf-8")
        result = workspace / "result"
        result.mkdir()
        files, measured = _build(worker, source, result, settings, draft_id, attempt, check)
        storage = get_storage(settings)
        stored = {}
        for key, path in files.items():
            check()
            relative = f"{attempt}/{path.name}"
            storage.put_file(join_key(draft_prefix(draft_id), relative), path)
            stored[key] = {
                "path": relative,
                "sha256": _sha256(path),
                "byte_size": path.stat().st_size,
            }
    draft = _held(db, draft_id, attempt)
    draft.status = "READY"
    draft.error_detail = None
    draft.result_json = {"files": stored, "measured": measured}
    draft.finished_at = datetime.now(UTC)
    draft.lease_expires_at = None
    record_audit(
        db,
        actor_id=None,
        action="part_draft.built",
        entity_type="part_draft",
        entity_id=draft_id,
        request_id=f"part-draft:{draft_id}",
        details={"source_sha256": stored["source"]["sha256"], "attempt": attempt},
    )
    db.commit()


def _build(
    worker: dict,
    source: Path,
    result: Path,
    settings: Settings,
    draft_id: uuid.UUID,
    attempt: int,
    check: Callable[[], None],
) -> tuple[dict[str, Path], dict]:
    """Let the worker build the part, and check what it returns."""
    from modelryx.services.processing import read_converter_package, read_worker_metadata_sidecars

    package = result / "preview.pfg"
    run_remote_edit(
        worker,
        {
            "operation": OPERATION,
            "target_id": "document",
            "parameter": "part",
            "expected_value": {},
            "new_value": {},
            "source_sha256": _sha256(source),
        },
        source,
        package,
        settings,
        # The snapshot is the source of a revision. A new part has none, so its own ID is sent.
        _RemoteJob(draft_id, attempt, draft_id),
        check,
    )
    native = result / EDIT_OUTPUTS["edited-source"][0]
    if not native.is_file() or native.stat().st_size > settings.cad_session_max_bytes:
        raise RuntimeError("The new part is missing or exceeds the configured size limit")
    report = json.loads((result / EDIT_OUTPUTS["edit-report"][0]).read_text(encoding="utf-8"))
    validate_native_report(report, _sha256(native))
    model, preview, _, _ = read_converter_package(package, result, settings)
    read_worker_metadata_sidecars(package)
    files = {
        "source": native,
        "model": model,
        "preview": preview,
        "metadata": package.with_suffix(".part-metadata.json"),
    }
    step = result / EDIT_EXTRA_OUTPUTS["step"][0]
    if step.is_file():
        with step.open("rb") as stream:
            if stream.read(13) != b"ISO-10303-21;":
                raise RuntimeError("The CAD worker returned an invalid step file")
        files["step"] = step
    measured = report.get("observed_after")
    return files, measured if isinstance(measured, dict) else {}


def _sha256(path: Path) -> str:
    from modelryx.services.processing import sha256_file

    return sha256_file(path)
