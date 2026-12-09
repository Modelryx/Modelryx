"""Add login_attempts for sign-in throttling and known-client lockout bypass.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "login_attempts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("client_ip", sa.String(length=64), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("succeeded", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_login_attempts_attempted_at", "login_attempts", ["attempted_at"], unique=False
    )
    op.create_index(
        "ix_login_attempts_client_ip_attempted_at",
        "login_attempts",
        ["client_ip", "attempted_at"],
        unique=False,
    )
    op.create_index(
        "ix_login_attempts_user_id_client_ip",
        "login_attempts",
        ["user_id", "client_ip"],
        unique=False,
    )
    op.create_index(
        "ix_login_attempts_username_client_ip_attempted_at",
        "login_attempts",
        ["username", "client_ip", "attempted_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_login_attempts_username_client_ip_attempted_at", table_name="login_attempts")
    op.drop_index("ix_login_attempts_user_id_client_ip", table_name="login_attempts")
    op.drop_index("ix_login_attempts_client_ip_attempted_at", table_name="login_attempts")
    op.drop_index("ix_login_attempts_attempted_at", table_name="login_attempts")
    op.drop_table("login_attempts")
