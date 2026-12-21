"""Add the part class tree, class attributes and item classifications.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "part_classes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_part_classes_parent"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_id"], ["part_classes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )
    op.create_index("ix_part_classes_parent_id", "part_classes", ["parent_id"])
    op.create_table(
        "part_class_attributes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("class_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("data_type", sa.String(length=16), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column(
            "allowed_values",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "data_type IN ('TEXT', 'NUMBER', 'INTEGER', 'BOOLEAN', 'ENUM')",
            name="ck_part_class_attributes_type",
        ),
        sa.ForeignKeyConstraint(["class_id"], ["part_classes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("class_id", "key", name="uq_part_class_attributes_key"),
    )
    op.create_index("ix_part_class_attributes_class_id", "part_class_attributes", ["class_id"])
    op.create_table(
        "item_classifications",
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("class_id", sa.UUID(), nullable=False),
        sa.Column(
            "attribute_values",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("standard_status", sa.String(length=16), nullable=True),
        sa.Column("assigned_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "standard_status IS NULL OR standard_status IN "
            "('PREFERRED', 'APPROVED', 'RESTRICTED', 'OBSOLETE')",
            name="ck_item_classifications_status",
        ),
        sa.ForeignKeyConstraint(["assigned_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["class_id"], ["part_classes.id"]),
        sa.ForeignKeyConstraint(["item_id"], ["parts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("item_id"),
    )
    op.create_index("ix_item_classifications_class_id", "item_classifications", ["class_id"])
    op.create_index(
        "ix_item_classifications_standard_status", "item_classifications", ["standard_status"]
    )


def downgrade() -> None:
    op.drop_index("ix_item_classifications_standard_status", table_name="item_classifications")
    op.drop_index("ix_item_classifications_class_id", table_name="item_classifications")
    op.drop_table("item_classifications")
    op.drop_index("ix_part_class_attributes_class_id", table_name="part_class_attributes")
    op.drop_table("part_class_attributes")
    op.drop_index("ix_part_classes_parent_id", table_name="part_classes")
    op.drop_table("part_classes")
