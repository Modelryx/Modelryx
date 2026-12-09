"""Share stored CAD bytes by hash and record hidden duplicates across projects.

``artifact_files.storage_key`` is no longer unique: CAD source files with identical
bytes now point at one immutable ``content_blobs`` object. ``item_duplicate_links``
records an item checked in from a file identical to an item its creator could not read.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("artifact_files_storage_key_key", "artifact_files", type_="unique")
    op.create_index(
        op.f("ix_artifact_files_storage_key"), "artifact_files", ["storage_key"], unique=False
    )
    op.create_table(
        "item_duplicate_links",
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("duplicate_of_item_id", sa.UUID(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["duplicate_of_item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("item_id", "duplicate_of_item_id"),
    )
    op.create_index(
        op.f("ix_item_duplicate_links_duplicate_of_item_id"),
        "item_duplicate_links",
        ["duplicate_of_item_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_item_duplicate_links_duplicate_of_item_id"), table_name="item_duplicate_links"
    )
    op.drop_table("item_duplicate_links")
    # Shared blob keys would violate the old unique constraint, so refuse when any is shared.
    bind = op.get_bind()
    shared = bind.scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT storage_key FROM artifact_files "
            "GROUP BY storage_key HAVING count(*) > 1) shared"
        )
    )
    if shared:
        raise RuntimeError(
            "Cannot downgrade below 0005: some CAD files share stored content. "
            "Restore a backup taken before the upgrade instead."
        )
    op.drop_index(op.f("ix_artifact_files_storage_key"), table_name="artifact_files")
    op.create_unique_constraint("artifact_files_storage_key_key", "artifact_files", ["storage_key"])
