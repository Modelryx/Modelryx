"""Compare the database with the stored files, and delete files that nothing uses.

Without ``--delete`` this only reports. With it, the database always lets go of a file first:
the record is removed and committed, then the file is deleted. If the process stops in between,
the file is an orphan that the next run removes. The other way round, a refused or lost commit
would leave a record without its file.
"""

import argparse
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, or_, select, text, update
from sqlalchemy.orm import Session

from modelryx.cad.part_drafts import draft_prefix
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AdditionalFileStage,
    Artifact,
    ArtifactFile,
    ContentBlob,
    PartDraft,
    StagingFile,
    StagingSession,
)
from modelryx.services.processing import recover_abandoned_jobs
from modelryx.services.storage import (
    StorageProvider,
    get_storage,
    upload_partial_path,
    work_root,
)

# Uploads that cannot continue and gave no files to an Item: cancelled, or an existing part was
# used instead.
ABANDONED_STAGING_STATUSES = ("CANCELLED", "PROMOTED")
_BLOB_KEY = re.compile(r"blobs/[0-9a-f]{2}/([0-9a-f]{64}-[0-9]+)")


@dataclass
class ReconciliationResult:
    orphaned: list[str]
    missing: list[str]
    removed: int
    removed_upload_parts: int
    expired_attachment_uploads: int
    expired_additional_file_stages: int
    unreferenced_blobs: int
    recovered_jobs: int


