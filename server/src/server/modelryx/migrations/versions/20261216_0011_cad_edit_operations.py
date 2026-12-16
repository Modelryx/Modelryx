"""Allow named-parameter and attribute edits in CAD operation plans (Inventor, AutoCAD).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_cad_operation_plans_operation"
BEFORE = (
    "'feature.parameter.set_value', 'sketch.constraint.set_value', 'material.set', "
    "'sketch.create', 'feature.create_pad', 'feature.create_pocket', "
    "'feature.create_hole', 'feature.create_fillet'"
)
# parameter.set_value: a named model or user parameter (Inventor parameters, AutoCAD
# dimensional constraints and user parameters). attribute.set_value: a text value such as an
# AutoCAD title block attribute.
AFTER = (
    "'feature.parameter.set_value', 'sketch.constraint.set_value', "
    "'parameter.set_value', 'attribute.set_value', 'material.set', "
    "'sketch.create', 'feature.create_pad', 'feature.create_pocket', "
    "'feature.create_hole', 'feature.create_fillet'"
)


def upgrade() -> None:
    op.drop_constraint(NAME, "cad_operation_plans", type_="check")
    op.create_check_constraint(NAME, "cad_operation_plans", f"operation IN ({AFTER})")


def downgrade() -> None:
    # Plans for the new operations are audit history (sessions, executions, commits point at
    # them), so they are never deleted here. Discard or keep them by restoring a backup instead.
    remaining = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM cad_operation_plans "
                "WHERE operation IN ('parameter.set_value', 'attribute.set_value')"
            )
        )
        .scalar_one()
    )
    if remaining:
        raise RuntimeError(
            f"{remaining} CAD plans use parameter.set_value or attribute.set_value; "
            "downgrading below 0011 would break them"
        )
    op.drop_constraint(NAME, "cad_operation_plans", type_="check")
    op.create_check_constraint(NAME, "cad_operation_plans", f"operation IN ({BEFORE})")
