"""Add imported library entries and the names that CAD systems use for them.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "item_classifications",
        sa.Column("library_entry", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "item_cad_names",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("cad_system", sa.String(length=100), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("name_key", sa.String(length=255), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("item_id", "cad_system", "name_key", name="uq_item_cad_names"),
    )
    op.create_index("ix_item_cad_names_name_key", "item_cad_names", ["name_key"])


def downgrade() -> None:
    op.drop_table("item_cad_names")
    op.drop_column("item_classifications", "library_entry")
