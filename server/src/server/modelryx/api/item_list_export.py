"""The list of the Library as an Excel or CSV file. See docs/architecture/bom-export.md."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.api.table_download import FILE_RESPONSES, table_response
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.engineering_search.models import EngineeringSearchItem, SearchRequest
from modelryx.engineering_search.service import execute_search
from modelryx.models import Item, Revision
from modelryx.services.cad_systems import cad_system_identity
from modelryx.services.part_data import classes_by_item, release_states
from modelryx.services.table_export import Cell, Column, ExportFormat, Table, words

router = APIRouter(prefix="/api/v1", tags=["item-list-export"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]

MAX_ITEMS = 10_000
_COLUMNS = (
    Column("Item number", 20),
    Column("Name", 32),
    Column("Type", 11),
    Column("Revision", 10),
    Column("State", 14),
    Column("CAD system", 20),
    Column("Item status", 12),
    Column("Class", 24),
    Column("Standard status", 14),
    Column("Material", 24),
    Column("Mass (kg)", 12),
    Column("Description", 40),
    Column("Last change (UTC)", 17),
)


class ItemListExportRequest(SearchRequest):
    """A search, of which the file has all results and not only a page."""

    format: ExportFormat = "xlsx"


def _rows(db: Session, items: list[EngineeringSearchItem]) -> list[list[Cell]]:
    item_ids = {item.item_id for item in items}
    revision_ids = {item.revision_id for item in items if item.revision_id}
    classes = classes_by_item(db, item_ids)
    states = release_states(db, db.scalars(select(Revision).where(Revision.id.in_(revision_ids))))
    updated = db.execute(select(Item.id, Item.updated_at).where(Item.id.in_(item_ids)))
    changed = {item_id: updated_at for item_id, updated_at in updated}
    rows: list[list[Cell]] = []
    for item in items:
        path, standard = classes.get(item.item_id, ([], None))
        # What the metadata of an assembly calls its material belongs to one of its parts.
        material = item.material if item.item_type != "ASSEMBLY" else None
        rows.append([
            item.item_number,
            item.name,
            words(item.item_type),
            item.revision_code,
            words(states[item.revision_id]) if item.revision_id else None,
            cad_system_identity(item.cad_system).label if item.cad_system else None,
            words(item.item_status) if item.item_status else None,
            path[-1].name if path else None,
            words(standard) if standard else None,
            (material or "").strip() or None,
            item.mass_kg,
            item.description,
            changed.get(item.item_id),
        ])
    return rows


def _text(value: Any) -> str:
    if isinstance(value, list) and not any(isinstance(entry, dict) for entry in value):
        return ", ".join("(blank)" if entry is None else str(entry) for entry in value)
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _label(field: str) -> str:
    return words(field).replace("Cad ", "CAD ")


def _search_text(request: SearchRequest) -> str:
    """What was searched and filtered, one per line."""
    parts = [f"Text: {' '.join(request.text.terms)}"] if request.text.terms else []
    if request.entity_type != "item":
        parts.append(f"Type: {request.entity_type}")
    filters = request.filters.model_dump(mode="json", exclude_none=True)
    # An empty list of these filters nothing, but no chosen value matches nothing.
    choices = {"item_types", "cad_systems", "item_statuses"}
    parts += [
        f"{_label(name)}: {_text(value) or 'none'}"
        for name, value in filters.items()
        if value != [] or name in choices
    ]
    rest = request.model_dump(mode="json", include={"relationships", "similarity"})
    parts += [f"{_label(name)}: {_text(value)}" for name, value in rest.items() if value]
    return "\n".join(parts) or "none, all items"


def _order_text(request: SearchRequest) -> str:
    sort = request.sort[0]
    if sort.field == "relevance" and not (request.text.terms or request.similarity):
        # All are equally relevant, and then the number decides.
        return "Item number, ascending"
    return f"{_label(sort.field)}, {'descending' if sort.direction == 'desc' else 'ascending'}"


@router.post("/search/export", response_class=Response, responses=FILE_RESPONSES)
def export_item_list(
    payload: ItemListExportRequest, request: Request, db: Db, principal: Actor
) -> Response:
    search = payload.model_copy(
        update={"limit": MAX_ITEMS, "offset": 0, "include_facets": False}
    )
    found = execute_search(db, principal, search)
    if found.total > MAX_ITEMS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"This list has {found.total:,} items, and a file can have {MAX_ITEMS:,}. "
                "Filter it more."
            ),
        )
    user = user_for_principal(db, principal)
    now = datetime.now(UTC)
    table = Table(
        name="Library",
        columns=_COLUMNS,
        rows=_rows(db, found.results),
        about=[
            ("Contents", "Items of the Library"),
            ("Search and filters", _search_text(payload)),
            ("Order", _order_text(payload)),
            ("Items", len(found.results)),
            ("Items without a known mass", sum(row.mass_kg is None for row in found.results)),
            ("Exported by", user.display_name),
            ("Exported at (UTC)", now.strftime("%Y-%m-%d %H:%M")),
        ],
    )
    response = table_response(table, payload.format, f"Library_{now:%Y-%m-%d}")
    record_audit(
        db,
        actor_id=user.id,
        action="item_list.export",
        entity_type="item_list",
        entity_id=None,
        request_id=request.state.request_id,
        details={"format": payload.format, "lines": len(found.results)},
    )
    db.commit()
    return response
