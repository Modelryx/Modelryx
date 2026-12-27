import uuid
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from modelryx.models import (
    Artifact,
    ArtifactFile,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
)


def latest_content_snapshot_id(db: Session, revision_id: uuid.UUID) -> uuid.UUID | None:
    return db.scalar(
        select(RevisionContentSnapshot.id)
        .where(RevisionContentSnapshot.revision_id == revision_id)
        .order_by(RevisionContentSnapshot.sequence.desc())
    )


def current_artifact_files(
    db: Session,
    revision_id: uuid.UUID,
    *,
    artifact_types: Collection[str] | None = None,
    states: Collection[str] = ("VERIFIED",),
) -> list[ArtifactFile]:
    """Return files related through the latest immutable revision content snapshot."""
    snapshot_id = latest_content_snapshot_id(db, revision_id)
    if snapshot_id is None:
        return []
    return artifact_files_for_snapshot(
        db, revision_id, snapshot_id, artifact_types=artifact_types, states=states
    )


def identity_files(db: Session, revision_id: uuid.UUID) -> list[ArtifactFile]:
    """Return the CAD files that identify a revision when somebody uploads the same file.

    Secondary files are the dependencies of a package, not the item itself. A drawing counts
    only if the item was made from it: one that is attached to a part is not that part.
    """
    files = [file for file in current_artifact_files(db, revision_id) if file.role == "PRIMARY"]
    drawings = {file.artifact_id for file in files if file.kind == "DRAWING"}
    own_drawings = (
        set(
            db.scalars(
                select(RevisionArtifactRelation.artifact_id).where(
                    RevisionArtifactRelation.revision_id == revision_id,
                    RevisionArtifactRelation.artifact_id.in_(drawings),
                    RevisionArtifactRelation.is_primary.is_(True),
                )
            )
        )
        if drawings
        else set()
    )
    return [
        file
        for file in files
        if file.kind in {"NATIVE", "STEP"} or file.artifact_id in own_drawings
    ]


def artifact_files_for_snapshot(
    db: Session,
    revision_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    *,
    artifact_types: Collection[str] | None = None,
    states: Collection[str] = ("VERIFIED",),
) -> list[ArtifactFile]:
    """Return files included in one immutable revision content snapshot.

    The primary artifact comes first: callers process the first PRIMARY file, and a drawing
    attached to a part has a PRIMARY file of its own.
    """
    statement = (
        select(ArtifactFile)
        .join(Artifact, Artifact.id == ArtifactFile.artifact_id)
        .join(RevisionArtifactRelation, RevisionArtifactRelation.artifact_id == Artifact.id)
        .join(
            RevisionContentSnapshotArtifact,
            RevisionContentSnapshotArtifact.relation_id == RevisionArtifactRelation.id,
        )
        .where(
            RevisionArtifactRelation.revision_id == revision_id,
            RevisionContentSnapshotArtifact.snapshot_id == snapshot_id,
            ArtifactFile.state.in_(states),
        )
        .order_by(
            RevisionArtifactRelation.is_primary.desc(),
            RevisionContentSnapshotArtifact.sequence,
            ArtifactFile.reference_name,
            ArtifactFile.id,
        )
    )
    if artifact_types is not None:
        statement = statement.where(Artifact.artifact_type.in_(artifact_types))
    return list(db.scalars(statement).unique())


def revisions_with_current_artifact_types(
    db: Session,
    revision_ids: Collection[uuid.UUID],
    artifact_types: Collection[str],
    *,
    states: Collection[str] = ("VERIFIED",),
) -> set[uuid.UUID]:
    """Return revisions whose latest snapshot contains a matching Artifact file."""
    if not revision_ids or not artifact_types:
        return set()
    latest_sequences = (
        select(
            RevisionContentSnapshot.revision_id.label("revision_id"),
            func.max(RevisionContentSnapshot.sequence).label("sequence"),
        )
        .where(RevisionContentSnapshot.revision_id.in_(revision_ids))
        .group_by(RevisionContentSnapshot.revision_id)
        .subquery()
    )
    statement = (
        select(RevisionArtifactRelation.revision_id)
        .join(
            latest_sequences,
            latest_sequences.c.revision_id == RevisionArtifactRelation.revision_id,
        )
        .join(
            RevisionContentSnapshot,
            (RevisionContentSnapshot.revision_id == latest_sequences.c.revision_id)
            & (RevisionContentSnapshot.sequence == latest_sequences.c.sequence),
        )
        .join(
            RevisionContentSnapshotArtifact,
            (RevisionContentSnapshotArtifact.snapshot_id == RevisionContentSnapshot.id)
            & (RevisionContentSnapshotArtifact.relation_id == RevisionArtifactRelation.id),
        )
        .join(Artifact, Artifact.id == RevisionArtifactRelation.artifact_id)
        .join(ArtifactFile, ArtifactFile.artifact_id == Artifact.id)
        .where(
            Artifact.artifact_type.in_(artifact_types),
            ArtifactFile.state.in_(states),
        )
        .distinct()
    )
    return set(db.scalars(statement))


def has_published_derived_content(db: Session, revision_id: uuid.UUID) -> bool:
    """A failed refresh must not invalidate representations in the published snapshot."""
    return any(
        (artifact := db.get(Artifact, file.artifact_id)) is not None
        and artifact.classification == "DERIVED"
        for file in current_artifact_files(db, revision_id, artifact_types={"GLB", "METADATA"})
    )
