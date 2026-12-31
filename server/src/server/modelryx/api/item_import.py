"""Import of items and their properties from an Excel or CSV list.

See docs/architecture/item-import.md.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.parts import require_engineer
from modelryx.api.table_upload import file_content
from modelryx.core.access import require_member_project
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.db import get_db
from modelryx.services.classification import ClassTree
from modelryx.services.item_import import (
    MAX_IMPORT_ROWS,
    ItemImportError,
    attribute_choices,
    import_items,
    suggest_item_columns,
)
from modelryx.services.standard_part_import import MAX_DESCRIPTION
from modelryx.services.table_import import MAX_COLUMNS, TableError, read_table

router = APIRouter(prefix="/api/v1", tags=["item-import"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
# Strict, so that a yes/no cell does not become the number 1.
CellValue = (
    StrictBool
    | StrictInt
    | StrictFloat
    | Annotated[StrictStr, Field(max_length=MAX_DESCRIPTION)]
    | None
)


class ItemImportColumn(BaseModel):
    title: str
    examples: list[str]


class ItemImportAttribute(BaseModel):
    key: str
    label: str
    unit: str | None


class ItemImportFile(BaseModel):
    columns: list[ItemImportColumn]
    rows: list[list[CellValue]]
    lines: list[int]
    # The column number for each target whose title was recognized.
    suggested: dict[str, int]
    # The properties that classes have, and that a column can be imported as.
    attributes: list[ItemImportAttribute]


class ItemImportRequest(BaseModel):
    # "item_number", "name", "description", "category", "item_type", "class" or
    # "attribute:<key>" -> column number.
    columns: dict[str, Annotated[int, Field(ge=0, lt=MAX_COLUMNS)]] = Field(
        min_length=1, max_length=MAX_COLUMNS
    )
    rows: list[Annotated[list[CellValue], Field(max_length=MAX_COLUMNS)]] = Field(
        min_length=1, max_length=MAX_IMPORT_ROWS
    )
    lines: list[int] = Field(max_length=MAX_IMPORT_ROWS)
    # For items without a class in the file and in Modelryx.
    class_id: uuid.UUID | None = None
    # Restricts the new items to a project. None makes them General.
    project_id: uuid.UUID | None = None
    # Also change items that exist. Empty cells change nothing.
    update_existing: bool = False
    # False only checks the rows.
    create: bool = False

    @model_validator(mode="after")
    def one_line_number_per_row(self) -> ItemImportRequest:
        if len(self.lines) != len(self.rows):
            raise ValueError("lines must have one number for each row")
        return self


class ItemImportChange(BaseModel):
    label: str
    before: Any
    after: Any


class ItemImportRow(BaseModel):
    line: int
    result: Literal["new", "update", "unchanged", "error"]
    message: str
    item_id: uuid.UUID | None
    item_number: str | None
    name: str | None
    item_type: str | None
    class_name: str | None
    changes: list[ItemImportChange]


class ItemImportResponse(BaseModel):
    created: bool
    new: int
    updated: int
    unchanged: int
    errors: int
    rows: list[ItemImportRow]


@router.post("/items/import/read", response_model=ItemImportFile)
def read_item_list(
    filename: Annotated[str, Query(min_length=1, max_length=255)],
    content: Annotated[bytes, Depends(file_content)],
    db: Db,
    principal: Actor,
) -> ItemImportFile:
    """Read an Excel or CSV file, sent as the request body, and suggest what its columns are.

    Stores nothing."""
    require_engineer(principal)
    try:
        table = read_table(content, filename, max_rows=MAX_IMPORT_ROWS, max_text=MAX_DESCRIPTION)
    except TableError as exc:
        raise HTTPException(422, str(exc)) from None
    tree = ClassTree.load(db)
    return ItemImportFile(
        columns=[
            ItemImportColumn(
                title=title,
                examples=list(
                    dict.fromkeys(
                        str(row[index])[:100] for row in table.rows if row[index] is not None
                    )
                )[:3],
            )
            for index, title in enumerate(table.columns)
        ],
        rows=table.rows,
        lines=table.lines,
        suggested=suggest_item_columns(table.columns, tree),
        attributes=[
            ItemImportAttribute(key=row.key, label=row.label, unit=row.unit)
            for row in attribute_choices(tree)
        ],
    )


@router.post("/items/import", response_model=ItemImportResponse)
def import_item_list(
    payload: ItemImportRequest, request: Request, db: Db, principal: Actor
) -> ItemImportResponse:
    """Check the rows of a list and, with ``create``, add and change the items.

    Rows with a problem are left out; the others are saved together or not at all."""
    require_engineer(principal)
    user = user_for_principal(db, principal)
    project = require_member_project(db, payload.project_id, principal)
    tree = ClassTree.load(db)
    if payload.class_id is not None:
        if payload.class_id not in tree.classes:
            raise HTTPException(422, "Class not found")
        if not tree.effectively_active(payload.class_id):
            raise HTTPException(422, "This class is retired; pick an active class")
    try:
        rows = import_items(
            db,
            principal,
            user.id,
            tree=tree,
            columns=payload.columns,
            rows=payload.rows,
            lines=payload.lines,
            default_class=payload.class_id,
            project=project,
            update=payload.update_existing,
            create=payload.create,
            request_id=request.state.request_id,
        )
        count = {
            result: sum(row.result == result for row in rows)
            for result in ("new", "update", "unchanged", "error")
        }
        if payload.create and (count["new"] or count["update"]):
            record_audit(
                db,
                actor_id=user.id,
                action="item_list.import",
                entity_type="item_list",
                entity_id=None,
                request_id=request.state.request_id,
                details={
                    "created": count["new"],
                    "updated": count["update"],
                    "errors": count["error"],
                    "project": project.key if project else None,
                },
            )
            db.commit()
    except ItemImportError as exc:
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "Someone else changed these items at the same time; check the list again"
        ) from None
    except RuntimeError as exc:
        # The numbering template has no free number.
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return ItemImportResponse(
        created=payload.create,
        new=count["new"],
        updated=count["update"],
        unchanged=count["unchanged"],
        errors=count["error"],
        rows=[ItemImportRow.model_validate(row, from_attributes=True) for row in rows],
    )
