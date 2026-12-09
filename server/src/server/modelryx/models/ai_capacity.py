from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from modelryx.core.db import Base


class AiCapacityReservation(Base):
    """One admitted AI provider call: the quota it reserved and, later, how it ended.

    Daily budgets sum ``reserved_at`` ranges, so admission reads only the current UTC day through
    the indexes below instead of scanning history. Prompts, responses, provider URLs and keys are
    never stored; the actor is a pseudonymous hash.
    """

    __tablename__ = "ai_capacity_reservations"
    __table_args__ = (
        CheckConstraint("input_bytes >= 0", name="ck_ai_capacity_reservations_input_bytes"),
        CheckConstraint("output_tokens >= 0", name="ck_ai_capacity_reservations_output_tokens"),
        CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name="ck_ai_capacity_reservations_duration",
        ),
        Index("ix_ai_capacity_reservations_reserved_at", "reserved_at"),
        Index("ix_ai_capacity_reservations_actor_reserved_at", "actor_hash", "reserved_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    input_bytes: Mapped[int] = mapped_column(BigInteger)
    output_tokens: Mapped[int] = mapped_column(BigInteger)
    request_id: Mapped[str] = mapped_column(String(64))
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(32))
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    usage_json: Mapped[dict | None] = mapped_column(JSONB)
