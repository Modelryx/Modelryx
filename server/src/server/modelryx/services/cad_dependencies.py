"""Distinguish native package dependencies from managed assembly occurrences."""

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import ArtifactFile


def linked_drawing_files(db: Session, drawing: ArtifactFile) -> list[ArtifactFile]:
    """The files stored in one package with a Solid Edge drawing: the models that it shows.

    Solid Edge cannot save a drawing safely without them. Other documents are edited on their
    own, and the workers refuse a package for them.
    """
    if drawing.artifact_id is None or Path(drawing.original_filename).suffix.casefold() != ".dft":
        return []
    return list(
        db.scalars(
            select(ArtifactFile)
            .where(
                ArtifactFile.artifact_id == drawing.artifact_id,
                ArtifactFile.id != drawing.id,
                ArtifactFile.state == "VERIFIED",
            )
            .order_by(ArtifactFile.reference_name, ArtifactFile.id)
        )
    )


def is_managed_bom_reference(reference: dict) -> bool:
    properties = reference.get("properties")
    return not isinstance(properties, dict) or properties.get("is_bom_occurrence") is not False
