import uuid
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session

from modelryx.api.items import item_response, item_revision_response, revision_checkout_status
from modelryx.core.access import can_read_revision, require_readable_revision
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.metadata.reading import active_configuration, stored_part_metadata
from modelryx.models import (
    BomLine,
    BomViewRevision,
    Part,
    Revision,
    RevisionContentSnapshot,
    RevisionRelease,
)
from modelryx.models.schemas import (
    BomOccurrenceResponse,
    BomResponse,
    ItemBomOccurrenceResponse,
    ItemBomResponse,
    ItemRevisionResponse,
    ItemWhereUsedEntryResponse,
    ItemWhereUsedResponse,
    NativeBomResponse,
    NativeBomViewResponse,
    PartResponse,
    RevisionResponse,
    WhereUsedItemResponse,
    WhereUsedPathSegmentResponse,
    WhereUsedResponse,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.release_evidence import bom_view_at_snapshot, released_evidence

router = APIRouter(prefix="/api/v1", tags=["assemblies"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
IDENTITY_TRANSFORM = [
    1.0, 0.0, 0.0, 0.0,
    0.0, 1.0, 0.0, 0.0,
    0.0, 0.0, 1.0, 0.0,
    0.0, 0.0, 0.0, 1.0,
]
MAX_WHERE_USED_PATHS = 1000
WhereUsedScope = Literal["current", "released"]
ParentLine = tuple[BomLine, Revision, Part]


def latest_bom(db: Session, revision_id: uuid.UUID) -> BomViewRevision | None:
    return db.scalar(
        select(BomViewRevision)
        .where(BomViewRevision.revision_id == revision_id)
        .order_by(BomViewRevision.sequence.desc())
    )


def build_occurrences(
    db: Session,
    revision_id: uuid.UUID,
    principal: Principal,
    remaining_depth: int,
    ancestors: set[uuid.UUID],
    snapshot: RevisionContentSnapshot | None = None,
    pinned_revisions: dict | None = None,
    readable: dict[uuid.UUID, bool] | None = None,
    known: dict[tuple, tuple[dict | None, list[BomOccurrenceResponse]]] | None = None,
) -> list[BomOccurrenceResponse]:
    """An assembly often uses a part or a subassembly many times.

    ``readable`` remembers the access checks, and ``known`` the subassemblies with their pins. Their
    occurrences are the same objects each time and must not be changed.
    """
    readable = {} if readable is None else readable
    known = {} if known is None else known
    if revision_id in ancestors:
        raise HTTPException(status_code=409, detail="Stored assembly BOM contains a cycle")
    if pinned_revisions is not None:
        view_id = pinned_revisions[str(revision_id)]["bom_view_id"]
        bom = db.get(BomViewRevision, uuid.UUID(view_id)) if view_id else None
    elif snapshot is not None:
        bom = bom_view_at_snapshot(db, snapshot)
    else:
        bom = latest_bom(db, revision_id)
    if bom is None:
        return []
    lines = list(
        db.scalars(
            select(BomLine)
            .where(BomLine.bom_view_revision_id == bom.id)
            .order_by(BomLine.sequence, BomLine.occurrence_key, BomLine.id)
        )
    )
    components = {
        revision.id: (revision, part)
        for revision, part in db.execute(
            select(Revision, Part)
            .join(Part, Part.id == Revision.part_id)
            .where(Revision.id.in_({line.child_revision_id for line in lines}))
        )
    }
    result: list[BomOccurrenceResponse] = []
    for line in lines:
        if line.child_revision_id not in components:
            raise HTTPException(status_code=409, detail="BOM references a missing Item Revision")
        child_revision, child_part = components[line.child_revision_id]
        if child_revision.id not in readable:
            readable[child_revision.id] = can_read_revision(
                db, child_revision, principal, child_part
            )
        if not readable[child_revision.id]:
            raise HTTPException(status_code=403, detail="A referenced component is not authorized")
        children = []
        if remaining_depth > 1 and child_part.part_type == "ASSEMBLY":
            child_pins = pinned_revisions
            if child_pins is None and child_revision.lifecycle_state != "WORKING":
                child_release = db.get(RevisionRelease, child_revision.id)
                if child_release is not None:
                    child_pins = child_release.evidence_json["revisions"]
            key = (child_revision.id, remaining_depth, id(child_pins))
            if key not in known:
                # With the pins, whose ID stays theirs as long as they are kept.
                known[key] = child_pins, build_occurrences(
                    db,
                    child_revision.id,
                    principal,
                    remaining_depth - 1,
                    ancestors | {revision_id},
                    pinned_revisions=child_pins,
                    readable=readable,
                    known=known,
                )
            children = known[key][1]
        result.append(
            BomOccurrenceResponse(
                id=line.id,
                occurrence_key=line.occurrence_key,
                source_reference=line.source_reference or line.occurrence_key,
                reference_designator=line.reference_designator or line.occurrence_key,
                quantity=line.quantity,
                transform=line.transform or IDENTITY_TRANSFORM,
                is_suppressed=line.is_suppressed,
                is_visible=line.is_visible,
                properties=line.properties_json or {},
                child_part=PartResponse.model_validate(child_part),
                child_revision=RevisionResponse.model_validate(child_revision),
                children=children,
            )
        )
    return result


# These are bought or made as one piece, whatever they consist of.
TERMINAL_STRUCTURES = frozenset({"PURCHASED", "INSEPARABLE"})


def bom_structure(occurrence: BomOccurrenceResponse) -> str:
    """How the CAD system treats a component in a BOM, such as PURCHASED."""
    return str((occurrence.properties or {}).get("bom_structure") or "NORMAL").upper()


def left_out_reason(occurrence: BomOccurrenceResponse) -> str | None:
    """Why a component is not in a BOM for production, if it is not."""
    properties = occurrence.properties or {}
    if occurrence.is_suppressed:
        return "suppressed"
    if properties.get("excluded") is True:
        return "excluded"
    if properties.get("reference") is True or bom_structure(occurrence) == "REFERENCE":
        return "reference"
    return None


def manufacturing_occurrences(
    occurrences: list[BomOccurrenceResponse], *, parts_only: bool = False, multiplier: int = 1
) -> list[BomOccurrenceResponse]:
    """The components to make or to buy. An assembly without known components stays as one."""
    result: list[BomOccurrenceResponse] = []
    for occurrence in occurrences:
        structure = bom_structure(occurrence)
        if left_out_reason(occurrence):
            continue
        quantity = max(1, occurrence.quantity) * multiplier
        if structure == "PHANTOM" and occurrence.children:
            result.extend(
                manufacturing_occurrences(
                    occurrence.children, parts_only=parts_only, multiplier=quantity
                )
            )
            continue
        terminal = structure in TERMINAL_STRUCTURES
        if parts_only and occurrence.children and not terminal:
            result.extend(
                manufacturing_occurrences(
                    occurrence.children, parts_only=True, multiplier=quantity
                )
            )
            continue
        children = (
            [] if terminal or parts_only else manufacturing_occurrences(occurrence.children)
        )
        result.append(
            occurrence.model_copy(update={"quantity": quantity, "children": children})
        )
    if not parts_only:
        return result
    merged: dict[uuid.UUID, BomOccurrenceResponse] = {}
    for occurrence in result:
        key = occurrence.child_revision.id
        existing = merged.get(key)
        if existing is None:
            merged[key] = occurrence
        else:
            merged[key] = existing.model_copy(
                update={"quantity": existing.quantity + occurrence.quantity}
            )
    return list(merged.values())


@router.get("/revisions/{revision_id}/bom", response_model=BomResponse)
def read_bom(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    depth: Annotated[int, Query(ge=1, le=20)] = 20,
    view: Annotated[
        Literal["engineering", "structured", "parts_only"], Query()
    ] = "engineering",
    snapshot_id: uuid.UUID | None = None,
    release_root_id: uuid.UUID | None = None,
) -> BomResponse:
    revision = db.get(Revision, revision_id)
    if revision is None or not can_read_revision(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    part = db.get(Part, revision.part_id)
    if part is None or part.part_type != "ASSEMBLY":
        raise HTTPException(status_code=409, detail="Revision does not belong to an assembly")
    snapshot = None
    if release_root_id is not None:
        # Lazy expansion must use the same frozen graph as a recursive root read.
        if snapshot_id is not None:
            raise HTTPException(status_code=422, detail="Choose a snapshot or a release root")
        root = require_readable_revision(db, release_root_id, principal)
        pinned_revisions = released_evidence(db, root)
        if pinned_revisions is None or str(revision.id) not in pinned_revisions:
            raise HTTPException(status_code=404, detail="Revision not found in release")
    else:
        pinned_revisions = released_evidence(db, revision, snapshot_id)
        if pinned_revisions is not None:
            release_root_id = revision.id
    if pinned_revisions is None and snapshot_id is not None:
        snapshot = db.get(RevisionContentSnapshot, snapshot_id)
        if snapshot is None or snapshot.revision_id != revision.id:
            raise HTTPException(status_code=404, detail="Revision version not found")
        if latest_content_snapshot_id(db, revision.id) != snapshot_id:
            # Older root BOMs are exact, but child revisions do not pin content snapshots.
            depth = 1
    occurrences = build_occurrences(
        db, revision.id, principal, depth, set(), snapshot, pinned_revisions
    )
    if view != "engineering":
        occurrences = manufacturing_occurrences(
            occurrences, parts_only=view == "parts_only"
        )
    return BomResponse(
        release_root_id=release_root_id,
        assembly_part=PartResponse.model_validate(part),
        assembly_revision=RevisionResponse.model_validate(revision),
        occurrences=occurrences,
    )


@router.get("/revisions/{revision_id}/bom/native", response_model=NativeBomResponse)
def read_native_bom(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    view_type: Annotated[Literal["MODEL_DATA", "STRUCTURED", "PARTS_ONLY"] | None, Query()] = None,
    model_state: Annotated[str | None, Query(max_length=255)] = None,
    iassembly_member: Annotated[str | None, Query(max_length=255)] = None,
    authoritative: Annotated[bool, Query()] = True,
) -> NativeBomResponse:
    revision = db.get(Revision, revision_id)
    if revision is None or not can_read_revision(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    metadata = stored_part_metadata((revision.derived_metadata_json or {}).get("partMetadata"))
    native_views = [
        {
            "name": row["name"],
            "view_type": row["type"],
            "model_state_member_name": row.get("model_state"),
            "iassembly_member_name": row.get("family_member"),
            "rows": row["rows"],
        }
        for row in metadata.get("assembly", {}).get("bom_views", [])
    ]
    active_model_state = active_configuration(metadata, "model_state", "configuration")
    active_iassembly_member = active_configuration(metadata, "family_member")
    requested_view_type = view_type or ("STRUCTURED" if authoritative else None)
    views: list[NativeBomViewResponse] = []
    for value in native_views:
        if requested_view_type is not None and value.get("view_type") != requested_view_type:
            continue
        if (
            model_state is not None
            and str(value.get("model_state_member_name") or "").casefold()
            != model_state.casefold()
        ):
            continue
        if (
            iassembly_member is not None
            and str(value.get("iassembly_member_name") or "").casefold()
            != iassembly_member.casefold()
        ):
            continue
        views.append(NativeBomViewResponse.model_validate(value))
    selection_reason = None
    if authoritative and views:
        target_model_state = model_state or active_model_state
        target_iassembly_member = iassembly_member or active_iassembly_member

        def score(candidate: NativeBomViewResponse) -> tuple[int, str]:
            value = 0
            if target_model_state:
                if (
                    (candidate.model_state_member_name or "").casefold()
                    == target_model_state.casefold()
                ):
                    value += 4
            elif not candidate.model_state_member_name:
                value += 1
            if target_iassembly_member:
                if (
                    (candidate.iassembly_member_name or "").casefold()
                    == target_iassembly_member.casefold()
                ):
                    value += 4
            elif not candidate.iassembly_member_name:
                value += 1
            return value, candidate.name.casefold()

        views = [max(views, key=score)]
        selected = views[0]
        contexts = [
            f"model state {selected.model_state_member_name}"
            if selected.model_state_member_name else None,
            f"iAssembly member {selected.iassembly_member_name}"
            if selected.iassembly_member_name else None,
        ]
        selection_reason = "Selected active " + requested_view_type.replace("_", " ").lower()
        context = " and ".join(value for value in contexts if value)
        if context:
            selection_reason += f" for {context}"
    return NativeBomResponse(
        revision_id=revision.id,
        active_model_state=active_model_state,
        active_iassembly_member=active_iassembly_member,
        selection_reason=selection_reason,
        views=views,
    )


def _direct_parent_lines(
    db: Session, child_revision_id: uuid.UUID, principal: Principal, *, current_only: bool
) -> list[ParentLine]:
    rows = db.execute(
        select(BomLine, BomViewRevision)
        .join(BomViewRevision, BomViewRevision.id == BomLine.bom_view_revision_id)
        .where(BomLine.child_revision_id == child_revision_id)
        .order_by(BomLine.occurrence_key, BomLine.id)
    ).all()
    result: list[ParentLine] = []
    for line, bom in rows:
        latest = latest_bom(db, bom.revision_id)
        if latest is None or latest.id != bom.id:
            continue
        parent_revision = db.get(Revision, line.parent_revision_id)
        parent_part = db.get(Part, parent_revision.part_id) if parent_revision else None
        if (
            parent_revision is None
            or parent_part is None
            or (current_only and parent_part.current_revision_id != parent_revision.id)
            or not can_read_revision(db, parent_revision, principal)
        ):
            continue
        result.append((line, parent_revision, parent_part))
    return result


def _released_parent_lines(
    db: Session, baseline: RevisionRelease, principal: Principal
) -> dict[uuid.UUID, list[ParentLine]]:
    view_ids = [
        uuid.UUID(node["bom_view_id"])
        for node in baseline.evidence_json["revisions"].values()
        if node["bom_view_id"] is not None
    ]
    parents: dict[uuid.UUID, list[ParentLine]] = defaultdict(list)
    for line, revision, part in db.execute(
        select(BomLine, Revision, Part)
        .join(Revision, Revision.id == BomLine.parent_revision_id)
        .join(Part, Part.id == Revision.part_id)
        .where(BomLine.bom_view_revision_id.in_(view_ids))
        .order_by(BomLine.occurrence_key, BomLine.id)
    ):
        if can_read_revision(db, revision, principal):
            parents[line.child_revision_id].append((line, revision, part))
    return parents


def find_where_used(
    db: Session, principal: Principal, revisions: list[Revision], depth: int, scope: WhereUsedScope
) -> tuple[list[WhereUsedItemResponse], list[str]]:
    revisions = [revision for revision in revisions if can_read_revision(db, revision, principal)]
    if not revisions:
        return [], []
    items: list[WhereUsedItemResponse] = []
    warnings: set[str] = set()

    def visit(
        parents: Callable[[uuid.UUID], list[ParentLine]],
        include: Callable[[Revision], bool],
        child_revision: Revision,
        path: list[WhereUsedPathSegmentResponse],
        total_quantity: int,
        remaining_depth: int,
        ancestors: frozenset[uuid.UUID],
    ) -> None:
        if len(items) >= MAX_WHERE_USED_PATHS:
            warnings.add(
                f"Where-used traversal was limited to {MAX_WHERE_USED_PATHS} assembly paths"
            )
            return
        if remaining_depth == 0:
            if parents(child_revision.id):
                warnings.add(f"Where-used traversal stopped at the requested depth of {depth}")
            return
        for line, parent_revision, parent_part in parents(child_revision.id):
            if len(items) >= MAX_WHERE_USED_PATHS:
                warnings.add(
                    f"Where-used traversal was limited to {MAX_WHERE_USED_PATHS} assembly paths"
                )
                return
            if parent_revision.id in ancestors:
                warnings.add("Stored assembly BOM contains a cycle; cyclic paths were omitted")
                continue
            segment = WhereUsedPathSegmentResponse(
                occurrence_id=line.id,
                occurrence_key=line.occurrence_key,
                quantity=line.quantity,
                parent_item_id=parent_part.id,
                parent_revision_id=parent_revision.id,
                child_item_id=child_revision.part_id,
                child_revision_id=child_revision.id,
            )
            next_path = [segment, *path]
            next_quantity = total_quantity * line.quantity
            if include(parent_revision):
                items.append(
                    WhereUsedItemResponse(
                        occurrence_id=line.id,
                        occurrence_key="/".join(row.occurrence_key for row in next_path),
                        parent_part=PartResponse.model_validate(parent_part),
                        parent_revision=RevisionResponse.model_validate(parent_revision),
                        direct=len(next_path) == 1,
                        depth=len(next_path),
                        total_quantity=next_quantity,
                        path=next_path,
                        paths=[next_path],
                    )
                )
            visit(
                parents,
                include,
                parent_revision,
                next_path,
                next_quantity,
                remaining_depth - 1,
                ancestors | {parent_revision.id},
            )

    @cache
    def latest_parents(child_id: uuid.UUID) -> list[ParentLine]:
        return _direct_parent_lines(db, child_id, principal, current_only=scope == "current")

    if scope == "current":
        for revision in revisions:
            visit(latest_parents, lambda _: True, revision, [], 1, depth, frozenset({revision.id}))
    else:
        revision_keys = [str(revision.id) for revision in revisions]
        for baseline in db.scalars(
            select(RevisionRelease)
            .join(Revision, Revision.id == RevisionRelease.revision_id)
            .where(
                Revision.lifecycle_state == "RELEASED",
                RevisionRelease.evidence_json["revisions"].has_any(array(revision_keys)),
            )
            .order_by(RevisionRelease.revision_id)
        ):
            root_id = baseline.revision_id
            parents = _released_parent_lines(db, baseline, principal)
            for revision in revisions:
                if revision.id == root_id or revision.id not in parents:
                    continue
                visit(
                    lambda child, parents=parents: parents.get(child, []),
                    lambda parent, root_id=root_id: parent.id == root_id,
                    revision, [], 1, depth, frozenset({revision.id}),
                )
            if len(items) >= MAX_WHERE_USED_PATHS:
                break

        legacy_root_ids = set(db.scalars(
            select(Revision.id)
            .join(Part, Part.id == Revision.part_id)
            .outerjoin(RevisionRelease, RevisionRelease.revision_id == Revision.id)
            .where(
                Part.part_type == "ASSEMBLY",
                Revision.lifecycle_state == "RELEASED",
                RevisionRelease.revision_id.is_(None),
            )
        ))
        if legacy_root_ids and len(items) < MAX_WHERE_USED_PATHS:
            count = len(items)
            for revision in revisions:
                visit(
                    latest_parents, lambda parent: parent.id in legacy_root_ids,
                    revision, [], 1, depth, frozenset({revision.id}),
                )
            if len(items) > count:
                warnings.add("Released assemblies without baselines use their latest stored BOM")
    grouped_items: dict[uuid.UUID, WhereUsedItemResponse] = {}
    for item in items:
        key = item.parent_revision.id
        existing = grouped_items.get(key)
        if existing is None:
            grouped_items[key] = item
            continue
        existing.total_quantity += item.total_quantity
        existing.occurrence_count += item.occurrence_count
        existing.paths.extend(item.paths or [item.path])
        if item.depth < existing.depth:
            existing.direct = item.direct
            existing.depth = item.depth
            existing.occurrence_id = item.occurrence_id
            existing.occurrence_key = item.occurrence_key
            existing.path = item.path
    items = list(grouped_items.values())
    items.sort(
        key=lambda item: (
            item.parent_part.part_number,
            item.parent_revision.revision_code,
            item.depth,
            item.occurrence_key,
        )
    )
    return items, sorted(warnings)


@router.get("/revisions/{revision_id}/where-used", response_model=WhereUsedResponse)
def where_used(
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    depth: Annotated[int, Query(ge=1, le=20)] = 20,
    scope: WhereUsedScope = "current",
) -> WhereUsedResponse:
    revision = db.get(Revision, revision_id)
    if revision is None or not can_read_revision(db, revision, principal):
        raise HTTPException(status_code=404, detail="Revision not found")
    items, warnings = find_where_used(db, principal, [revision], depth, scope)
    return WhereUsedResponse(revision_id=revision_id, items=items, warnings=warnings)


def canonical_occurrence(
    db: Session, principal: Principal, value: BomOccurrenceResponse
) -> ItemBomOccurrenceResponse:
    return ItemBomOccurrenceResponse(
        id=value.id,
        occurrence_key=value.occurrence_key,
        source_reference=value.source_reference,
        reference_designator=value.reference_designator,
        quantity=value.quantity,
        transform=value.transform,
        is_suppressed=value.is_suppressed,
        is_visible=value.is_visible,
        properties=value.properties,
        child_item=item_response(value.child_part),
        child_revision=ItemRevisionResponse(
            **value.child_revision.model_dump(exclude={"part_id"}),
            item_id=value.child_revision.part_id,
            checkout_status=revision_checkout_status(db, value.child_revision.id, principal),
        ),
        children=[canonical_occurrence(db, principal, child) for child in value.children],
    )


@router.get("/items/{item_id}/revisions/{revision_id}/bom", response_model=ItemBomResponse)
def read_item_bom(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    depth: Annotated[int, Query(ge=1, le=20)] = 20,
    snapshot_id: uuid.UUID | None = None,
    release_root_id: uuid.UUID | None = None,
) -> ItemBomResponse:
    revision = db.get(Revision, revision_id)
    if revision is None or revision.part_id != item_id:
        raise HTTPException(status_code=404, detail="Item revision not found")
    legacy = read_bom(
        revision_id, db, principal, depth, "engineering", snapshot_id, release_root_id
    )
    return ItemBomResponse(
        release_root_id=legacy.release_root_id,
        assembly_item=item_response(legacy.assembly_part),
        assembly_revision=item_revision_response(
            revision, revision_checkout_status(db, revision.id, principal)
        ),
        occurrences=[canonical_occurrence(db, principal, row) for row in legacy.occurrences],
    )


@router.get(
    "/items/{item_id}/revisions/{revision_id}/where-used",
    response_model=ItemWhereUsedResponse,
)
def item_where_used(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    depth: Annotated[int, Query(ge=1, le=20)] = 20,
    scope: WhereUsedScope = "current",
) -> ItemWhereUsedResponse:
    revision = db.get(Revision, revision_id)
    if revision is None or revision.part_id != item_id:
        raise HTTPException(status_code=404, detail="Item revision not found")
    legacy = where_used(revision_id, db, principal, depth, scope)
    return ItemWhereUsedResponse(
        revision_id=revision_id,
        items=[
            ItemWhereUsedEntryResponse(
                occurrence_id=row.occurrence_id,
                occurrence_key=row.occurrence_key,
                parent_item=item_response(row.parent_part),
                parent_revision=ItemRevisionResponse(
                    **row.parent_revision.model_dump(exclude={"part_id"}),
                    item_id=row.parent_revision.part_id,
                ),
                direct=row.direct,
                depth=row.depth,
                total_quantity=row.total_quantity,
                path=row.path,
                occurrence_count=row.occurrence_count,
                paths=row.paths,
            )
            for row in legacy.items
        ],
        warnings=legacy.warnings,
    )
