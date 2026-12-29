"""Helpers for immutable content blobs shared by independent file records."""

from __future__ import annotations

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from modelryx.models import ArtifactFile, ContentBlob


def is_saved_content(db: Session, storage_key: str) -> bool:
    """Whether a saved file record uses this stored file.

    The first check-in of a CAD file adopts the uploaded object as shared content, so deleting
    the file of an upload could delete the CAD file of a revision.
    """
    return bool(
        db.scalar(
            select(
                or_(
                    exists().where(ContentBlob.storage_key == storage_key),
                    exists().where(ArtifactFile.storage_key == storage_key),
                )
            )
        )
    )


def without_shared_blob_keys(db: Session, keys: list[str]) -> list[str]:
    """Drop storage keys that belong to a content blob.

    Blobs can be shared by items in different projects, so purging one item or revision
    must never delete them directly. The reconciler deletes a blob once no file
    references it.
    """
    if not keys:
        return keys
    blob_keys = set(
        db.scalars(select(ContentBlob.storage_key).where(ContentBlob.storage_key.in_(set(keys))))
    )
    return [key for key in keys if key not in blob_keys]
