"""Part classification: class tree and attributes (administrators), item classes (designers).

Reviewers or administrators decide the standard status, because it puts a part in the
standard component library. Once a part has a standard status, only they may change its
class or attribute values.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.core.access import can_read_revision, can_see_unreleased, is_library_entry
from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.roles import ADMINISTER, AUTHOR, REVIEW
from modelryx.models import (
    Item,
    ItemCadName,
    ItemClassification,
    PartClass,
    PartClassAttribute,
    Revision,
)
from modelryx.services.ai import AiGateway
from modelryx.services.classification import (
    RECOMMENDED_STATUSES,
    ClassificationError,
    ClassTree,
    attribute_usage,
    item_counts,
    missing_required,
    normalize_allowed_values,
    normalize_values,
    values_in_use,
)
from modelryx.services.classification_starter import STARTER_TREE, load_starter_tree
from modelryx.services.classification_suggest import (
    Suggestion,
    classified_neighbours,
    suggest_classification,
    unclassified_items,
)
from modelryx.services.standard_library import (
    AttributeFilter,
    LibraryQuery,
    search_library,
)
from modelryx.services.standard_part_import import import_parts, suggest_columns
from modelryx.services.table_import import (
    MAX_BYTES,
    MAX_COLUMNS,
    MAX_ROWS,
    TableError,
    read_table,
)

router = APIRouter(prefix="/api/v1", tags=["classification"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]
DataType = Literal["TEXT", "NUMBER", "INTEGER", "BOOLEAN", "ENUM"]
StandardStatus = Literal["PREFERRED", "APPROVED", "RESTRICTED", "OBSOLETE"]
CODE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,63}$")
KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# Strict, so that a yes/no cell does not become the number 1.
CellValue = (
    StrictBool | StrictInt | StrictFloat | Annotated[StrictStr, Field(max_length=2000)] | None
)


class AttributeResponse(BaseModel):
    id: uuid.UUID
    class_id: uuid.UUID
    key: str
    label: str
    data_type: DataType
    unit: str | None
    allowed_values: list[str]
    required: bool
    sort_order: int


class ClassRef(BaseModel):
    id: uuid.UUID
    code: str
    name: str


class ClassResponse(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    description: str | None
    parent_id: uuid.UUID | None
    path: list[ClassRef]
    is_active: bool
    effectively_active: bool
    sort_order: int
    item_count: int
    attributes: list[AttributeResponse]
    inherited_attributes: list[AttributeResponse]


class ClassCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    parent_id: uuid.UUID | None = None
    sort_order: int = Field(default=0, ge=0, le=100000)

    @field_validator("code")
    @classmethod
    def code_format(cls, value: str) -> str:
        value = value.strip().upper()
        if not CODE.match(value):
            raise ValueError(
                "use letters, digits, '.', '_' or '-', starting with a letter or digit"
            )
        return value

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        if not (value := " ".join(value.split())):
            raise ValueError("must not be blank")
        return value


class ClassUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100000)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str | None) -> str:
        if value is None or not (value := " ".join(value.split())):
            raise ValueError("must not be blank")
        return value


class AttributeCreate(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    data_type: DataType
    unit: str | None = Field(default=None, max_length=32)
    allowed_values: list[str] = Field(default_factory=list, max_length=200)
    required: bool = False
    sort_order: int = Field(default=0, ge=0, le=100000)

    @field_validator("key")
    @classmethod
    def key_format(cls, value: str) -> str:
        value = value.strip().lower()
        if not KEY.match(value):
            raise ValueError("use lowercase letters, digits and '_', starting with a letter")
        return value


class AttributeUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    data_type: DataType | None = None
    unit: str | None = Field(default=None, max_length=32)
    allowed_values: list[str] | None = Field(default=None, max_length=200)
    required: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=100000)


class CadName(BaseModel):
    cad_system: str
    name: str


class ItemClassificationResponse(BaseModel):
    item_id: uuid.UUID
    class_id: uuid.UUID | None = None
    class_path: list[ClassRef] = Field(default_factory=list)
    attributes: list[AttributeResponse] = Field(default_factory=list)
    attribute_values: dict = Field(default_factory=dict)
    missing_required: list[str] = Field(default_factory=list)
    standard_status: StandardStatus | None = None
    updated_at: datetime | None = None
    cad_names: list[CadName] = Field(default_factory=list)
    can_edit: bool = False
    can_set_status: bool = False


class ItemClassificationUpdate(BaseModel):
    class_id: uuid.UUID
    attribute_values: dict = Field(default_factory=dict)
    standard_status: StandardStatus | None = None
    # Set when the values come from an accepted suggestion; recorded in the audit log.
    accepted_suggestion: Literal["rules", "model"] | None = None


def _attribute(row: PartClassAttribute) -> AttributeResponse:
    return AttributeResponse.model_validate(row, from_attributes=True)


def _ref(row: PartClass) -> ClassRef:
    return ClassRef(id=row.id, code=row.code, name=row.name)


def _class(tree: ClassTree, row: PartClass, counts: dict[uuid.UUID, int]) -> ClassResponse:
    path = tree.path(row.id)
    inherited = [a for ancestor in path[:-1] for a in tree.attributes.get(ancestor.id, [])]
    return ClassResponse(
        id=row.id,
        code=row.code,
        name=row.name,
        description=row.description,
        parent_id=row.parent_id,
        path=[_ref(entry) for entry in path],
        is_active=row.is_active,
        effectively_active=tree.effectively_active(row.id),
        sort_order=row.sort_order,
        item_count=counts.get(row.id, 0),
        attributes=[_attribute(a) for a in tree.attributes.get(row.id, [])],
        inherited_attributes=[_attribute(a) for a in inherited],
    )


def _audit(db, request, user, action, entity_type, entity_id, details):
    record_audit(
        db,
        actor_id=user.id,
        action=f"classification.{action}",
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=getattr(request.state, "request_id", str(uuid.uuid4())),
        details=details,
    )


def _governs(principal: Principal) -> bool:
    return principal.can(REVIEW) or principal.can(ADMINISTER)


def _class_or_404(db: Session, class_id: uuid.UUID, lock: bool = False) -> PartClass:
    query = select(PartClass).where(PartClass.id == class_id)
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, "Class not found")
    return row


def _sorted(tree: ClassTree) -> list[PartClass]:
    """Depth-first, siblings by sort order then name, so a flat list reads as the tree."""
    ordered: list[PartClass] = []

    def visit(parent_id):
        for child in sorted(tree.children(parent_id), key=lambda c: (c.sort_order, c.name)):
            ordered.append(child)
            visit(child.id)

    visit(None)
    return ordered


@router.get("/classification/classes", response_model=list[ClassResponse])
def list_classes(db: Db, principal: Actor) -> list[ClassResponse]:
    tree = ClassTree.load(db)
    counts = item_counts(db)
    return [_class(tree, row, counts) for row in _sorted(tree)]


class StarterTreeResponse(BaseModel):
    created_classes: list[str]
    kept_classes: list[str]
    created_attributes: int
    skipped_attributes: list[str]
    classes: int


@router.post("/classification/starter-tree", response_model=StarterTreeResponse)
def load_classification_starter_tree(
    request: Request, db: Db, principal: Actor
) -> StarterTreeResponse:
    """Add the ISO/DIN starter classes that are missing; existing classes are kept as they are."""
    require_admin(principal)
    user = user_for_principal(db, principal)
    try:
        result = load_starter_tree(db, user.id)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "The class tree changed meanwhile; try again") from None
    if result.created_classes:
        _audit(
            db,
            request,
            user,
            "starter_tree.loaded",
            "part_class",
            None,
            {
                "created_classes": result.created_classes,
                "created_attributes": result.created_attributes,
                "skipped_attributes": result.skipped_attributes,
            },
        )
    db.commit()
    return StarterTreeResponse(
        created_classes=result.created_classes,
        kept_classes=result.kept_classes,
        created_attributes=result.created_attributes,
        skipped_attributes=result.skipped_attributes,
        classes=len(STARTER_TREE),
    )


@router.get("/classification/classes/{class_id}", response_model=ClassResponse)
def read_class(class_id: uuid.UUID, db: Db, principal: Actor) -> ClassResponse:
    tree = ClassTree.load(db)
    if class_id not in tree.classes:
        raise HTTPException(404, "Class not found")
    return _class(tree, tree.classes[class_id], item_counts(db))


@router.post("/classification/classes", response_model=ClassResponse, status_code=201)
def create_class(payload: ClassCreate, request: Request, db: Db, principal: Actor):
    require_admin(principal)
    user = user_for_principal(db, principal)
    if payload.parent_id is not None:
        _class_or_404(db, payload.parent_id, lock=True)
    if db.scalar(select(PartClass.id).where(PartClass.code == payload.code)):
        raise HTTPException(409, f'A class with code "{payload.code}" already exists')
    row = PartClass(
        code=payload.code,
        name=payload.name,
        description=(payload.description or "").strip() or None,
        parent_id=payload.parent_id,
        sort_order=payload.sort_order,
        created_by=user.id,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f'A class with code "{payload.code}" already exists') from None
    _audit(
        db,
        request,
        user,
        "class.created",
        "part_class",
        row.id,
        {
            "code": row.code,
            "name": row.name,
            "parent_id": str(row.parent_id) if row.parent_id else None,
        },
    )
    db.commit()
    tree = ClassTree.load(db)
    return _class(tree, tree.classes[row.id], item_counts(db))


@router.patch("/classification/classes/{class_id}", response_model=ClassResponse)
def update_class(
    class_id: uuid.UUID, payload: ClassUpdate, request: Request, db: Db, principal: Actor
):
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = _class_or_404(db, class_id, lock=True)
    changes = payload.model_dump(exclude_unset=True)
    if "description" in changes:
        changes["description"] = (changes["description"] or "").strip() or None
    for name in ("name", "is_active", "sort_order"):
        if name in changes and changes[name] is None:
            raise HTTPException(422, f"{name} must not be null")
    changed = {
        name: {"before": getattr(row, name), "after": value}
        for name, value in changes.items()
        if getattr(row, name) != value
    }
    for name, value in changes.items():
        setattr(row, name, value)
    if changed:
        _audit(db, request, user, "class.updated", "part_class", row.id, {"changes": changed})
    db.commit()
    tree = ClassTree.load(db)
    return _class(tree, tree.classes[row.id], item_counts(db))


@router.delete("/classification/classes/{class_id}", status_code=204)
def delete_class(class_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> None:
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = _class_or_404(db, class_id, lock=True)
    if db.scalar(select(PartClass.id).where(PartClass.parent_id == row.id).limit(1)):
        raise HTTPException(409, "Delete or move its subclasses first, or retire the class")
    if db.scalar(
        select(ItemClassification.item_id).where(ItemClassification.class_id == row.id).limit(1)
    ):
        raise HTTPException(409, "Items use this class; retire it instead")
    _audit(db, request, user, "class.deleted", "part_class", row.id, {"code": row.code})
    db.delete(row)
    db.commit()


@router.post(
    "/classification/classes/{class_id}/attributes",
    response_model=AttributeResponse,
    status_code=201,
)
def create_attribute(
    class_id: uuid.UUID, payload: AttributeCreate, request: Request, db: Db, principal: Actor
):
    require_admin(principal)
    user = user_for_principal(db, principal)
    _class_or_404(db, class_id, lock=True)
    tree = ClassTree.load(db)
    if payload.key in tree.keys_on_path_and_below(class_id):
        raise HTTPException(
            409, f'"{payload.key}" is already an attribute of this class, a parent or a subclass'
        )
    try:
        allowed = normalize_allowed_values(payload.data_type, payload.allowed_values)
    except ClassificationError as exc:
        raise HTTPException(422, str(exc)) from None
    unit = (payload.unit or "").strip() or None
    if unit and payload.data_type not in ("NUMBER", "INTEGER"):
        raise HTTPException(422, "Only number attributes have a unit")
    row = PartClassAttribute(
        class_id=class_id,
        key=payload.key,
        label=" ".join(payload.label.split()),
        data_type=payload.data_type,
        unit=unit,
        allowed_values=allowed,
        required=payload.required,
        sort_order=payload.sort_order,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f'"{payload.key}" is already an attribute of this class') from None
    _audit(
        db,
        request,
        user,
        "attribute.created",
        "part_class_attribute",
        row.id,
        {"class_id": str(class_id), "key": row.key, "data_type": row.data_type},
    )
    db.commit()
    return _attribute(row)


def _attribute_or_404(db: Session, attribute_id: uuid.UUID) -> PartClassAttribute:
    row = db.scalar(
        select(PartClassAttribute).where(PartClassAttribute.id == attribute_id).with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Attribute not found")
    return row


@router.patch("/classification/attributes/{attribute_id}", response_model=AttributeResponse)
def update_attribute(
    attribute_id: uuid.UUID, payload: AttributeUpdate, request: Request, db: Db, principal: Actor
):
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = _attribute_or_404(db, attribute_id)
    tree = ClassTree.load(db)
    changes = payload.model_dump(exclude_unset=True)
    for name in ("label", "data_type", "required", "sort_order"):
        if name in changes and changes[name] is None:
            raise HTTPException(422, f"{name} must not be null")
    data_type = changes.get("data_type", row.data_type)
    if data_type != row.data_type and attribute_usage(db, tree, row):
        raise HTTPException(409, "Items have values for this attribute; its type can't change")
    if "allowed_values" in changes or data_type != row.data_type:
        try:
            allowed = normalize_allowed_values(
                data_type,
                changes.get("allowed_values", row.allowed_values if data_type == "ENUM" else []),
            )
        except ClassificationError as exc:
            raise HTTPException(422, str(exc)) from None
        if data_type == "ENUM" and row.data_type == "ENUM":
            dropped = values_in_use(db, tree, row) - set(allowed)
            if dropped:
                raise HTTPException(
                    409,
                    "Items still use " + ", ".join(sorted(dropped)) + "; keep those values",
                )
        changes["allowed_values"] = allowed
    if "unit" in changes:
        changes["unit"] = (changes["unit"] or "").strip() or None
    unit = changes.get("unit", row.unit)
    if unit and data_type not in ("NUMBER", "INTEGER"):
        if "unit" in changes:
            raise HTTPException(422, "Only number attributes have a unit")
        changes["unit"] = None
    if "label" in changes:
        changes["label"] = " ".join(changes["label"].split())
        if not changes["label"]:
            raise HTTPException(422, "label must not be blank")
    changed = {
        name: {"before": getattr(row, name), "after": value}
        for name, value in changes.items()
        if getattr(row, name) != value
    }
    for name, value in changes.items():
        setattr(row, name, value)
    if changed:
        _audit(
            db,
            request,
            user,
            "attribute.updated",
            "part_class_attribute",
            row.id,
            {"key": row.key, "changes": changed},
        )
    db.commit()
    return _attribute(row)


@router.delete("/classification/attributes/{attribute_id}", status_code=204)
def delete_attribute(attribute_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> None:
    require_admin(principal)
    user = user_for_principal(db, principal)
    row = _attribute_or_404(db, attribute_id)
    used = attribute_usage(db, ClassTree.load(db), row)
    if used:
        raise HTTPException(409, f"{used} item(s) have a value for this attribute")
    _audit(
        db,
        request,
        user,
        "attribute.deleted",
        "part_class_attribute",
        row.id,
        {"class_id": str(row.class_id), "key": row.key},
    )
    db.delete(row)
    db.commit()


def _readable_item(db: Session, item_id: uuid.UUID, principal: Principal) -> Item:
    """The item as GET /items/{id} would show it, else 404."""
    from modelryx.api.items import get_item_or_404

    item = get_item_or_404(db, item_id, principal)
    if item.status == "ARCHIVED" and not principal.can(ADMINISTER):
        raise HTTPException(404, "Item not found")
    revision = db.get(Revision, item.current_revision_id) if item.current_revision_id else None
    if revision is None or not can_read_revision(db, revision, principal, item):
        if not can_see_unreleased(db, item, principal) and not is_library_entry(db, item):
            raise HTTPException(404, "Item not found")
    return item


def _item_classification(
    db: Session, tree: ClassTree, item: Item, row: ItemClassification | None, principal
) -> ItemClassificationResponse:
    governs = _governs(principal)
    if row is None:
        return ItemClassificationResponse(
            item_id=item.id,
            can_edit=principal.can(AUTHOR),
            can_set_status=governs,
        )
    attributes = tree.effective_attributes(row.class_id)
    return ItemClassificationResponse(
        item_id=item.id,
        class_id=row.class_id,
        class_path=[_ref(entry) for entry in tree.path(row.class_id)],
        attributes=[_attribute(a) for a in attributes],
        attribute_values=row.attribute_values or {},
        missing_required=missing_required(attributes, row.attribute_values or {}),
        standard_status=row.standard_status,
        updated_at=row.updated_at,
        cad_names=[
            CadName(cad_system=name.cad_system, name=name.name)
            for name in db.scalars(
                select(ItemCadName)
                .where(ItemCadName.item_id == item.id)
                .order_by(ItemCadName.cad_system, ItemCadName.name)
            )
        ],
        can_edit=principal.can(AUTHOR) and (row.standard_status is None or governs),
        can_set_status=governs,
    )


@router.get("/items/{item_id}/classification", response_model=ItemClassificationResponse)
def read_item_classification(item_id: uuid.UUID, db: Db, principal: Actor):
    item = _readable_item(db, item_id, principal)
    row = db.get(ItemClassification, item.id)
    return _item_classification(db, ClassTree.load(db), item, row, principal)


@router.put("/items/{item_id}/classification", response_model=ItemClassificationResponse)
def set_item_classification(
    item_id: uuid.UUID,
    payload: ItemClassificationUpdate,
    request: Request,
    db: Db,
    principal: Actor,
):
    item = _readable_item(db, item_id, principal)
    user = user_for_principal(db, principal)
    tree = ClassTree.load(db)
    if payload.class_id not in tree.classes:
        raise HTTPException(422, "Class not found")
    attributes = tree.effective_attributes(payload.class_id)
    try:
        values = normalize_values(attributes, payload.attribute_values)
    except ClassificationError as exc:
        raise HTTPException(422, str(exc)) from None
    row = db.scalar(
        select(ItemClassification).where(ItemClassification.item_id == item.id).with_for_update()
    )
    before_status = row.standard_status if row else None
    status_value = (
        payload.standard_status if "standard_status" in payload.model_fields_set else before_status
    )
    class_changed = row is None or row.class_id != payload.class_id
    values_changed = row is None or (row.attribute_values or {}) != values
    status_changed = status_value != before_status
    if not (class_changed or values_changed or status_changed):
        return _item_classification(db, tree, item, row, principal)
    if class_changed or values_changed:
        if not principal.can(AUTHOR):
            raise HTTPException(403, "Designer role required to classify items")
        if before_status is not None and not _governs(principal):
            raise HTTPException(
                403, "This is a standard part; a reviewer or administrator must change it"
            )
    if status_changed and not _governs(principal):
        raise HTTPException(403, "Reviewer or administrator role required to set standard status")
    if class_changed and not tree.effectively_active(payload.class_id):
        raise HTTPException(422, "This class is retired; pick an active class")
    missing = missing_required(attributes, values)
    if status_value in RECOMMENDED_STATUSES and missing:
        labels = {a.key: a.label for a in attributes}
        raise HTTPException(
            422,
            f"{status_value.title()} parts need every required attribute: "
            + ", ".join(labels[key] for key in missing),
        )
    before = (
        {
            "class_id": str(row.class_id),
            "attribute_values": row.attribute_values,
            "standard_status": row.standard_status,
        }
        if row
        else None
    )
    now = datetime.now(UTC)
    if row is None:
        row = ItemClassification(item_id=item.id, created_at=now)
        db.add(row)
    row.class_id = payload.class_id
    row.attribute_values = values
    row.standard_status = status_value
    row.assigned_by = user.id
    row.updated_at = now
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "Someone else classified this item; reload and try again"
        ) from None
    _audit(
        db,
        request,
        user,
        "item.updated",
        "item",
        item.id,
        {
            "before": before,
            "after": {
                "class_id": str(row.class_id),
                "attribute_values": values,
                "standard_status": status_value,
            },
            "accepted_suggestion": payload.accepted_suggestion,
        },
    )
    db.commit()
    return _item_classification(db, tree, item, row, principal)


@router.delete("/items/{item_id}/classification", status_code=status.HTTP_204_NO_CONTENT)
def remove_item_classification(
    item_id: uuid.UUID, request: Request, db: Db, principal: Actor
) -> None:
    item = _readable_item(db, item_id, principal)
    if not principal.can(AUTHOR):
        raise HTTPException(403, "Designer role required to classify items")
    user = user_for_principal(db, principal)
    row = db.scalar(
        select(ItemClassification).where(ItemClassification.item_id == item.id).with_for_update()
    )
    if row is None:
        return
    if row.standard_status is not None and not _governs(principal):
        raise HTTPException(
            403, "This is a standard part; a reviewer or administrator must change it"
        )
    if is_library_entry(db, item):
        # Without its class, only the person who imported it could still find it.
        raise HTTPException(
            409,
            "This part has no CAD file yet, so its class is needed to find it. "
            "Change the class instead, or ask an administrator to archive the item",
        )
    _audit(
        db,
        request,
        user,
        "item.removed",
        "item",
        item.id,
        {
            "before": {
                "class_id": str(row.class_id),
                "attribute_values": row.attribute_values,
                "standard_status": row.standard_status,
            }
        },
    )
    db.delete(row)
    db.commit()


class LibraryFilter(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    equals: str | float | bool | None = None
    one_of: list[str] = Field(default_factory=list, max_length=50)
    min: float | None = None
    max: float | None = None
    contains: str | None = Field(default=None, max_length=200)


class LibrarySearch(BaseModel):
    class_id: uuid.UUID | None = None
    filters: list[LibraryFilter] = Field(default_factory=list, max_length=20)
    standard_statuses: list[StandardStatus] | None = None
    standard_only: bool = True
    text: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=10000)


class LibraryItem(BaseModel):
    item_id: uuid.UUID
    item_number: str
    name: str
    description: str | None
    revision_id: uuid.UUID | None
    revision_code: str | None
    class_id: uuid.UUID
    class_path: list[ClassRef]
    standard_status: StandardStatus | None
    attribute_values: dict


class LibraryResponse(BaseModel):
    items: list[LibraryItem]
    total: int
    attributes: list[AttributeResponse]
    facets: dict[str, dict]
    applied: list[str]


def library_query(payload: LibrarySearch) -> LibraryQuery:
    return LibraryQuery(
        class_id=payload.class_id,
        filters=[AttributeFilter(**rule.model_dump()) for rule in payload.filters],
        standard_statuses=payload.standard_statuses,
        standard_only=payload.standard_only,
        text=payload.text,
        limit=payload.limit,
        offset=payload.offset,
    )


def library_item(tree: ClassTree, hit) -> LibraryItem:
    return LibraryItem(
        item_id=hit.item.id,
        item_number=hit.item.part_number,
        name=hit.item.name,
        description=hit.item.description,
        revision_id=hit.revision.id if hit.revision else None,
        revision_code=hit.revision.revision_code if hit.revision else None,
        class_id=hit.classification.class_id,
        class_path=[_ref(entry) for entry in tree.path(hit.classification.class_id)],
        standard_status=hit.classification.standard_status,
        attribute_values=hit.classification.attribute_values or {},
    )


@router.post("/classification/library/search", response_model=LibraryResponse)
def search_standard_library(payload: LibrarySearch, db: Db, principal: Actor) -> LibraryResponse:
    """Classified parts by class (with subclasses), attribute values and standard status."""
    try:
        result = search_library(db, principal, library_query(payload))
    except ClassificationError as exc:
        raise HTTPException(422, str(exc)) from None
    return LibraryResponse(
        items=[library_item(result.tree, hit) for hit in result.hits],
        total=result.total,
        attributes=[_attribute(attribute) for attribute in result.attributes],
        facets=result.facets,
        applied=result.applied,
    )


class ValueSuggestionResponse(BaseModel):
    key: str
    label: str
    value: str | float | int | bool
    source: str


class ClassCandidateResponse(BaseModel):
    class_id: uuid.UUID
    class_path: list[ClassRef]
    score: float
    reasons: list[str]


class SuggestionResponse(BaseModel):
    item_id: uuid.UUID
    item_number: str
    name: str
    description: str | None
    class_id: uuid.UUID | None
    class_path: list[ClassRef]
    confidence: Literal["high", "medium", "low"] | None
    values: list[ValueSuggestionResponse]
    candidates: list[ClassCandidateResponse]
    method: Literal["rules", "model"]
    model_status: Literal["used", "not_configured", "disabled", "unavailable", "skipped"]
    reason: str


class SuggestRequest(BaseModel):
    use_model: bool = True


class SuggestionQueueResponse(BaseModel):
    items: list[SuggestionResponse]
    total: int


def _suggestion(tree: ClassTree, suggestion: Suggestion) -> SuggestionResponse:
    item = suggestion.item
    return SuggestionResponse(
        item_id=item.id,
        item_number=item.part_number,
        name=item.name,
        description=item.description,
        class_id=suggestion.class_id,
        class_path=[_ref(row) for row in tree.path(suggestion.class_id)]
        if suggestion.class_id
        else [],
        confidence=suggestion.confidence,
        values=[
            ValueSuggestionResponse(
                key=row.key, label=row.label, value=row.value, source=row.source
            )
            for row in suggestion.values
        ],
        candidates=[
            ClassCandidateResponse(
                class_id=row.part_class.id,
                class_path=[_ref(entry) for entry in tree.path(row.part_class.id)],
                score=row.score,
                reasons=row.reasons,
            )
            for row in suggestion.candidates
        ],
        method=suggestion.method,
        model_status=suggestion.model_status,
        reason=suggestion.reason,
    )


def _require_author(principal: Principal) -> None:
    if not principal.can(AUTHOR):
        raise HTTPException(403, "Designer role required to classify items")


@router.post("/items/{item_id}/classification/suggest", response_model=SuggestionResponse)
def suggest_item_classification(
    item_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
    payload: SuggestRequest | None = None,
) -> SuggestionResponse:
    """A proposed class and attribute values; nothing is stored until a designer accepts it."""
    item = _readable_item(db, item_id, principal)
    _require_author(principal)
    tree = ClassTree.load(db)
    use_model = payload.use_model if payload is not None else True
    suggestion = suggest_classification(
        db,
        principal,
        item,
        tree=tree,
        gateway=AiGateway(settings),
        model_enabled=use_model and settings.ai_classification_suggestions_enabled,
    )
    return _suggestion(tree, suggestion)


@router.get("/classification/suggestions", response_model=SuggestionQueueResponse)
def classification_review_queue(
    db: Db,
    principal: Actor,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
    text: Annotated[str | None, Query(max_length=200)] = None,
) -> SuggestionQueueResponse:
    """Unclassified items you can read, each with a rule-based suggestion (no model calls)."""
    _require_author(principal)
    tree = ClassTree.load(db)
    items, total = unclassified_items(db, principal, limit=limit, offset=offset, text=text)
    neighbours = classified_neighbours(db, principal) if items else []
    return SuggestionQueueResponse(
        items=[
            _suggestion(
                tree,
                suggest_classification(db, principal, item, tree=tree, neighbours=neighbours),
            )
            for item in items
        ],
        total=total,
    )


class ImportColumn(BaseModel):
    title: str
    examples: list[str]


class ImportFileResponse(BaseModel):
    columns: list[ImportColumn]
    rows: list[list[CellValue]]
    lines: list[int]
    # The column number for each target whose title was recognized.
    suggested: dict[str, int]


class ImportRequest(BaseModel):
    class_id: uuid.UUID
    # "item_number", "name", "description", "cad_name" or "attribute:<key>" -> column number.
    columns: dict[str, Annotated[int, Field(ge=0, lt=MAX_COLUMNS)]] = Field(max_length=MAX_COLUMNS)
    rows: list[Annotated[list[CellValue], Field(max_length=MAX_COLUMNS)]] = Field(
        min_length=1, max_length=MAX_ROWS
    )
    lines: list[int] = Field(max_length=MAX_ROWS)
    cad_system: str = Field(default="", max_length=100)
    # False only checks the rows.
    create: bool = False

    @model_validator(mode="after")
    def one_line_number_per_row(self) -> ImportRequest:
        if len(self.lines) != len(self.rows):
            raise ValueError("lines must have one number for each row")
        return self


class ImportRowResponse(BaseModel):
    line: int
    result: Literal["new", "exists", "error"]
    message: str
    item_id: uuid.UUID | None
    item_number: str | None
    name: str | None
    values: dict
    adds_cad_name: bool


class ImportResponse(BaseModel):
    created: bool
    new: int
    existing: int
    errors: int
    cad_names: int
    rows: list[ImportRowResponse]


async def _file_content(request: Request) -> bytes:
    """The request body, which is the file itself, without reading more than allowed."""
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > MAX_BYTES:
            raise HTTPException(413, f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return bytes(content)


def _import_class(tree: ClassTree, class_id: uuid.UUID) -> None:
    if class_id not in tree.classes:
        raise HTTPException(422, "Class not found")
    if not tree.effectively_active(class_id):
        raise HTTPException(422, "This class is retired; pick an active class")


@router.post("/classification/import/read", response_model=ImportFileResponse)
def read_import_file(
    class_id: uuid.UUID,
    filename: Annotated[str, Query(min_length=1, max_length=255)],
    content: Annotated[bytes, Depends(_file_content)],
    db: Db,
    principal: Actor,
) -> ImportFileResponse:
    """Read an Excel or CSV file, sent as the request body, and suggest what its columns are."""
    _require_author(principal)
    tree = ClassTree.load(db)
    _import_class(tree, class_id)
    try:
        table = read_table(content, filename)
    except TableError as exc:
        raise HTTPException(422, str(exc)) from None
    examples = [
        list(dict.fromkeys(str(row[index]) for row in table.rows if row[index] is not None))[:3]
        for index in range(len(table.columns))
    ]
    return ImportFileResponse(
        columns=[
            ImportColumn(title=title, examples=values)
            for title, values in zip(table.columns, examples, strict=True)
        ],
        rows=table.rows,
        lines=table.lines,
        suggested=suggest_columns(table.columns, tree.effective_attributes(class_id)),
    )


@router.post("/classification/import", response_model=ImportResponse)
def import_standard_parts(
    payload: ImportRequest, request: Request, db: Db, principal: Actor
) -> ImportResponse:
    """Check the rows of a parts list and, with ``create``, add them to the library.

    New parts have no standard status, so a reviewer still decides which to recommend. Rows
    with an error are left out; the others are added together or not at all."""
    _require_author(principal)
    tree = ClassTree.load(db)
    _import_class(tree, payload.class_id)
    user = user_for_principal(db, principal)
    cad_system = " ".join(payload.cad_system.split())
    try:
        rows = import_parts(
            db,
            principal,
            user.id,
            tree=tree,
            class_id=payload.class_id,
            columns=payload.columns,
            rows=payload.rows,
            lines=payload.lines,
            cad_system=cad_system,
            create=payload.create,
        )
        new = [row for row in rows if row.result == "new"]
        names = sum(row.adds_cad_name for row in rows)
        if payload.create and (new or names):
            for row in new:
                record_audit(
                    db,
                    actor_id=user.id,
                    action="item.created",
                    entity_type="item",
                    entity_id=row.item_id,
                    request_id=getattr(request.state, "request_id", str(uuid.uuid4())),
                    details={
                        "item_number": row.item_number,
                        "item_type": "PART",
                        "source": "standard_part_import",
                        "class_id": str(payload.class_id),
                        "attribute_values": row.values,
                    },
                )
            _audit(
                db,
                request,
                user,
                "parts.imported",
                "part_class",
                payload.class_id,
                {
                    "cad_system": cad_system,
                    "created": len(new),
                    "cad_names_added": [str(row.item_id) for row in rows if row.adds_cad_name],
                },
            )
            db.commit()
    except ClassificationError as exc:
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "Someone else changed the library at the same time; check the list again"
        ) from None
    except RuntimeError as exc:
        # The numbering template has no free number.
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return ImportResponse(
        created=payload.create,
        new=len(new),
        existing=sum(row.result == "exists" for row in rows),
        errors=sum(row.result == "error" for row in rows),
        cad_names=names,
        rows=[ImportRowResponse.model_validate(row, from_attributes=True) for row in rows],
    )
