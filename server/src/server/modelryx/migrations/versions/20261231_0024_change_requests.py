"""Add change requests with approval stages.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "change_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("sequence", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("proposed_change", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "summary_json",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("change_id", sa.UUID(), nullable=True),
        sa.CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')", name="ck_change_requests_priority"
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'IN_REVIEW', 'APPROVED', 'REJECTED', 'CANCELLED')",
            name="ck_change_requests_status",
        ),
        sa.ForeignKeyConstraint(
            ["change_id"],
            ["engineering_changes.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sequence"),
    )
    op.create_index("ix_change_requests_change_id", "change_requests", ["change_id"])
    op.create_index("ix_change_requests_created_by", "change_requests", ["created_by"])
    op.create_index("ix_change_requests_status", "change_requests", ["status"])
    op.create_table(
        "change_request_items",
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(["request_id"], ["change_requests.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["revision_id"], ["revisions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("request_id", "item_id"),
    )
    op.create_index("ix_change_request_items_item_id", "change_request_items", ["item_id"])
    op.create_index(
        "ix_change_request_items_revision_id",
        "change_request_items",
        ["revision_id"],
    )
    op.create_table(
        "change_request_stages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("group_id", sa.UUID(), nullable=True),
        sa.Column("required_approvals", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('WAITING', 'PENDING', 'APPROVED', 'REJECTED', 'WITHDRAWN')",
            name="ck_change_request_stages_status",
        ),
        sa.CheckConstraint(
            "required_approvals BETWEEN 1 AND 5", name="ck_change_request_stages_approvals"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["user_groups.id"],
        ),
        sa.ForeignKeyConstraint(["request_id"], ["change_requests.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "request_id", "round", "position", name="uq_change_request_stages_position"
        ),
    )
    op.create_index(
        "ix_change_request_stages_group_id",
        "change_request_stages",
        ["group_id"],
    )
    op.create_index(
        "uq_change_request_stages_pending",
        "change_request_stages",
        ["request_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_table(
        "change_request_decisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("stage_id", sa.UUID(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "decision IN ('APPROVED', 'REJECTED')", name="ck_change_request_decisions_decision"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(["stage_id"], ["change_request_stages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("stage_id", "decided_by", name="uq_change_request_decisions_person"),
    )


def downgrade() -> None:
    op.drop_table("change_request_decisions")
    op.drop_index(
        "uq_change_request_stages_pending",
        table_name="change_request_stages",
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.drop_index("ix_change_request_stages_group_id", table_name="change_request_stages")
    op.drop_table("change_request_stages")
    op.drop_index("ix_change_request_items_revision_id", table_name="change_request_items")
    op.drop_index("ix_change_request_items_item_id", table_name="change_request_items")
    op.drop_table("change_request_items")
    op.drop_index("ix_change_requests_status", table_name="change_requests")
    op.drop_index("ix_change_requests_created_by", table_name="change_requests")
    op.drop_index("ix_change_requests_change_id", table_name="change_requests")
    op.drop_table("change_requests")
