"""Projects scope read access to items.

Adds ``projects`` and ``project_members``, and gives every item a ``project_id``. The built-in
General project is open to every signed-in user, and every existing item is placed in it, so
the upgrade does not change who can read what. Administrators restrict access afterwards by
creating closed projects, adding members and moving items into them.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of modelryx.models.projects.GENERAL_PROJECT_ID; never change it.
GENERAL_PROJECT_ID = "00000000-0000-0000-0000-00000000a11d"


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_table(
        "project_members",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("added_by", sa.UUID(), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["added_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "user_id"),
    )
    op.create_index(
        op.f("ix_project_members_user_id"), "project_members", ["user_id"], unique=False
    )
    op.execute(
        sa.text(
            "INSERT INTO projects (id, key, name, description, is_open, created_at, updated_at) "
            "VALUES (CAST(:id AS uuid), 'GENERAL', 'General', "
            "'Default project. Open to every signed-in user.', true, now(), now())"
        ).bindparams(id=GENERAL_PROJECT_ID)
    )
    # The server default fills project_id for every existing item.
    op.add_column(
        "parts",
        sa.Column(
            "project_id",
            sa.UUID(),
            server_default=sa.text(f"'{GENERAL_PROJECT_ID}'::uuid"),
            nullable=False,
        ),
    )
    op.create_index(op.f("ix_parts_project_id"), "parts", ["project_id"], unique=False)
    op.create_foreign_key("fk_parts_project", "parts", "projects", ["project_id"], ["id"])


def downgrade() -> None:
    # Dropping project_id returns every item to the pre-projects rule (readable by state only).
    op.drop_constraint("fk_parts_project", "parts", type_="foreignkey")
    op.drop_index(op.f("ix_parts_project_id"), table_name="parts")
    op.drop_column("parts", "project_id")
    op.drop_index(op.f("ix_project_members_user_id"), table_name="project_members")
    op.drop_table("project_members")
    op.drop_table("projects")
