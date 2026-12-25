"""The BOM of an assembly as an Excel or CSV file. See docs/architecture/bom-export.md."""

import re
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.assemblies import (
    TERMINAL_STRUCTURES,
    bom_structure,
    left_out_reason,
    manufacturing_occurrences,
    read_bom,
)
from modelryx.core.access import can_read_revision
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.models import Item, Revision, RevisionContentSnapshot
from modelryx.models.schemas import BomOccurrenceResponse
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.part_data import classes_by_item, physical_by_revision, release_states
from modelryx.services.release_evidence import released_evidence
from modelryx.services.storage import content_disposition
from modelryx.services.table_export import (
    MEDIA_TYPES,
    Cell,
    Column,
    ExportFormat,
    Table,
    write_table,
)

router = APIRouter(prefix="/api/v1", tags=["bom-export"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Contents = Literal["parts", "structure", "direct"]

MAX_LINES = 50_000
_NAMES = {
    "parts": ("Parts list", "parts-list"),
    "structure": ("Structure", "structure"),
    "direct": ("Direct components", "components"),
}
_IDENTITY = (
    Column("Item number", 20),
    Column("Name", 32),
    Column("Revision", 10),
    Column("State", 14),
)
_DETAILS = (
    Column("Type", 11),
    Column("BOM structure", 14),
    Column("Material", 24),
    Column("Mass per piece (kg)", 12),
    Column("Total mass (kg)", 12),
    Column("Class", 24),
    Column("Standard status", 14),
    Column("Description", 40),
)


@dataclass(frozen=True)
class Line:
    occurrence: BomOccurrenceResponse
    # In the assembly directly above, and in the whole assembly.
    quantity: int
    total: int
    level: int = 1
    position: str = ""


def bom_lines(occurrences: list[BomOccurrenceResponse], *, deep: bool) -> Iterator[Line]:
    """The lines of a structured BOM from the top down, with equal ones of an assembly together."""

    def visit(rows: list[BomOccurrenceResponse], above: int, level: int, prefix: str):
        merged: dict[tuple, tuple[BomOccurrenceResponse, int]] = {}
        for row in rows:
            key = (row.child_revision.id, bom_structure(row))
            first, quantity = merged.get(key, (row, 0))
            merged[key] = (first, quantity + row.quantity)
        for number, (row, quantity) in enumerate(merged.values(), start=1):
            position = f"{prefix}{number}"
            total = above * quantity
            yield Line(row, quantity, total, level, position)
            if deep:
                yield from visit(row.children, total, level + 1, f"{position}.")

    yield from visit(occurrences, 1, 1, "")


def _left_out(occurrences: list[BomOccurrenceResponse], *, deep: bool) -> Counter[str]:
    """How many lines are not in the file, by the reason."""
    counts: Counter[str] = Counter()
    for row in occurrences:
        if reason := left_out_reason(row):
            counts[reason] += 1
        elif deep and bom_structure(row) not in TERMINAL_STRUCTURES:
            counts.update(_left_out(row.children, deep=True))
    return counts


def _limited(lines: Iterable[Line]) -> list[Line]:
    result = []
    for line in lines:
        if len(result) == MAX_LINES:
            raise HTTPException(
                status_code=422,
                detail=f"This BOM has more than {MAX_LINES:,} lines. Export a subassembly instead.",
            )
        result.append(line)
    return result


def _words(value: str) -> str:
    return value.replace("_", " ").capitalize()


def _rows(
    db: Session, lines: list[Line], contents: Contents
) -> tuple[list[list[Cell]], int]:
    """The cells of each line, and for how many different parts the mass is unknown."""
    revision_ids = {line.occurrence.child_revision.id for line in lines}
    physical = physical_by_revision(db, revision_ids)
    classes = classes_by_item(db, {line.occurrence.child_part.id for line in lines})
    states = release_states(db, db.scalars(select(Revision).where(Revision.id.in_(revision_ids))))
    without_mass = set()
    rows: list[list[Cell]] = []
    for line in lines:
        part, revision = line.occurrence.child_part, line.occurrence.child_revision
        known = physical.get(revision.id)
        mass = known.mass_kg if known else None
        # What the metadata of an assembly calls its material belongs to one of its parts.
        material = known.material if known and part.part_type != "ASSEMBLY" else None
        if mass is None:
            without_mass.add(revision.id)
        path, standard = classes.get(part.id, ([], None))
        state = _words(states[revision.id])
        identity = [part.part_number, part.name, revision.revision_code, state]
        details = [
            _words(part.part_type),
            _words(bom_structure(line.occurrence)),
            (material or "").strip() or None,
            mass,
            None if mass is None else round(mass * line.total, 6),
            path[-1].name if path else None,
            _words(standard) if standard else None,
            part.description,
        ]
        if contents == "parts":
            rows.append([*identity, line.total, *details])
        else:
            place = [line.level, line.position]
            rows.append([*place, *identity, line.quantity, line.total, *details])
    return rows, len(without_mass)


def _columns(contents: Contents) -> list[Column]:
    total = Column("Total quantity", 10)
    if contents == "parts":
        return [*_IDENTITY, total, *_DETAILS]
    place = (Column("Level", 7), Column("Position", 11))
    return [*place, *_IDENTITY, Column("Quantity", 10), total, *_DETAILS]


@router.get(
    "/items/{item_id}/revisions/{revision_id}/bom/export",
    response_class=Response,
    responses={200: {"content": {kind.split(";")[0]: {} for kind in MEDIA_TYPES.values()}}},
)
def export_bom(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    request: Request,
    db: Db,
    principal: Actor,
    contents: Annotated[Contents, Query()] = "parts",
    format: Annotated[ExportFormat, Query()] = "xlsx",
    snapshot_id: uuid.UUID | None = None,
) -> Response:
    revision = db.get(Revision, revision_id)
    item = db.get(Item, item_id)
    if (
        revision is None
        or item is None
        or revision.part_id != item.id
        or not can_read_revision(db, revision, principal)
    ):
        raise HTTPException(status_code=404, detail="Item revision not found")
    latest = latest_content_snapshot_id(db, revision.id)
    frozen = released_evidence(db, revision, snapshot_id) is not None
    older = not frozen and snapshot_id is not None and snapshot_id != latest
    if older and contents != "direct":
        raise HTTPException(
            status_code=422,
            detail="Of an older version, only the direct components are known exactly.",
        )

    def read(depth: int) -> list[BomOccurrenceResponse]:
        return read_bom(
            revision.id, db, principal, depth, "engineering", snapshot_id, None
        ).occurrences

    deep = contents != "direct"
    occurrences = read(20 if deep else 1)
    if not deep and any(bom_structure(row) == "PHANTOM" for row in occurrences):
        # The components of a phantom assembly take its place.
        occurrences = read(20)
    left_out = _left_out(occurrences, deep=deep)
    lines = _limited(
        Line(row, row.quantity, row.quantity)
        for row in manufacturing_occurrences(occurrences, parts_only=True)
    ) if contents == "parts" else _limited(
        bom_lines(manufacturing_occurrences(occurrences), deep=deep)
    )
    rows, without_mass = _rows(db, lines, contents)

    user = user_for_principal(db, principal)
    shown = db.get(RevisionContentSnapshot, snapshot_id or latest) if latest else None
    title, file_part = _NAMES[contents]
    if revision.lifecycle_state != "WORKING":
        state = _words(revision.lifecycle_state) + (
            ", with the BOM that was frozen with the release" if frozen else ""
        )
    else:
        state = "An older version" if older else "In work, can still change"
    omitted = ", ".join(f"{count:,} {reason}" for reason, count in sorted(left_out.items()))
    table = Table(
        name=title,
        columns=_columns(contents),
        rows=rows,
        levels=[line.level - 1 for line in lines] if contents == "structure" else None,
        about=[
            ("Assembly", f"{item.part_number} {item.name}"),
            ("Revision", revision.revision_code),
            ("Version", shown.sequence if shown else None),
            ("State", state),
            ("Contents", title),
            ("Lines", len(lines)),
            ("Left out", omitted or "nothing"),
            ("Parts without a known mass", without_mass),
            ("Exported by", user.display_name),
            ("Exported at (UTC)", datetime.now(UTC).strftime("%Y-%m-%d %H:%M")),
        ],
    )
    data = write_table(table, format)
    record_audit(
        db,
        actor_id=user.id,
        action="bom.export",
        entity_type="revision",
        entity_id=revision.id,
        request_id=request.state.request_id,
        details={
            "contents": contents,
            "format": format,
            "lines": len(lines),
            **({"snapshot_id": str(snapshot_id)} if snapshot_id else {}),
        },
    )
    db.commit()
    stem = re.sub(r"[^\w.-]+", "-", f"{item.part_number}_{revision.revision_code}_{file_part}")
    return Response(
        data,
        media_type=MEDIA_TYPES[format],
        headers={
            "Content-Disposition": content_disposition(f"{stem}.{format}"),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
