"""Data about the parts of a 3D preview, to color them by. See docs/architecture/model-colors.md."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import read_bom
from modelryx.api.previews import preview_items
from modelryx.core.access import require_readable_revision
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.models import Item, Revision
from modelryx.services.part_data import (
    ReleaseState,
    classes_by_item,
    physical_by_revision,
    release_states,
)
from modelryx.services.preview_links import link_preview

router = APIRouter(prefix="/api/v1", tags=["part-data"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]


class PartClassLabel(BaseModel):
    code: str
    name: str


class PartData(BaseModel):
    item_id: uuid.UUID
    item_number: str
    item_name: str
    item_type: str
    revision_id: uuid.UUID
    revision_code: str
    material: str | None
    # From the root of the class tree down to the item's own class. Empty without a class.
    class_path: list[PartClassLabel]
    standard_status: str | None
    release_state: ReleaseState


class LinkedPart(BaseModel):
    # The item of the preview's structure that this component is.
    preview_id: str
    by_name: bool
    revision_id: uuid.UUID


class PreviewPartData(BaseModel):
    # Each revision once, however often the assembly uses it.
    parts: list[PartData]
    links: list[LinkedPart]
    # Lines of the parts list that belong to no 3D part, or not clearly to one.
    unlinked: int
    # For the model of a single part: the revision that all of it belongs to.
    whole: uuid.UUID | None


@router.get("/revisions/{revision_id}/preview/part-data", response_model=PreviewPartData)
def preview_part_data(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    snapshot_id: uuid.UUID | None = None,
) -> PreviewPartData:
    """The data is what is true now, for the revisions that the assembly uses."""
    revision = require_readable_revision(db, revision_id, principal)
    item = db.get_one(Item, revision.part_id)
    if item.part_type != "ASSEMBLY":
        return PreviewPartData(
            parts=_part_data(db, {revision.id}), links=[], unlinked=0, whole=revision.id
        )
    occurrences = read_bom(
        revision_id, db, principal, depth=20, view="engineering", snapshot_id=snapshot_id
    ).occurrences
    lines = {}
    waiting = list(occurrences)
    while waiting:
        line = waiting.pop()
        lines[str(line.id)] = line
        waiting.extend(line.children)
    if not lines:
        return PreviewPartData(parts=[], links=[], unlinked=0, whole=None)
    found = link_preview(occurrences, preview_items(db, revision_id, settings, snapshot_id))
    by_name = set(found.by_name)
    links = [
        LinkedPart(
            preview_id=preview_id,
            by_name=line_id in by_name,
            revision_id=lines[line_id].child_revision.id,
        )
        for line_id, preview_id in found.matches.items()
    ]
    return PreviewPartData(
        parts=_part_data(db, {link.revision_id for link in links}),
        links=links,
        unlinked=len(found.ambiguous) + len(found.unmapped),
        whole=None,
    )


def _part_data(db: Session, revision_ids: set[uuid.UUID]) -> list[PartData]:
    if not revision_ids:
        return []
    rows = db.execute(
        select(Revision, Item)
        .join(Item, Item.id == Revision.part_id)
        .where(Revision.id.in_(revision_ids))
        .order_by(Item.part_number, Revision.revision_code)
    ).all()
    physical = physical_by_revision(db, revision_ids)
    classes = classes_by_item(db, {item.id for _, item in rows})
    states = release_states(db, [revision for revision, _ in rows])
    result = []
    for revision, item in rows:
        path, status = classes.get(item.id, ([], None))
        facts = physical.get(revision.id)
        result.append(
            PartData(
                item_id=item.id,
                item_number=item.part_number,
                item_name=item.name,
                item_type=item.part_type,
                revision_id=revision.id,
                revision_code=revision.revision_code,
                # An assembly's metadata can name the material of one of its parts.
                material=((facts.material or "").strip() or None)
                if facts and item.part_type != "ASSEMBLY"
                else None,
                class_path=[PartClassLabel(code=row.code, name=row.name) for row in path],
                standard_status=status,
                release_state=states[revision.id],
            )
        )
    return result
