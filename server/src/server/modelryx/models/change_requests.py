"""Change requests: a problem or idea that is approved in stages before anybody does the work."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from modelryx.core.db import Base
from modelryx.models.common import utcnow


class ChangeRequest(Base):
    """Asks for a change of one or more items. An approved request leads to a change order."""

    __tablename__ = "change_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # A short number that people can say; see ``number``.
    sequence: Mapped[int] = mapped_column(Identity(), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(Text)
    proposed_change: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="DRAFT", index=True)
    # Counts the submissions; each has its own stages.
    round: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The AI summary with the records that it was written from (services/change_request_impact.py).
    summary_json: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    change_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("engineering_changes.id"), index=True
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'IN_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED')",
            name="ck_change_requests_status",
        ),
        CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')",
            name="ck_change_requests_priority",
        ),
    )

    @property
    def number(self) -> str:
        return f"CR-{self.sequence:05d}"


class ChangeRequestItem(Base):
    __tablename__ = "change_request_items"

    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("change_requests.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("parts.id"), primary_key=True, index=True)
    position: Mapped[int] = mapped_column()
    # The revision that the request is about. An imported item may not have one yet.
    revision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("revisions.id", ondelete="SET NULL"), index=True
    )
    note: Mapped[str | None] = mapped_column(Text)


class ChangeRequestStage(Base):
    """One approval stage of one submission, copied from the settings when it was submitted."""

    __tablename__ = "change_request_stages"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    request_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("change_requests.id", ondelete="CASCADE")
    )
    round: Mapped[int] = mapped_column()
    position: Mapped[int] = mapped_column()
    name: Mapped[str] = mapped_column(String(60))
    # Without a group, every reviewer may decide.
    group_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("user_groups.id"), index=True)
    required_approvals: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(String(16), default="WAITING")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint(
            "request_id", "round", "position", name="uq_change_request_stages_position"
        ),
        CheckConstraint(
            "status IN ('WAITING', 'PENDING', 'APPROVED', 'REJECTED', 'WITHDRAWN')",
            name="ck_change_request_stages_status",
        ),
        CheckConstraint(
            "required_approvals BETWEEN 1 AND 5", name="ck_change_request_stages_approvals"
        ),
        # One stage at a time is open for decisions.
        Index(
            "uq_change_request_stages_pending",
            "request_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
    )


class ChangeRequestDecision(Base):
    __tablename__ = "change_request_decisions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    stage_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("change_request_stages.id", ondelete="CASCADE")
    )
    decision: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("stage_id", "decided_by", name="uq_change_request_decisions_person"),
        CheckConstraint(
            "decision IN ('APPROVED', 'REJECTED')", name="ck_change_request_decisions_decision"
        ),
    )
