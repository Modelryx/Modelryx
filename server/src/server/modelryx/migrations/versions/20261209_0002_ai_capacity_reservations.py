"""Move the AI capacity ledger out of the audit log.

Provider reservations were ``ai.provider.reserved`` audit rows, and their outcomes were
``ai.provider.completed`` audit rows. Admission summed JSON fields across the whole audit log on
every provider call. They now live in ``ai_capacity_reservations``, one row per admitted call,
indexed by time and actor so the daily sums read only the current day.

Existing reservations and their outcomes are copied across, then removed from the audit log, so
today's quota usage carries over unchanged. Administrator policy changes
(``ai.capacity.policy``) stay in the audit log. The downgrade moves the rows back.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "ai_capacity_reservations"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor_hash", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("input_bytes", sa.BigInteger(), nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column(
            "reserved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=True),
        sa.Column("usage_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0", name="ck_ai_capacity_reservations_duration"
        ),
        sa.CheckConstraint("input_bytes >= 0", name="ck_ai_capacity_reservations_input_bytes"),
        sa.CheckConstraint(
            "output_tokens >= 0", name="ck_ai_capacity_reservations_output_tokens"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_capacity_reservations_reserved_at", TABLE, ["reserved_at"])
    op.create_index(
        "ix_ai_capacity_reservations_actor_reserved_at", TABLE, ["actor_hash", "reserved_at"]
    )

    # Copy every reservation with its completion record, if one was written. Values were written
    # by the application as non-negative integers; GREATEST guards the new check constraints.
    op.execute(
        f"""
        INSERT INTO {TABLE} (
            id, actor_hash, kind, input_bytes, output_tokens, request_id, reserved_at,
            completed_at, outcome, duration_ms, usage_json
        )
        SELECT
            reserved.entity_id,
            left(coalesce(reserved.details_json->>'actor', ''), 64),
            left(coalesce(reserved.details_json->>'kind', 'unknown'), 32),
            greatest(coalesce((reserved.details_json->>'input_bytes')::bigint, 0), 0),
            greatest(coalesce((reserved.details_json->>'output_tokens')::bigint, 0), 0),
            reserved.request_id,
            reserved.occurred_at,
            completed.occurred_at,
            left(completed.details_json->>'outcome', 32),
            greatest((completed.details_json->>'duration_ms')::bigint, 0),
            completed.details_json->'usage'
        FROM audit_log AS reserved
        LEFT JOIN LATERAL (
            SELECT occurred_at, details_json
            FROM audit_log
            WHERE action = 'ai.provider.completed'
              AND entity_type = 'ai_capacity'
              AND entity_id = reserved.entity_id
            ORDER BY occurred_at
            LIMIT 1
        ) AS completed ON true
        WHERE reserved.action = 'ai.provider.reserved'
          AND reserved.entity_type = 'ai_capacity'
          AND reserved.entity_id IS NOT NULL
        ON CONFLICT (id) DO NOTHING
        """
    )
    op.execute(
        f"""
        DELETE FROM audit_log
        WHERE entity_type = 'ai_capacity'
          AND action IN ('ai.provider.reserved', 'ai.provider.completed')
          AND entity_id IN (SELECT id FROM {TABLE})
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        INSERT INTO audit_log (
            id, actor_id, action, entity_type, entity_id, details_json, request_id, occurred_at
        )
        SELECT
            gen_random_uuid(), CAST(NULL AS uuid), 'ai.provider.reserved', 'ai_capacity', id,
            jsonb_build_object(
                'actor', actor_hash,
                'input_bytes', input_bytes,
                'output_tokens', output_tokens,
                'kind', kind
            ),
            request_id, reserved_at
        FROM {TABLE}
        UNION ALL
        SELECT
            gen_random_uuid(), CAST(NULL AS uuid), 'ai.provider.completed', 'ai_capacity', id,
            jsonb_build_object(
                'outcome', outcome,
                'duration_ms', duration_ms,
                'usage', coalesce(usage_json, '{{}}'::jsonb)
            ),
            request_id, completed_at
        FROM {TABLE}
        WHERE completed_at IS NOT NULL
        """
    )
    op.drop_index("ix_ai_capacity_reservations_actor_reserved_at", table_name=TABLE)
    op.drop_index("ix_ai_capacity_reservations_reserved_at", table_name=TABLE)
    op.drop_table(TABLE)
