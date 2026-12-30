"""The one place that makes content versions of a revision.

Every way to save content (check-in, Additional Files, a CAD edit, a copied revision) ends in
``create_content_version``, so that a rule for saved content has to be written only once.
"""

import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.models import (
    Artifact,
    ArtifactFile,
    BomLine,
    BomViewRevision,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
)
from modelryx.services.release_evidence import bom_view_at_snapshot
from modelryx.services.storage import StorageProvider

# Shared by revisions. Everything else is copied, so that each revision has its own.
SHARED_RELATION_TYPES = frozenset({"ATTACHMENT", "REFERENCE"})


class ReleasedRevisionError(ValueError):
    """The content of a released revision cannot change."""


class MissingContentError(ValueError):
    """A file that has to be copied is not in storage."""


def lock_working_revision(db: Session, revision_id: uuid.UUID) -> None:
    """Refuse a released revision, also one released meanwhile.

    The row stays locked until the caller commits, so a release cannot slip in between.
    """
    lifecycle = db.scalar(
        select(Revision.lifecycle_state).where(Revision.id == revision_id).with_for_update()
    )
    if lifecycle != "WORKING":
        raise ReleasedRevisionError("Released revisions are immutable")


def create_content_version(
    db: Session,
    revision_id: uuid.UUID,
    relation_ids: Sequence[uuid.UUID],
    *,
    actor_id: uuid.UUID,
    commit_id: uuid.UUID | None = None,
    comment: str | None = None,
    copied_from: RevisionContentSnapshot | None = None,
) -> RevisionContentSnapshot:
    """Add a content version with exactly these files, in this order.

    The BOM of a revision stays valid for its later versions until one brings its own. A new
    revision has none yet: name the version that it was made from in ``copied_from``.
    """
    lock_working_revision(db, revision_id)
    owned = set(
        db.scalars(
            select(RevisionArtifactRelation.id).where(
                RevisionArtifactRelation.revision_id == revision_id,
                RevisionArtifactRelation.id.in_(relation_ids),
            )
        )
    )
    if owned != set(relation_ids):
        raise ValueError("A content version can only contain files of its own revision")
    latest = db.scalar(
        select(func.max(RevisionContentSnapshot.sequence)).where(
            RevisionContentSnapshot.revision_id == revision_id
        )
    )
    snapshot = RevisionContentSnapshot(
        revision_id=revision_id,
        sequence=(latest or 0) + 1,
        commit_id=commit_id or uuid.uuid4(),
        comment=comment,
        created_by=actor_id,
    )
    db.add(snapshot)
    db.flush()
    for sequence, relation_id in enumerate(relation_ids):
        db.add(
            RevisionContentSnapshotArtifact(
                snapshot_id=snapshot.id, relation_id=relation_id, sequence=sequence
            )
        )
    if copied_from is not None and copied_from.revision_id != revision_id:
        _copy_bom(db, copied_from, snapshot, actor_id)
    db.flush()
    return snapshot


def _copy_bom(
    db: Session,
    source: RevisionContentSnapshot,
    target: RevisionContentSnapshot,
    actor_id: uuid.UUID,
) -> None:
    source_view = bom_view_at_snapshot(db, source)
    if source_view is None:
        return
    view = BomViewRevision(
        revision_id=target.revision_id, snapshot_id=target.id, sequence=1, created_by=actor_id
    )
    db.add(view)
    db.flush()
    lines = db.scalars(
        select(BomLine)
        .where(BomLine.bom_view_revision_id == source_view.id)
        .order_by(BomLine.sequence, BomLine.id)
    )
    for sequence, line in enumerate(lines):
        db.add(
            BomLine(
                bom_view_revision_id=view.id,
                parent_revision_id=target.revision_id,
                child_revision_id=line.child_revision_id,
                occurrence_key=line.occurrence_key,
                source_reference=line.source_reference,
                reference_designator=line.reference_designator,
                transform=line.transform,
                is_suppressed=line.is_suppressed,
                is_visible=line.is_visible,
                properties_json=line.properties_json,
                quantity=line.quantity,
                sequence=sequence,
            )
        )


def snapshot_content(
    db: Session, snapshot_id: uuid.UUID
) -> list[tuple[RevisionArtifactRelation, Artifact]]:
    """The files of a content version, in order."""
    return [
        (relation, artifact)
        for relation, artifact in db.execute(
            select(RevisionArtifactRelation, Artifact)
            .join(
                RevisionContentSnapshotArtifact,
                RevisionContentSnapshotArtifact.relation_id == RevisionArtifactRelation.id,
            )
            .join(Artifact, Artifact.id == RevisionArtifactRelation.artifact_id)
            .where(RevisionContentSnapshotArtifact.snapshot_id == snapshot_id)
            .order_by(RevisionContentSnapshotArtifact.sequence, RevisionArtifactRelation.id)
        )
    ]


