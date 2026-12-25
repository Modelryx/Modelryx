"""Add saved views of the 3D preview.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_views",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("preview_sha256", sa.String(length=64), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("state_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("scope IN ('PERSONAL', 'SHARED')", name="ck_model_views_scope"),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["revision_id"], ["revisions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["snapshot_id"], ["revision_content_snapshots.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_model_views_revision_id", "model_views", ["revision_id"])
    op.create_index("ix_model_views_snapshot_id", "model_views", ["snapshot_id"])
    op.create_index("ix_model_views_owner_id", "model_views", ["owner_id"])
    op.create_index(
        "uq_model_views_shared_name",
        "model_views",
        ["revision_id", "name"],
        unique=True,
        postgresql_where=sa.text("scope = 'SHARED'"),
    )
    op.create_index(
        "uq_model_views_personal_name",
        "model_views",
        ["revision_id", "owner_id", "name"],
        unique=True,
        postgresql_where=sa.text("scope = 'PERSONAL'"),
    )


def downgrade() -> None:
    op.drop_table("model_views")
