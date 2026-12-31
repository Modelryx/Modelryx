from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from modelryx.core.db import Base
from modelryx.models.common import utcnow
from modelryx.models.organization import GroupMember


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    external_subject: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(512))
    display_name: Mapped[str] = mapped_column(String(255))
    # Where notifications are sent. Never used to sign in or to reset a password.
    email: Mapped[str | None] = mapped_column(String(254))
    # Topics of services/notifications.py. None means the default ones.
    email_topics: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    auth_version: Mapped[int] = mapped_column(default=0)
    failed_login_attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    memberships: Mapped[list[GroupMember]] = relationship(
        cascade="all, delete-orphan", lazy="selectin"
    )


class LoginAttempt(Base):
    """One password check at ``/auth/login``, used for throttling and known-client checks.

    ``username`` is the submitted name (it may match no user), so throttling does not reveal
    which accounts exist. Rows are pruned once they no longer affect any limit.
    """

    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_client_ip_attempted_at", "client_ip", "attempted_at"),
        Index(
            "ix_login_attempts_username_client_ip_attempted_at",
            "username",
            "client_ip",
            "attempted_at",
        ),
        Index("ix_login_attempts_user_id_client_ip", "user_id", "client_ip"),
        Index("ix_login_attempts_attempted_at", "attempted_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    client_ip: Mapped[str] = mapped_column(String(64))
    username: Mapped[str] = mapped_column(String(255))
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    succeeded: Mapped[bool] = mapped_column(Boolean)


class AuthSession(Base):
    """A browser sign-in session, carried by an HttpOnly refresh cookie.

    Only SHA-256 hashes of refresh tokens are stored. Each refresh rotates the token; the
    previous hash is kept so a second tab that refreshed at the same moment still succeeds
    for a short grace period, while a later replay of an old token revokes the session.
    """

    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_previous_token_hash", "previous_token_hash"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    previous_token_hash: Mapped[str | None] = mapped_column(String(64))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    auth_version: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    client_ip: Mapped[str | None] = mapped_column(String(64))
    user: Mapped[User] = relationship(lazy="joined", innerjoin=True)


class McpToken(Base):
    """A personal access token for the Modelryx MCP server (L3).

    MCP clients (Claude Desktop, IDEs, agents) send it as a bearer token. It is accepted only on
    the MCP endpoint, which exposes read-only tools under the owner's own permissions. Only the
    SHA-256 hash is stored; the token is shown once when created. Changing the owner's
    ``auth_version`` (password change, sign out everywhere, deactivation) invalidates it.
    """

    __tablename__ = "mcp_tokens"
    __table_args__ = (Index("ix_mcp_tokens_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    auth_version: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user: Mapped[User] = relationship(lazy="joined", innerjoin=True)