def _lock_content(db: Session, identity: str) -> None:
    """Wait for uploads of the same content, which take the same lock."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
        {"identity": identity},
    )


def _delete_object(db: Session, storage: StorageProvider, storage_key: str) -> bool:
    """Delete a stored file unless a record has started to use it since it was listed."""
    content = _BLOB_KEY.fullmatch(storage_key)
    if content is not None:
        # The key of shared content comes from its hash, so a new upload can use it again.
        _lock_content(db, content[1].replace("-", ":"))
    used = db.scalar(
        select(
            or_(
                exists().where(ContentBlob.storage_key == storage_key),
                exists().where(ArtifactFile.storage_key == storage_key),
            )
        )
    )
    if not used:
        storage.delete(storage_key)
    db.commit()
    return not used


def _delete_unused_blob(db: Session, storage: StorageProvider, blob: ContentBlob) -> bool:
    """Delete shared content if still no file refers to it, its record first."""
    storage_key = blob.storage_key
    _lock_content(db, f"{blob.sha256}:{blob.byte_size}")
    # Waits for a transaction that is adding a reference. The checks below then see it.
    locked = db.scalar(select(ContentBlob.id).where(ContentBlob.id == blob.id).with_for_update())
    referenced = locked is not None and db.scalar(
        select(
            or_(
                exists().where(ArtifactFile.content_blob_id == locked),
                exists().where(AdditionalFileStage.content_blob_id == locked),
            )
        )
    )
    if locked is None or referenced:
        db.commit()  # Releases the locks. A rollback would also discard the loaded records.
        return False
    db.delete(blob)
    db.commit()
    _delete_object(db, storage, storage_key)
    return True


def _expire_uploads(
    db: Session, settings: Settings, storage: StorageProvider, delete: bool
) -> tuple[int, set]:
    """Close uploads that nobody finished. Returns how many attachments, and which stages."""
    now = datetime.now(UTC)
    attachments = select(Artifact).where(
        Artifact.attachment_id.is_not(None),
        Artifact.state == "UPLOADING",
        Artifact.expires_at.is_not(None),
        Artifact.expires_at < now,
    )
    stages = select(AdditionalFileStage).where(
        AdditionalFileStage.status.in_(["DRAFT", "READY"]),
        AdditionalFileStage.updated_at < now - timedelta(seconds=settings.upload_expiry_seconds),
    )
    if not delete:
        return len(db.scalars(attachments).all()), {row.id for row in db.scalars(stages)}
    storage_keys = []
    # Someone is working on a locked one right now.
    expired_attachments = db.scalars(attachments.with_for_update(skip_locked=True)).all()
    for version in expired_attachments:
        version.state = "EXPIRED"
        artifact = db.scalar(select(ArtifactFile).where(ArtifactFile.artifact_id == version.id))
        artifact.state = "CANCELLED"
        storage_keys.append(artifact.storage_key)
    expired_stages = db.scalars(stages.with_for_update(skip_locked=True)).all()
    for stage in expired_stages:
        stage.status = "CANCELLED"
        storage_keys.append(stage.storage_key)
    db.flush()
    # A cancelled upload must not hold on to shared content, or the database refuses to delete it.
    db.execute(
        update(AdditionalFileStage)
        .where(
            AdditionalFileStage.status == "CANCELLED",
            AdditionalFileStage.content_blob_id.is_not(None),
        )
        .values(content_blob_id=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    for storage_key in storage_keys:
        storage.delete(storage_key)
        upload_partial_path(settings, storage_key).unlink(missing_ok=True)
    return len(expired_attachments), {stage.id for stage in expired_stages}


def reconcile(*, delete: bool = False) -> ReconciliationResult:
    settings = get_settings()
    storage = get_storage(settings)
    recovered_jobs = 0
    with SessionLocal() as db:
        expired_attachments, expired_stage_ids = _expire_uploads(db, settings, storage, delete)
        if delete:
            recovery = recover_abandoned_jobs(db, settings)
            recovered_jobs = recovery.requeued + recovery.failed
            db.commit()
        artifacts = list(db.scalars(select(ArtifactFile)))
        blobs = list(db.scalars(select(ContentBlob)))
        additional_file_stages = list(db.scalars(select(AdditionalFileStage)))
        # Their files are not kept, except as the shared content of an Item, which is in blobs.
        staged_files = list(
            db.scalars(
                select(StagingFile)
                .join(StagingSession, StagingSession.id == StagingFile.staging_id)
                .where(StagingSession.status.not_in(ABANDONED_STAGING_STATUSES))
            )
        )
        completed_staging_ids = set(
            db.scalars(select(StagingSession.id).where(StagingSession.status == "COMPLETED"))
        )
        referenced_blob_ids = {
            row.content_blob_id for row in artifacts if row.content_blob_id is not None
        } | {
            row.content_blob_id
            for row in additional_file_stages
            if row.content_blob_id is not None
            and row.status != "CANCELLED"
            and row.id not in expired_stage_ids
        }
        unreferenced_blobs = [blob for blob in blobs if blob.id not in referenced_blob_ids]
        # The files of a new part stay until its draft expires.
        draft_prefixes = tuple(draft_prefix(row) + "/" for row in db.scalars(select(PartDraft.id)))
        db.commit()
        if delete:
            unreferenced_blobs = [
                blob for blob in unreferenced_blobs if _delete_unused_blob(db, storage, blob)
            ]
            deleted = {blob.id for blob in unreferenced_blobs}
            blobs = [blob for blob in blobs if blob.id not in deleted]
    blob_digests = {(blob.sha256, blob.byte_size) for blob in blobs if blob.state == "VERIFIED"}
    known = {
        row.storage_key
        for row in [
            *(artifact for artifact in artifacts if artifact.content_blob_id is None),
            *blobs,
            # A committed upload whose bytes already existed points at the shared blob,
            # so its own staged copy is redundant and may be swept after the grace period.
            *(
                staged
                for staged in staged_files
                if staged.staging_id not in completed_staging_ids
                or (staged.sha256, staged.byte_size) not in blob_digests
            ),
        ]
    }
    missing = [
        artifact.storage_key
        for artifact in artifacts
        if artifact.state == "VERIFIED"
        and artifact.content_blob_id is None
        and not storage.exists(artifact.storage_key)
    ]
    missing.extend(
        blob.storage_key
        for blob in blobs
        if blob.state == "VERIFIED"
        and blob.id in referenced_blob_ids
        and not storage.exists(blob.storage_key)
    )
    cutoff = time.time() - settings.orphan_grace_seconds
    orphaned = [
        stored.key
        for stored in storage.iter_objects()
        if stored.key not in known
        and not stored.key.startswith(draft_prefixes)
        and stored.modified_at.timestamp() < cutoff
    ]
    removed = 0
    if delete:
        with SessionLocal() as db:
            for storage_key in orphaned:
                removed += _delete_object(db, storage, storage_key)
    removed_upload_parts = _remove_stale_upload_parts(settings, cutoff, delete)
    return ReconciliationResult(
        orphaned=orphaned,
        missing=missing,
        removed=removed,
        removed_upload_parts=removed_upload_parts,
        expired_attachment_uploads=expired_attachments,
        expired_additional_file_stages=len(expired_stage_ids),
        unreferenced_blobs=len(unreferenced_blobs),
        recovered_jobs=recovered_jobs,
    )


def _remove_stale_upload_parts(settings, cutoff: float, delete: bool) -> int:
    """Resumable upload parts are host-local scratch; drop ones idle past the grace period."""
    if not delete:
        return 0
    removed = 0
    for path in (work_root(settings) / "uploads").rglob("*.partial"):
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare the database with the stored files")
    parser.add_argument(
        "--delete",
        action="store_true",
        help="delete files that nothing uses; without it, only report",
    )
    args = parser.parse_args()
    from modelryx.core import db

    db.configure_process_role("tool")
    result = reconcile(delete=args.delete)
    print(
        f"orphaned={len(result.orphaned)} missing={len(result.missing)} "
        f"removed={result.removed}"
        f" removed_upload_parts={result.removed_upload_parts}"
        f" expired_attachment_uploads={result.expired_attachment_uploads}"
        f" expired_additional_file_stages={result.expired_additional_file_stages}"
        f" unreferenced_blobs={result.unreferenced_blobs}"
        f" recovered_jobs={result.recovered_jobs}"
    )
    for storage_key in result.missing:
        print(f"missing: {storage_key}")
    for storage_key in result.orphaned:
        print(f"orphaned: {storage_key}")


if __name__ == "__main__":
    main()
