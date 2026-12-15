"""Organization: a tree of groups, the roles each group offers, and user memberships.

Modelled on a PLM organization: a user holds a role *in a group* (for example Designer in
Mechanical and Reviewer in Electrical). A user's effective roles are the union of the roles
of their memberships in active groups. Every signed-in user can read, so a user without any
membership is a reader.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from modelryx.core.db import Base
from modelryx.models.common import utcnow

ROLE_CATALOG = ("reader", "designer", "reviewer", "administrator")
_ROLE_CHECK = "role IN ('reader', 'designer', 'reviewer', 'administrator')"


class UserGroup(Base):
    """A node of the organization tree.

    The table keeps the IDs of the former approval reviewer groups so historical approval
    requests still resolve their group.
    """

    __tablename__ = "user_groups"
    __table_args__ = (
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_user_groups_parent"),
        Index("ix_user_groups_parent_id", "parent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_groups.id", ondelete="RESTRICT")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupRole(Base):
    """A role that can be held in a group."""

    __tablename__ = "group_roles"
    __table_args__ = (CheckConstraint(_ROLE_CHECK, name="ck_group_roles_role"),)

    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_groups.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(32), primary_key=True)


class GroupMember(Base):
    """A user holding one role in one group."""

    __tablename__ = "group_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["group_id", "role"],
            ["group_roles.group_id", "group_roles.role"],
            ondelete="CASCADE",
            name="fk_group_members_group_role",
        ),
        Index("ix_group_members_user_id", "user_id"),
        Index(
            "uq_group_members_default",
            "user_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_group_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=text("now()")
    )
    group: Mapped[UserGroup] = relationship(lazy="joined", innerjoin=True)


class ProjectGroup(Base):
    """A group whose members (and members of its subgroups) belong to a project."""

    __tablename__ = "project_groups"

    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
