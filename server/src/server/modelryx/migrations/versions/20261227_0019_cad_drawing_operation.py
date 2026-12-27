"""Allow making a drawing in CAD operation plans (FreeCAD).

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_cad_operation_plans_operation"
BEFORE = (
    "'feature.parameter.set_value', 'sketch.constraint.set_value', "
    "'parameter.set_value', 'attribute.set_value', 'material.set', "
    "'sketch.create', 'feature.create_pad', 'feature.create_pocket', "
    "'feature.create_hole', 'feature.create_fillet'"
)
AFTER = f"{BEFORE}, 'drawing.create'"


def upgrade() -> None:
    op.drop_constraint(NAME, "cad_operation_plans", type_="check")
    op.create_check_constraint(NAME, "cad_operation_plans", f"operation IN ({AFTER})")


def downgrade() -> None:
    # As in 0011: these plans are audit history, so they are never deleted here.
    remaining = (
        op.get_bind()
        .execute(
            sa.text("SELECT count(*) FROM cad_operation_plans WHERE operation = 'drawing.create'")
        )
        .scalar_one()
    )
    if remaining:
        raise RuntimeError(
            f"{remaining} CAD plans use drawing.create; downgrading below 0019 would break them"
        )
    op.drop_constraint(NAME, "cad_operation_plans", type_="check")
    op.create_check_constraint(NAME, "cad_operation_plans", f"operation IN ({BEFORE})")
