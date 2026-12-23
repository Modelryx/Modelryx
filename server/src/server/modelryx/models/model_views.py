from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from modelryx.core.db import Base
from modelryx.models.common import utcnow


class ModelView(Base):
    """A saved picture of the 3D preview, tied to the content version it was made on."""

    __tablename__ = "model_views"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    revision_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("revisions.id", ondelete="CASCADE"), index=True
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("revision_content_snapshots.id", ondelete="CASCADE"),
        index=True,
    )
    # The preview can be generated again for the same version; measurements then no longer fit.
    preview_sha256: Mapped[str] = mapped_column(String(64))
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), index=True
    )
    # REVIEW marks the copy that an approval request keeps. It never changes.
    scope: Mapped[str] = mapped_column(String(16), default="PERSONAL")
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("revision_approval_requests.id", ondelete="CASCADE"),
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    state_json: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        CheckConstraint("scope IN ('PERSONAL', 'SHARED', 'REVIEW')", name="ck_model_views_scope"),
        CheckConstraint(
            "(scope = 'REVIEW') = (approval_request_id IS NOT NULL)",
            name="ck_model_views_review_request",
        ),
        Index(
            "uq_model_views_shared_name",
            "revision_id",
            "name",
            unique=True,
            postgresql_where=text("scope = 'SHARED'"),
        ),
        Index(
            "uq_model_views_personal_name",
            "revision_id",
            "owner_id",
            "name",
            unique=True,
            postgresql_where=text("scope = 'PERSONAL'"),
        ),
    )
