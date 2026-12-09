"""Helpers for immutable content blobs shared by independent file records."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import ContentBlob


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
