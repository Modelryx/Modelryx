"""Batch source fingerprints with the same visibility rules as revision reads."""

import uuid

from fastapi import HTTPException
from sqlalchemy import func, select

from modelryx.core.access import accessible_project_ids
from modelryx.core.audit import user_for_principal
from modelryx.models import (
    Item,
    MetadataExtraction,
    Project,
    Revision,
    RevisionContentSnapshot,
)

BATCH_SIZE = 500
MAX_BATCH_SOURCES = 2048


def _groups(values):
    ordered = sorted(set(values), key=str)
    for offset in range(0, len(ordered), BATCH_SIZE):
        yield ordered[offset : offset + BATCH_SIZE]


def _load(db, model, ids, fresh):
    result = {}
    for group in _groups(ids):
        rows = db.scalars(
            select(model).where(model.id.in_(group)).execution_options(populate_existing=fresh)
        )
        result.update((row.id, row) for row in rows)
    return result


def source_versions(db, principals, pointers, *, fresh=False):
    """Resolve every pointer, authorize every principal, and hash each input once.

    Capture preserves ORM values used by a query. Verification refreshes loaded
    rows, so stale session caches cannot approve a changed source. No excerpts or
    vectors are copied into the returned records.
    """
    from modelryx.engineering_search.feedback import source_record

    if len(pointers) > MAX_BATCH_SOURCES:
        raise HTTPException(413, "Too many feedback evidence dependencies")
    if not pointers:
        return []
    if not principals:
        raise HTTPException(404, "Feedback evidence is unavailable")
    parsed = [
        (
            uuid.UUID(str(p["item_id"])),
            uuid.UUID(str(p["revision_id"])) if p.get("revision_id") else None,
            p.get("scope") == "item",
        )
        for p in pointers
    ]
    items = _load(db, Item, (p[0] for p in parsed), fresh)
    selected = []
    for item_id, revision_id, item_only in parsed:
        item = items.get(item_id)
        if item is None or item.status != "ACTIVE":
            raise HTTPException(404, "Feedback evidence is unavailable")
        selected.append((item, None if item_only else revision_id or item.current_revision_id))
    revisions = _load(
        db, Revision, (revision_id for _, revision_id in selected if revision_id), fresh
    )
    restricted = any(
        row.state not in {"READY", "READY_WITH_WARNINGS"} for row in revisions.values()
    )
    # Match readable_item_revision: non-ready reads require a live account,
    # followed by administrator or item ownership, independent of creator role.
    actors = [
        (principal, user_for_principal(db, principal).id if restricted else None)
        for principal in principals
    ]
    # Project scope: one query when every source is in an open project (the common case),
    # otherwise one more per principal.
    project_ids = {item.project_id for item, _ in selected}
    closed = set(
        db.scalars(
            select(Project.id).where(Project.id.in_(project_ids), Project.is_open.is_not(True))
        )
    )
    if closed:
        for principal in principals:
            if accessible_project_ids(db, principal, closed) != closed:
                raise HTTPException(404, "Feedback evidence is unavailable")
    for item, revision_id in selected:
        revision = revisions.get(revision_id)
        if revision_id and (revision is None or revision.part_id != item.id):
            raise HTTPException(404, "Feedback evidence is unavailable")
        if revision and revision.state not in {"READY", "READY_WITH_WARNINGS"}:
            if any(
                p.role != "administrator" and item.created_by != actor_id for p, actor_id in actors
            ):
                raise HTTPException(404, "Feedback evidence is unavailable")
    extractions = _load(
        db,
        MetadataExtraction,
        (
            row.current_metadata_extraction_id
            for row in revisions.values()
            if row.current_metadata_extraction_id
        ),
        fresh,
    )
    snapshots = {}
    for group in _groups(revisions):
        latest = (
            select(
                RevisionContentSnapshot.revision_id,
                RevisionContentSnapshot.id,
                func.row_number()
                .over(
                    partition_by=RevisionContentSnapshot.revision_id,
                    order_by=RevisionContentSnapshot.sequence.desc(),
                )
                .label("position"),
            )
            .where(RevisionContentSnapshot.revision_id.in_(group))
            .subquery()
        )
        snapshots.update(
            db.execute(
                select(latest.c.revision_id, latest.c.id).where(latest.c.position == 1)
            ).all()
        )
    # Keep the freshly loaded objects alive for the rest of this request. This
    # does not skip future reads: verification always reloads rows above.
    db.info["feedback_source_rows"] = (items, revisions, extractions)
    records = {}
    for item, revision_id in selected:
        key = item.id, revision_id
        if key not in records:
            records[key] = source_record(
                item,
                revisions.get(revision_id),
                extractions.get(revisions[revision_id].current_metadata_extraction_id)
                if revision_id
                else None,
                snapshots.get(revision_id),
            )
    return [records[item.id, revision_id] for item, revision_id in selected]


def versions_available(db, principals, versions):
    try:
        return source_versions(db, principals, versions, fresh=True) == versions
    except (HTTPException, KeyError, TypeError, ValueError, AttributeError):
        return False
