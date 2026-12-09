"""Hidden links between independent items that hold identical primary files.

When someone checks in a file identical to an item they cannot read, the upload becomes
its own item. This module records which unreadable items it duplicates so administrators
can find and merge them later, without revealing anything to the uploader.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.core.access import can_access_item
from modelryx.core.auth import Principal
from modelryx.models import ArtifactFile, Item, ItemDuplicateLink, Revision


def record_hidden_duplicates(
    db: Session,
    new_item: Item,
    sha256: str,
    principal: Principal,
    actor_id: uuid.UUID,
) -> list[uuid.UUID]:
    """Link ``new_item`` to existing items with the same primary file that the
    uploader cannot read. Returns the linked item ids."""
    candidate_ids = set(
        db.scalars(
            select(Revision.part_id)
            .join(ArtifactFile, ArtifactFile.revision_id == Revision.id)
            .where(
                ArtifactFile.sha256 == sha256.casefold(),
                ArtifactFile.role == "PRIMARY",
                ArtifactFile.state == "VERIFIED",
                Revision.part_id != new_item.id,
            )
        )
    )
    linked: list[uuid.UUID] = []
    for item_id in sorted(candidate_ids, key=str):
        existing = db.get(Item, item_id)
        if existing is None or can_access_item(db, existing, principal):
            continue
        if db.get(ItemDuplicateLink, (new_item.id, existing.id)) is None:
            db.add(
                ItemDuplicateLink(
                    item_id=new_item.id,
                    duplicate_of_item_id=existing.id,
                    sha256=sha256.casefold(),
                    created_by=actor_id,
                )
            )
        linked.append(existing.id)
    if linked:
        db.flush()
    return linked