def without_edited(
    content: Collection[tuple[RevisionArtifactRelation, Artifact]],
    edited_artifact_id: uuid.UUID | None,
) -> list[tuple[RevisionArtifactRelation, Artifact]]:
    """The content that an edit leaves alone, sources before what is made from them.

    That is everything but the edited CAD file and files made from it, or from a source that the
    content no longer has.
    """
    waiting = [row for row in content if row[1].id != edited_artifact_id]
    carried: list[tuple[RevisionArtifactRelation, Artifact]] = []
    carried_ids: set[uuid.UUID] = set()
    while ready := [
        row
        for row in waiting
        if row[1].classification != "DERIVED" or row[1].derived_from_artifact_id in carried_ids
    ]:
        carried.extend(ready)
        carried_ids.update(artifact.id for _, artifact in ready)
        waiting = [row for row in waiting if row[1].id not in carried_ids]
    return carried


def copy_content(
    db: Session,
    storage: StorageProvider,
    content: Collection[tuple[RevisionArtifactRelation, Artifact]],
    revision_id: uuid.UUID,
    key_prefix: str,
    actor_id: uuid.UUID,
    created_keys: list[str],
) -> tuple[list[RevisionArtifactRelation], dict[uuid.UUID, Artifact]]:
    """Link content to a new revision. Returns the links, and the copy of each copied artifact.

    Additional Files and references are shared; the new revision gets its own artifacts for the
    rest. New objects are added to ``created_keys``: the caller deletes them if it cannot commit.
    """
    copies: dict[uuid.UUID, Artifact] = {}
    relations = []
    for source_relation, source in content:
        target = source
        if source_relation.relation_type not in SHARED_RELATION_TYPES:
            generation = db.scalar(
                select(func.max(Artifact.generation)).where(
                    Artifact.artifact_key == source.artifact_key
                )
            )
            made_from = copies.get(source.derived_from_artifact_id)
            target = Artifact(
                artifact_key=source.artifact_key,
                attachment_id=source.attachment_id,
                generation=(generation or 0) + 1,
                artifact_type=source.artifact_type,
                name=source.name,
                description=source.description,
                comment=source.comment,
                classification=source.classification,
                source=source.source,
                derived_from_artifact_id=(
                    made_from.id if made_from else source.derived_from_artifact_id
                ),
                generator=source.generator,
                generator_version=source.generator_version,
                state="READY",
                created_by=actor_id,
                ready_at=datetime.now(UTC),
            )
            db.add(target)
            db.flush()
            copies[source.id] = target
            _copy_files(db, storage, source, target, revision_id, key_prefix, created_keys)
        relation = RevisionArtifactRelation(
            revision_id=revision_id,
            artifact_id=target.id,
            relation_type=source_relation.relation_type,
            sequence=source_relation.sequence,
            is_primary=source_relation.is_primary,
            created_by=actor_id,
        )
        db.add(relation)
        relations.append(relation)
    db.flush()
    return relations, copies


def _copy_files(
    db: Session,
    storage: StorageProvider,
    source: Artifact,
    target: Artifact,
    revision_id: uuid.UUID,
    key_prefix: str,
    created_keys: list[str],
) -> None:
    for file in db.scalars(
        select(ArtifactFile)
        .where(ArtifactFile.artifact_id == source.id, ArtifactFile.state == "VERIFIED")
        .order_by(ArtifactFile.reference_name, ArtifactFile.id)
    ):
        name = Path(file.original_filename).name
        if not storage.exists(file.storage_key):
            raise MissingContentError(f"Stored file is missing: {name}")
        file_id = uuid.uuid4()
        storage_key = file.storage_key
        # A content blob is never changed or deleted while a file uses it.
        if file.content_blob_id is None:
            storage_key = f"{key_prefix}/{file_id}/{name}"
            storage.copy(file.storage_key, storage_key)
            created_keys.append(storage_key)
        db.add(
            ArtifactFile(
                id=file_id,
                artifact_id=target.id,
                content_blob_id=file.content_blob_id,
                reference_name=file.reference_name,
                role=file.role,
                revision_id=revision_id,
                kind=file.kind,
                storage_key=storage_key,
                original_filename=file.original_filename,
                mime_type=file.mime_type,
                byte_size=file.byte_size,
                sha256=file.sha256,
                state="VERIFIED",
                required=file.required,
            )
        )
