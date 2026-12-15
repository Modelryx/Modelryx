"""Organization groups: roles come from group memberships.

Replaces the single ``users.role`` value and the ``user_roles`` set with an organization
tree. ``approval_reviewer_groups`` becomes ``user_groups`` (keeping IDs so approval history
still resolves), each group lists the roles it offers in ``group_roles``, and a user holds a
role in a group through ``group_members``. Projects can have groups as members.

Existing access is carried over:

* administrators join the "System Administration" group as administrator;
* every user's designer, reviewer and reader roles are held in a "Default Group";
* administrators could also author and review before, because the old ladder role put
  administrator above every other role, so they keep designer and reviewer in the
  "Default Group" (remove these memberships if they should not have them);
* members of an existing reviewer group who could review hold reviewer in that group.

Every user's ``auth_version`` is bumped, so all sign-ins end and tokens carry the new roles.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE_CHECK = "role IN ('reader', 'designer', 'reviewer', 'administrator')"
SYSTEM_GROUP = "System Administration"
DEFAULT_GROUP = "Default Group"


def upgrade() -> None:
    # A development build briefly added a group_type column; it is not part of this design.
    op.execute("ALTER TABLE approval_reviewer_groups DROP COLUMN IF EXISTS group_type")
    op.rename_table("approval_reviewer_groups", "user_groups")
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT approval_reviewer_groups_pkey "
        "TO user_groups_pkey"
    )
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT approval_reviewer_groups_name_key "
        "TO user_groups_name_key"
    )
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT approval_reviewer_groups_created_by_fkey "
        "TO user_groups_created_by_fkey"
    )
    op.add_column("user_groups", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("user_groups", sa.Column("parent_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "user_groups_parent_id_fkey",
        "user_groups",
        "user_groups",
        ["parent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "ck_user_groups_parent", "user_groups", "parent_id IS NULL OR parent_id <> id"
    )
    op.create_index("ix_user_groups_parent_id", "user_groups", ["parent_id"])

    op.create_table(
        "group_roles",
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.CheckConstraint(ROLE_CHECK, name="ck_group_roles_role"),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "role"),
    )
    op.create_table(
        "group_members",
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_group_admin", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["group_id", "role"],
            ["group_roles.group_id", "group_roles.role"],
            name="fk_group_members_group_role",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("group_id", "user_id", "role"),
    )
    op.create_index("ix_group_members_user_id", "group_members", ["user_id"])
    op.create_index(
        "uq_group_members_default",
        "group_members",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "project_groups",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("added_by", sa.UUID(), nullable=True),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["added_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("project_id", "group_id"),
    )
    op.create_index("ix_project_groups_group_id", "project_groups", ["group_id"])

    _carry_over_roles()

    op.drop_table("approval_reviewer_group_members")
    op.drop_table("user_roles")
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.drop_column("users", "role")
    op.execute("UPDATE users SET auth_version = auth_version + 1")


def _carry_over_roles() -> None:
    # Each user's roles: their user_roles rows, or their single legacy role.
    op.execute(
        """
        CREATE TEMPORARY TABLE carried_roles ON COMMIT DROP AS
        SELECT u.id AS user_id, r.role
        FROM users u
        JOIN user_roles r ON r.user_id = u.id
        UNION
        SELECT u.id, CASE u.role WHEN 'engineer' THEN 'designer' ELSE u.role END
        FROM users u
        WHERE NOT EXISTS (SELECT 1 FROM user_roles r WHERE r.user_id = u.id)
        """
    )
    # The old ladder put administrator above designer and reviewer.
    op.execute(
        """
        INSERT INTO carried_roles (user_id, role)
        SELECT user_id, extra.role
        FROM carried_roles, (VALUES ('designer'), ('reviewer')) AS extra(role)
        WHERE carried_roles.role = 'administrator'
        """
    )
    creator = (
        "COALESCE((SELECT user_id FROM carried_roles WHERE role = 'administrator' LIMIT 1), "
        "(SELECT id FROM users ORDER BY created_at LIMIT 1))"
    )
    for name, roles in (
        (SYSTEM_GROUP, ("administrator",)),
        (DEFAULT_GROUP, ("reader", "designer", "reviewer")),
    ):
        op.execute(
            sa.text(
                f"""
                INSERT INTO user_groups (id, name, is_active, created_by, created_at)
                SELECT gen_random_uuid(), :name, true, {creator}, now()
                WHERE EXISTS (SELECT 1 FROM users)
                ON CONFLICT (name) DO NOTHING
                """
            ).bindparams(name=name)
        )
        for role in roles:
            op.execute(
                sa.text(
                    """
                    INSERT INTO group_roles (group_id, role)
                    SELECT id, :role FROM user_groups WHERE name = :name
                    ON CONFLICT DO NOTHING
                    """
                ).bindparams(name=name, role=role)
            )
    op.execute(
        sa.text(
            """
            INSERT INTO group_members (group_id, user_id, role)
            SELECT g.id, c.user_id, c.role
            FROM carried_roles c
            JOIN user_groups g
              ON g.name = CASE c.role WHEN 'administrator' THEN :system ELSE :default END
            ON CONFLICT DO NOTHING
            """
        ).bindparams(system=SYSTEM_GROUP, default=DEFAULT_GROUP)
    )
    # Reviewer groups keep the members who could review.
    op.execute(
        """
        INSERT INTO group_roles (group_id, role)
        SELECT DISTINCT m.group_id, 'reviewer' FROM approval_reviewer_group_members m
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO group_members (group_id, user_id, role, added_at)
        SELECT m.group_id, m.user_id, 'reviewer', m.added_at
        FROM approval_reviewer_group_members m
        WHERE EXISTS (
            SELECT 1 FROM carried_roles c WHERE c.user_id = m.user_id AND c.role = 'reviewer'
        )
        ON CONFLICT DO NOTHING
        """
    )
    # One default membership per user: the Default Group if they are in it.
    op.execute(
        sa.text(
            """
            UPDATE group_members m SET is_default = true
            FROM (
                SELECT DISTINCT ON (m.user_id) m.group_id, m.user_id, m.role
                FROM group_members m JOIN user_groups g ON g.id = m.group_id
                ORDER BY m.user_id, (g.name = :default) DESC, m.added_at, m.role
            ) chosen
            WHERE m.group_id = chosen.group_id
              AND m.user_id = chosen.user_id
              AND m.role = chosen.role
            """
        ).bindparams(default=DEFAULT_GROUP)
    )


def downgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(length=32), nullable=True))
    op.create_table(
        "user_roles",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column(
            "assigned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(ROLE_CHECK, name="ck_user_roles_role"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "role"),
    )
    op.execute(
        """
        INSERT INTO user_roles (user_id, role)
        SELECT DISTINCT m.user_id, m.role FROM group_members m
        """
    )
    op.execute(
        """
        UPDATE users u SET role = COALESCE((
            SELECT CASE
                WHEN bool_or(r.role = 'administrator') THEN 'administrator'
                WHEN bool_or(r.role = 'reviewer') THEN 'reviewer'
                WHEN bool_or(r.role = 'designer') THEN 'engineer'
                ELSE 'reader' END
            FROM user_roles r WHERE r.user_id = u.id
        ), 'reader')
        """
    )
    op.alter_column("users", "role", nullable=False)
    op.create_check_constraint(
        "ck_users_role", "users", "role IN ('reader', 'engineer', 'reviewer', 'administrator')"
    )
    op.create_table(
        "approval_reviewer_group_members",
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "user_id"),
    )
    op.execute(
        """
        INSERT INTO approval_reviewer_group_members (group_id, user_id, added_at)
        SELECT group_id, user_id, min(added_at) FROM group_members
        WHERE role = 'reviewer' GROUP BY group_id, user_id
        """
    )
    op.drop_table("project_groups")
    op.drop_table("group_members")
    op.drop_table("group_roles")
    op.execute("UPDATE user_groups SET parent_id = NULL")
    op.drop_index("ix_user_groups_parent_id", table_name="user_groups")
    op.drop_constraint("ck_user_groups_parent", "user_groups", type_="check")
    op.drop_constraint("user_groups_parent_id_fkey", "user_groups", type_="foreignkey")
    op.drop_column("user_groups", "parent_id")
    op.drop_column("user_groups", "description")
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT user_groups_created_by_fkey "
        "TO approval_reviewer_groups_created_by_fkey"
    )
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT user_groups_name_key "
        "TO approval_reviewer_groups_name_key"
    )
    op.execute(
        "ALTER TABLE user_groups RENAME CONSTRAINT user_groups_pkey "
        "TO approval_reviewer_groups_pkey"
    )
    op.rename_table("user_groups", "approval_reviewer_groups")
    op.execute("UPDATE users SET auth_version = auth_version + 1")
