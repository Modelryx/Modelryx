"""Add pairs of items that are meant to overlap in an assembly.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "clash_exceptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("assembly_item_id", sa.UUID(), nullable=False),
        sa.Column("first_item_id", sa.UUID(), nullable=False),
        sa.Column("second_item_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("first_item_id <= second_item_id", name="ck_clash_exceptions_order"),
        sa.ForeignKeyConstraint(["assembly_item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["first_item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["second_item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "assembly_item_id", "first_item_id", "second_item_id", name="uq_clash_exceptions_pair"
        ),
    )
    op.create_index("ix_clash_exceptions_first_item_id", "clash_exceptions", ["first_item_id"])
    op.create_index("ix_clash_exceptions_second_item_id", "clash_exceptions", ["second_item_id"])


def downgrade() -> None:
    op.drop_table("clash_exceptions")
