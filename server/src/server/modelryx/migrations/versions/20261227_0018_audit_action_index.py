"""Find the newest audit entry of an action without reading the whole table.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_audit_log_action_occurred_at", "audit_log", ["action", "occurred_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_log_action_occurred_at", table_name="audit_log")
