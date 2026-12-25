"""Let approval requests keep copies of saved 3D views.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("model_views", sa.Column("approval_request_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "model_views_approval_request_id_fkey",
        "model_views",
        "revision_approval_requests",
        ["approval_request_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_model_views_approval_request_id", "model_views", ["approval_request_id"])
    op.drop_constraint("ck_model_views_scope", "model_views", type_="check")
    op.create_check_constraint(
        "ck_model_views_scope", "model_views", "scope IN ('PERSONAL', 'SHARED', 'REVIEW')"
    )
    op.create_check_constraint(
        "ck_model_views_review_request",
        "model_views",
        "(scope = 'REVIEW') = (approval_request_id IS NOT NULL)",
    )


def downgrade() -> None:
    op.execute("DELETE FROM model_views WHERE scope = 'REVIEW'")
    op.drop_constraint("ck_model_views_review_request", "model_views", type_="check")
    op.drop_constraint("ck_model_views_scope", "model_views", type_="check")
    op.create_check_constraint(
        "ck_model_views_scope", "model_views", "scope IN ('PERSONAL', 'SHARED')"
    )
    op.drop_column("model_views", "approval_request_id")
