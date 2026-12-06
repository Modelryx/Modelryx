"""Engineering change orders and immutable release baselines."""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from modelryx.core.db import Base
from modelryx.models.common import utcnow


class EngineeringChange(Base):
    __tablename__ = "engineering_changes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    number: Mapped[str] = mapped_column(String(32), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="DRAFT", index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_on: Mapped[date | None] = mapped_column(Date)
    effectivity_note: Mapped[str | None] = mapped_column(Text)
    stock_disposition: Mapped[str | None] = mapped_column(Text)
    verification_note: Mapped[str | None] = mapped_column(Text)
    tasks_json: Mapped[list] = mapped_column(JSONB, default=list)

    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'IN_REVIEW', 'RELEASED', 'CLOSED', 'CANCELLED')",
            name="ck_engineering_changes_status",
        ),
        CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')",
            name="ck_engineering_changes_priority",
        ),
    )


class EngineeringChangeRevision(Base):
    __tablename__ = "engineering_change_revisions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    change_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("engineering_changes.id", ondelete="CASCADE"), index=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id"), index=True)
    before_revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("revisions.id"))
    after_revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("revisions.id"), index=True)
    before_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("revision_content_snapshots.id"),
    )
    after_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("revision_content_snapshots.id"),
    )
    comparison_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("revision_comparisons.id"))
    after_evidence_hash: Mapped[str | None] = mapped_column(String(64))
    impact: Mapped[str] = mapped_column(Text)
    baseline_override_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("change_id", "item_id", name="uq_engineering_change_revisions_item"),
        CheckConstraint(
            "before_revision_id IS NULL OR before_revision_id <> after_revision_id",
            name="ck_engineering_change_revisions_distinct",
        ),
    )


class EngineeringChangeSubmission(Base):
    __tablename__ = "engineering_change_submissions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    change_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("engineering_changes.id"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    package_json: Mapped[dict] = mapped_column(JSONB)
    decision: Mapped[str | None] = mapped_column(String(16))
    decision_note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        UniqueConstraint("change_id", "submitted_at", name="uq_engineering_change_submitted_at"),
        CheckConstraint(
            "(decision IS NULL AND decided_by IS NULL AND decided_at IS NULL "
            "AND decision_note IS NULL) "
            "OR (decision IS NOT NULL AND decision IN ('APPROVED', 'REJECTED') "
            "AND decided_by IS NOT NULL AND decided_at IS NOT NULL AND decision_note IS NOT NULL)",
            name="ck_engineering_change_package_decision",
        ),
    )


class RevisionRelease(Base):
    __tablename__ = "revision_releases"

    revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("revisions.id"), primary_key=True)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("revision_content_snapshots.id"))
    approval_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("revision_approval_requests.id")
    )
    change_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("engineering_changes.id"))
    evidence_json: Mapped[dict] = mapped_column(JSONB)
