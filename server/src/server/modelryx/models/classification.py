"""Part classification: a managed class tree, typed class attributes, and item classes.

A class inherits every attribute of its ancestors. An item has at most one class, attribute
values checked against that class's attributes, and an optional standard status that marks
it as part of the standard component library.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from modelryx.core.db import Base
from modelryx.models.common import utcnow

ATTRIBUTE_TYPES = ("TEXT", "NUMBER", "INTEGER", "BOOLEAN", "ENUM")
STANDARD_STATUSES = ("PREFERRED", "APPROVED", "RESTRICTED", "OBSOLETE")


class PartClass(Base):
    __tablename__ = "part_classes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("part_classes.id"), index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_part_classes_parent"),
    )


class PartClassAttribute(Base):
    __tablename__ = "part_class_attributes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    class_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("part_classes.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(120))
    data_type: Mapped[str] = mapped_column(String(16))
    unit: Mapped[str | None] = mapped_column(String(32))
    allowed_values: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        UniqueConstraint("class_id", "key", name="uq_part_class_attributes_key"),
        CheckConstraint(
            "data_type IN ('TEXT', 'NUMBER', 'INTEGER', 'BOOLEAN', 'ENUM')",
            name="ck_part_class_attributes_type",
        ),
    )


class ItemClassification(Base):
    __tablename__ = "item_classifications"

    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parts.id", ondelete="CASCADE"), primary_key=True
    )
    class_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("part_classes.id"), index=True
    )
    attribute_values: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    standard_status: Mapped[str | None] = mapped_column(String(16), index=True)
    # Imported from a parts list. Such an item has no revision until somebody adds a CAD file,
    # and everybody who may access the item can read it before that (see core/access.py).
    library_entry: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    assigned_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        CheckConstraint(
            "standard_status IS NULL OR standard_status IN "
            "('PREFERRED', 'APPROVED', 'RESTRICTED', 'OBSOLETE')",
            name="ck_item_classifications_status",
        ),
    )


class ItemCadName(Base):
    """What a CAD system calls a library part, such as a Content Center or Toolbox file name."""

    __tablename__ = "item_cad_names"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("parts.id", ondelete="CASCADE")
    )
    cad_system: Mapped[str] = mapped_column(String(100), default="", server_default=text("''"))
    name: Mapped[str] = mapped_column(String(255))
    # The name without case, punctuation and file ending; see services/standard_reuse.py.
    name_key: Mapped[str] = mapped_column(String(255))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # Two items may have the same name: the names of CAD libraries are not unique, and an error
    # would tell about items that the person may not read.
    __table_args__ = (
        UniqueConstraint("item_id", "cad_system", "name_key", name="uq_item_cad_names"),
        Index("ix_item_cad_names_name_key", "name_key"),
    )
