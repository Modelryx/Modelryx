import argparse
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select

from modelryx.cad.part_drafts import draft_prefix
from modelryx.core.config import get_settings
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
from modelryx.services.storage import get_storage, upload_partial_path, work_root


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


def reconcile(*, delete: bool = False) -> ReconciliationResult:
    settings = get_settings()
    storage = get_storage(settings)

    def discard(storage_key: str) -> None:
        storage.delete(storage_key)
        upload_partial_path(settings, storage_key).unlink(missing_ok=True)

    with SessionLocal() as db:
        expired_attachments = list(
            db.scalars(
                select(Artifact).where(
                    Artifact.attachment_id.is_not(None),
                    Artifact.state == "UPLOADING",
                    Artifact.expires_at.is_not(None),
                    Artifact.expires_at < datetime.now(UTC),
                )
            )
        )
        for version in expired_attachments:
            version.state = "EXPIRED"
            artifact = db.scalar(select(ArtifactFile).where(ArtifactFile.artifact_id == version.id))
            artifact.state = "CANCELLED"
            if delete:
                discard(artifact.storage_key)
        stage_cutoff = datetime.now(UTC).timestamp() - settings.upload_expiry_seconds
        expired_stages = list(
            db.scalars(
                select(AdditionalFileStage).where(
                    AdditionalFileStage.status.in_(["DRAFT", "READY"]),
                    AdditionalFileStage.updated_at < datetime.fromtimestamp(stage_cutoff, UTC),
                )
            )
        )
        for stage in expired_stages:
            stage.status = "CANCELLED"
            if delete:
                discard(stage.storage_key)
                stage.content_blob_id = None
        recovery = recover_abandoned_jobs(db, settings)
        db.flush()
        artifacts = list(db.scalars(select(ArtifactFile)))
        blobs = list(db.scalars(select(ContentBlob)))
        additional_file_stages = list(db.scalars(select(AdditionalFileStage)))
        staged_files = list(db.scalars(select(StagingFile)))
        completed_staging_ids = set(
            db.scalars(select(StagingSession.id).where(StagingSession.status == "COMPLETED"))
        )
        referenced_blob_ids = {
            row.content_blob_id for row in artifacts if row.content_blob_id is not None
        } | {
            row.content_blob_id
            for row in additional_file_stages
            if row.content_blob_id is not None and row.status != "CANCELLED"
        }
        unreferenced_blobs = [blob for blob in blobs if blob.id not in referenced_blob_ids]
        if delete:
            for blob in unreferenced_blobs:
                storage.delete(blob.storage_key)
                db.delete(blob)
            blobs = [blob for blob in blobs if blob.id in referenced_blob_ids]
        # The files of a new part stay until its draft expires.
        draft_prefixes = tuple(draft_prefix(row) + "/" for row in db.scalars(select(PartDraft.id)))
        db.commit()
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
        if blob.state == "VERIFIED" and not storage.exists(blob.storage_key)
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
        for storage_key in orphaned:
            storage.delete(storage_key)
            removed += 1
    removed_upload_parts = _remove_stale_upload_parts(settings, cutoff, delete)
    return ReconciliationResult(
        orphaned=orphaned,
        missing=missing,
        removed=removed,
        removed_upload_parts=removed_upload_parts,
        expired_attachment_uploads=len(expired_attachments),
        expired_additional_file_stages=len(expired_stages),
        unreferenced_blobs=len(unreferenced_blobs),
        recovered_jobs=recovery.requeued + recovery.failed,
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
    parser = argparse.ArgumentParser(description="Reconcile database artifacts and local storage")
    parser.add_argument("--delete", action="store_true", help="delete aged orphan files")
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
