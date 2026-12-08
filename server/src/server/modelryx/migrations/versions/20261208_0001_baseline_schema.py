"""Baseline: the complete Modelryx 0.1.0 schema.

Creates the schema that ``modelryx.initialize_database`` produced before migrations existed, so a
fresh database migrated to this revision is identical to an installation created by that command.
Existing installations at that schema are adopted by ``python -m modelryx.migrate``, which stamps
them with this revision instead of running it.

Never edit this file to change the schema; add a new revision instead.

Revision ID: 0001
Revises:
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import pgvector.sqlalchemy.vector
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from modelryx.migrations.baseline import BASELINE_FINGERPRINT

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.create_table(
        "content_blobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('VERIFIED', 'QUARANTINED')", name="ck_content_blobs_state"),
        sa.CheckConstraint("byte_size >= 0", name="ck_content_blobs_byte_size"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sha256", "byte_size", name="uq_content_blobs_digest_size"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(op.f("ix_content_blobs_sha256"), "content_blobs", ["sha256"], unique=False)
    op.create_table(
        "database_schema",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_database_schema_singleton"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("external_subject", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=512), nullable=True),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("auth_version", sa.Integer(), nullable=False),
        sa.Column(
            "failed_login_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('reader', 'engineer', 'reviewer', 'administrator')", name="ck_users_role"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("external_subject"),
    )
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_type", sa.String(length=32), nullable=False),
        sa.Column("machine_name", sa.String(length=255), nullable=False),
        sa.Column("worker_version", sa.String(length=100), nullable=False),
        sa.Column("application_version", sa.String(length=100), nullable=True),
        sa.Column("adapter_version", sa.String(length=100), nullable=True),
        sa.Column(
            "compatibility_state",
            sa.String(length=24),
            server_default=sa.text("'UNKNOWN'::character varying"),
            nullable=False,
        ),
        sa.Column(
            "capabilities_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("current_job_id", sa.UUID(), nullable=True),
        sa.Column("detail", sa.String(length=500), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "compatibility_state IN ('COMPATIBLE', 'INCOMPATIBLE', 'UNKNOWN')",
            name="ck_worker_heartbeats_compatibility",
        ),
        sa.CheckConstraint(
            "status IN ('IDLE', 'BUSY', 'DEGRADED')", name="ck_worker_heartbeats_status"
        ),
        sa.PrimaryKeyConstraint("worker_type", "machine_name"),
    )
    op.create_index(
        op.f("ix_worker_heartbeats_last_heartbeat_at"),
        "worker_heartbeats",
        ["last_heartbeat_at"],
        unique=False,
    )
    op.create_table(
        "ai_action_proposals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("tool_name", sa.String(length=100), nullable=False),
        sa.Column("tool_version", sa.String(length=32), nullable=False),
        sa.Column("risk", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("arguments_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("preview_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("target_type", sa.String(length=64), nullable=False),
        sa.Column("target_id", sa.UUID(), nullable=False),
        sa.Column("state_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("requested_by", sa.UUID(), nullable=False),
        sa.Column("confirmed_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "risk IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')", name="ck_ai_action_proposals_risk"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'EXECUTED', 'CANCELLED', 'EXPIRED', 'STALE', 'FAILED')",
            name="ck_ai_action_proposals_status",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_action_proposals_expires_at"),
        "ai_action_proposals",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ai_action_proposals_status"), "ai_action_proposals", ["status"], unique=False
    )
    op.create_index(
        op.f("ix_ai_action_proposals_target_id"), "ai_action_proposals", ["target_id"], unique=False
    )
    op.create_index(
        op.f("ix_ai_action_proposals_tool_name"), "ai_action_proposals", ["tool_name"], unique=False
    )
    op.create_table(
        "ai_conversations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_conversations_created_by"), "ai_conversations", ["created_by"], unique=False
    )
    op.create_table(
        "ai_search_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("current_request_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("history_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_search_sessions_created_by"), "ai_search_sessions", ["created_by"], unique=False
    )
    op.create_table(
        "application_settings",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", sa.String(length=2000), nullable=False),
        sa.Column("updated_by", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "approval_reviewer_delegations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("grantor_id", sa.UUID(), nullable=False),
        sa.Column("delegate_id", sa.UUID(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("ends_at > starts_at", name="ck_approval_delegation_time_window"),
        sa.CheckConstraint(
            "grantor_id <> delegate_id", name="ck_approval_delegation_distinct_users"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(["delegate_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["grantor_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_approval_reviewer_delegations_delegate_id"),
        "approval_reviewer_delegations",
        ["delegate_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_reviewer_delegations_ends_at"),
        "approval_reviewer_delegations",
        ["ends_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_reviewer_delegations_grantor_id"),
        "approval_reviewer_delegations",
        ["grantor_id"],
        unique=False,
    )
    op.create_table(
        "approval_reviewer_groups",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("entity_type", sa.String(length=100), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=True),
        sa.Column("details_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_log_occurred_at"), "audit_log", ["occurred_at"], unique=False)
    op.create_table(
        "engineering_changes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("number", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_on", sa.Date(), nullable=True),
        sa.Column("effectivity_note", sa.Text(), nullable=True),
        sa.Column("stock_disposition", sa.Text(), nullable=True),
        sa.Column("verification_note", sa.Text(), nullable=True),
        sa.Column("tasks_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')",
            name="ck_engineering_changes_priority",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'IN_REVIEW', 'RELEASED', 'CLOSED', 'CANCELLED')",
            name="ck_engineering_changes_status",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("number"),
    )
    op.create_index(
        op.f("ix_engineering_changes_owner_id"), "engineering_changes", ["owner_id"], unique=False
    )
    op.create_index(
        op.f("ix_engineering_changes_status"), "engineering_changes", ["status"], unique=False
    )
    op.create_table(
        "item_number_templates",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("part_pattern", sa.String(length=100), nullable=False),
        sa.Column("assembly_pattern", sa.String(length=100), nullable=False),
        sa.Column("part_next_value", sa.BigInteger(), nullable=False),
        sa.Column("assembly_next_value", sa.BigInteger(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_selected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "assembly_next_value > 0", name="ck_item_number_templates_assembly_positive"
        ),
        sa.CheckConstraint("part_next_value > 0", name="ck_item_number_templates_part_positive"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_index(
        "uq_item_number_templates_selected",
        "item_number_templates",
        [sa.literal_column("(1)")],
        unique=True,
        postgresql_where=sa.text("is_selected"),
    )
    op.create_table(
        "parts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("part_number", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "part_type",
            sa.String(length=32),
            server_default=sa.text("'PART'::character varying"),
            nullable=False,
        ),
        sa.Column("current_revision_id", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("part_type IN ('PART', 'ASSEMBLY')", name="ck_parts_part_type"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_parts_category"), "parts", ["category"], unique=False)
    op.create_index(
        "ix_parts_engineering_search_en",
        "parts",
        [
            sa.literal_column(
                "(((setweight(to_tsvector('english'::regconfig, COALESCE(part_number, ''::character varying)::text), 'A'::\"char\") || setweight(to_tsvector('english'::regconfig, COALESCE(name, ''::character varying)::text), 'A'::\"char\")) || setweight(to_tsvector('english'::regconfig, COALESCE(category, ''::character varying)::text), 'B'::\"char\")) || setweight(to_tsvector('english'::regconfig, COALESCE(description, ''::text)), 'B'::\"char\"))"
            )
        ],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(op.f("ix_parts_part_number"), "parts", ["part_number"], unique=True)
    op.create_index(op.f("ix_parts_part_type"), "parts", ["part_type"], unique=False)
    op.create_index(
        "ix_parts_search_vector",
        "parts",
        [
            sa.literal_column(
                "to_tsvector('simple'::regconfig, (((((part_number::text || ' '::text) || name::text) || ' '::text) || COALESCE(description, ''::text)) || ' '::text) || COALESCE(category, ''::character varying)::text)"
            )
        ],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(op.f("ix_parts_status"), "parts", ["status"], unique=False)
    op.create_index(
        "uq_parts_part_number_casefold",
        "parts",
        [sa.literal_column("lower(part_number::text)")],
        unique=True,
    )
    op.create_table(
        "ui_saved_views",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("settings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_id", "entity_type", "scope", "name", name="uq_ui_saved_view_owner"
        ),
    )
    op.create_index(
        "ix_ui_saved_views_scope_entity", "ui_saved_views", ["scope", "entity_type"], unique=False
    )
    op.create_index(
        "uq_ui_saved_view_shared_name",
        "ui_saved_views",
        ["entity_type", "name"],
        unique=True,
        postgresql_where=sa.text("scope = 'SHARED'"),
    )
    op.create_table(
        "user_notifications",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=True),
        sa.Column("details_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key"),
    )
    op.create_index(
        op.f("ix_user_notifications_created_at"), "user_notifications", ["created_at"], unique=False
    )
    op.create_index(
        op.f("ix_user_notifications_entity_id"), "user_notifications", ["entity_id"], unique=False
    )
    op.create_index(
        op.f("ix_user_notifications_kind"), "user_notifications", ["kind"], unique=False
    )
    op.create_index(
        op.f("ix_user_notifications_read_at"), "user_notifications", ["read_at"], unique=False
    )
    op.create_index(
        op.f("ix_user_notifications_user_id"), "user_notifications", ["user_id"], unique=False
    )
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
        sa.CheckConstraint(
            "role IN ('reader', 'designer', 'reviewer', 'administrator')", name="ck_user_roles_role"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "role"),
    )
    op.create_table(
        "ai_action_executions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("proposal_id", sa.UUID(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("executed_by", sa.UUID(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'SUCCEEDED', 'FAILED')", name="ck_ai_action_executions_status"
        ),
        sa.ForeignKeyConstraint(
            ["executed_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["ai_action_proposals.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_action_executions_idempotency_key"),
        "ai_action_executions",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_ai_action_executions_proposal_id"),
        "ai_action_executions",
        ["proposal_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_ai_action_executions_status"), "ai_action_executions", ["status"], unique=False
    )
    op.create_table(
        "ai_messages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("context_snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("response_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_ai_messages_role"),
        sa.ForeignKeyConstraint(["conversation_id"], ["ai_conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_messages_conversation_id"), "ai_messages", ["conversation_id"], unique=False
    )
    op.create_table(
        "ai_search_feedback",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("comment", sa.String(length=1000), nullable=True),
        sa.Column("interpretation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "category IN ('incorrect_interpretation', 'missing_result', 'irrelevant_result', 'other')",
            name="ck_ai_search_feedback_category",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(["session_id"], ["ai_search_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_search_feedback_category"), "ai_search_feedback", ["category"], unique=False
    )
    op.create_index(
        op.f("ix_ai_search_feedback_created_by"), "ai_search_feedback", ["created_by"], unique=False
    )
    op.create_index(
        op.f("ix_ai_search_feedback_session_id"), "ai_search_feedback", ["session_id"], unique=False
    )
    op.create_table(
        "approval_reviewer_group_members",
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["approval_reviewer_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "user_id"),
    )
    op.create_table(
        "attachments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("part_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("attachment_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "lifecycle_state",
            sa.String(length=16),
            server_default=sa.text("'ACTIVE'::character varying"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "attachment_type IN ('DRAWING', 'DOCUMENT', 'SPECIFICATION', 'IMAGE', 'SPREADSHEET', 'CERTIFICATE', 'OTHER')",
            name="ck_attachments_type",
        ),
        sa.CheckConstraint(
            "lifecycle_state IN ('ACTIVE', 'ARCHIVED')", name="ck_attachments_lifecycle"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["part_id"],
            ["parts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_attachments_attachment_type"), "attachments", ["attachment_type"], unique=False
    )
    op.create_index(
        op.f("ix_attachments_lifecycle_state"), "attachments", ["lifecycle_state"], unique=False
    )
    op.create_index(op.f("ix_attachments_part_id"), "attachments", ["part_id"], unique=False)
    op.create_table(
        "engineering_change_submissions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("change_id", sa.UUID(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_by", sa.UUID(), nullable=False),
        sa.Column("package_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.CheckConstraint(
            "(decision IS NULL AND decided_by IS NULL AND decided_at IS NULL AND decision_note IS NULL) OR (decision IS NOT NULL AND decision IN ('APPROVED', 'REJECTED') AND decided_by IS NOT NULL AND decided_at IS NOT NULL AND decision_note IS NOT NULL)",
            name="ck_engineering_change_package_decision",
        ),
        sa.ForeignKeyConstraint(
            ["change_id"],
            ["engineering_changes.id"],
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("change_id", "submitted_at", name="uq_engineering_change_submitted_at"),
    )
    op.create_table(
        "favorites",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id", "item_id"),
    )
    op.create_table(
        "recently_viewed_items",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("viewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id", "item_id"),
    )
    op.create_index(
        op.f("ix_recently_viewed_items_viewed_at"),
        "recently_viewed_items",
        ["viewed_at"],
        unique=False,
    )
    op.create_table(
        "revisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("part_id", sa.UUID(), nullable=False),
        sa.Column("revision_code", sa.String(length=50), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("cad_system", sa.String(length=100), nullable=False),
        sa.Column("native_format", sa.String(length=50), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("derived_metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("package_sha256", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column(
            "lifecycle_state",
            sa.String(length=24),
            server_default=sa.text("'WORKING'::character varying"),
            nullable=False,
        ),
        sa.Column(
            "metadata_status",
            sa.String(length=32),
            server_default=sa.text("'UNAVAILABLE'::character varying"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_by", sa.UUID(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_metadata_extraction_id", sa.UUID(), nullable=True),
        sa.CheckConstraint(
            "lifecycle_state IN ('WORKING', 'RELEASED', 'SUPERSEDED', 'OBSOLETE')",
            name="ck_revisions_lifecycle_state",
        ),
        sa.CheckConstraint(
            "metadata_status IN ('UNAVAILABLE', 'READY', 'PARTIAL', 'INVALID')",
            name="ck_revisions_metadata_status",
        ),
        sa.CheckConstraint(
            "state IN ('DRAFT', 'UPLOADING', 'VALIDATING', 'COMMITTED', 'PROCESSING', 'READY', 'READY_WITH_WARNINGS', 'FAILED')",
            name="ck_revisions_state",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["part_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["released_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("part_id", "revision_code", name="uq_revisions_part_code"),
    )
    op.create_index(
        "ix_revisions_engineering_search_en",
        "revisions",
        [sa.literal_column("to_tsvector('english'::regconfig, COALESCE(search_text, ''::text))")],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        op.f("ix_revisions_lifecycle_state"), "revisions", ["lifecycle_state"], unique=False
    )
    op.create_index(
        op.f("ix_revisions_metadata_status"), "revisions", ["metadata_status"], unique=False
    )
    op.create_index(
        op.f("ix_revisions_package_sha256"), "revisions", ["package_sha256"], unique=False
    )
    op.create_index(op.f("ix_revisions_part_id"), "revisions", ["part_id"], unique=False)
    op.create_index(
        "ix_revisions_search_vector",
        "revisions",
        [sa.literal_column("to_tsvector('simple'::regconfig, search_text)")],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(op.f("ix_revisions_state"), "revisions", ["state"], unique=False)
    op.create_table(
        "ai_documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("chunk_key", sa.String(length=512), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=255), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("revision_id", "chunk_key", name="uq_ai_documents_revision_chunk"),
    )
    op.create_index(
        "ix_ai_documents_content_fts",
        "ai_documents",
        [sa.literal_column("to_tsvector('english'::regconfig, content)")],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_ai_documents_embedding_hnsw",
        "ai_documents",
        ["embedding"],
        unique=False,
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_using="hnsw",
    )
    op.create_index(op.f("ix_ai_documents_item_id"), "ai_documents", ["item_id"], unique=False)
    op.create_index(
        op.f("ix_ai_documents_revision_id"), "ai_documents", ["revision_id"], unique=False
    )
    op.create_table(
        "ai_tool_executions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("tool_name", sa.String(length=100), nullable=False),
        sa.Column("arguments_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("result_summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('COMPLETED', 'FAILED')", name="ck_ai_tool_executions_status"
        ),
        sa.ForeignKeyConstraint(["message_id"], ["ai_messages.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_ai_tool_executions_message_id"), "ai_tool_executions", ["message_id"], unique=False
    )
    op.create_index(
        op.f("ix_ai_tool_executions_tool_name"), "ai_tool_executions", ["tool_name"], unique=False
    )
    op.create_table(
        "artifacts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("artifact_key", sa.UUID(), nullable=False),
        sa.Column("attachment_id", sa.UUID(), nullable=True),
        sa.Column("client_version_id", sa.UUID(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("artifact_type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("derived_from_artifact_id", sa.UUID(), nullable=True),
        sa.Column("generator", sa.String(length=100), nullable=True),
        sa.Column("generator_version", sa.String(length=100), nullable=True),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "classification != 'DERIVED' OR derived_from_artifact_id IS NOT NULL",
            name="ck_artifacts_derived_source",
        ),
        sa.CheckConstraint(
            "classification IN ('AUTHORITATIVE', 'DERIVED', 'EXTERNAL_REFERENCE')",
            name="ck_artifacts_classification",
        ),
        sa.CheckConstraint(
            "source IN ('USER', 'WORKER', 'IMPORT', 'SYSTEM')", name="ck_artifacts_source"
        ),
        sa.CheckConstraint(
            "state IN ('UPLOADING', 'READY', 'PROCESSING', 'FAILED', 'SUPERSEDED', 'CANCELLED', 'EXPIRED')",
            name="ck_artifacts_state",
        ),
        sa.CheckConstraint("generation >= 1", name="ck_artifacts_generation"),
        sa.ForeignKeyConstraint(
            ["attachment_id"],
            ["attachments.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["derived_from_artifact_id"],
            ["artifacts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("artifact_key", "generation", name="uq_artifacts_key_generation"),
    )
    op.create_index(op.f("ix_artifacts_artifact_key"), "artifacts", ["artifact_key"], unique=False)
    op.create_index(
        op.f("ix_artifacts_artifact_type"), "artifacts", ["artifact_type"], unique=False
    )
    op.create_index(
        op.f("ix_artifacts_attachment_id"), "artifacts", ["attachment_id"], unique=False
    )
    op.create_index(
        op.f("ix_artifacts_classification"), "artifacts", ["classification"], unique=False
    )
    op.create_index(
        op.f("ix_artifacts_client_version_id"), "artifacts", ["client_version_id"], unique=True
    )
    op.create_index(op.f("ix_artifacts_expires_at"), "artifacts", ["expires_at"], unique=False)
    op.create_index(op.f("ix_artifacts_source"), "artifacts", ["source"], unique=False)
    op.create_index(op.f("ix_artifacts_state"), "artifacts", ["state"], unique=False)
    op.create_table(
        "knowledge_sources",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_id", sa.UUID(), nullable=True),
        sa.Column("external_key", sa.String(length=255), nullable=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("lifecycle_state", sa.String(length=32), nullable=True),
        sa.Column("authority_rank", sa.Integer(), nullable=False),
        sa.Column("security_scope", sa.String(length=32), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=True),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("index_version", sa.String(length=32), nullable=False),
        sa.Column("is_stale", sa.Boolean(), nullable=False),
        sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "security_scope IN ('PUBLIC', 'ENGINEERING', 'PDM')",
            name="ck_knowledge_sources_security_scope",
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'SUPERSEDED', 'WITHDRAWN')", name="ck_knowledge_sources_status"
        ),
        sa.CheckConstraint(
            "authority_rank >= 0 AND authority_rank <= 100",
            name="ck_knowledge_sources_authority_rank",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_object_type",
            "source_object_id",
            "external_key",
            name="uq_knowledge_sources_identity",
        ),
    )
    op.create_index(
        op.f("ix_knowledge_sources_external_key"),
        "knowledge_sources",
        ["external_key"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_is_stale"), "knowledge_sources", ["is_stale"], unique=False
    )
    op.create_index(
        op.f("ix_knowledge_sources_item_id"), "knowledge_sources", ["item_id"], unique=False
    )
    op.create_index(
        op.f("ix_knowledge_sources_lifecycle_state"),
        "knowledge_sources",
        ["lifecycle_state"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_revision_id"), "knowledge_sources", ["revision_id"], unique=False
    )
    op.create_index(
        op.f("ix_knowledge_sources_security_scope"),
        "knowledge_sources",
        ["security_scope"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_source_object_id"),
        "knowledge_sources",
        ["source_object_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_source_object_type"),
        "knowledge_sources",
        ["source_object_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_sources_source_type"), "knowledge_sources", ["source_type"], unique=False
    )
    op.create_index(
        op.f("ix_knowledge_sources_status"), "knowledge_sources", ["status"], unique=False
    )
    op.create_table(
        "revision_comparisons",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("from_revision_id", sa.UUID(), nullable=False),
        sa.Column("to_revision_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("from_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("to_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("comparison_engine_version", sa.String(length=64), nullable=False),
        sa.Column("metadata_schema_version", sa.String(length=64), nullable=False),
        sa.Column("rules_version", sa.String(length=64), nullable=False),
        sa.Column(
            "requested_domains_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'PARTIAL', 'COMPLETED', 'FAILED', 'STALE')",
            name="ck_revision_comparisons_status",
        ),
        sa.CheckConstraint(
            "from_revision_id <> to_revision_id", name="ck_revision_comparisons_distinct_revisions"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["from_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["to_revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_revision_comparisons_cache_key"),
        "revision_comparisons",
        ["cache_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_revision_comparisons_from_revision_id"),
        "revision_comparisons",
        ["from_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_comparisons_item_id"), "revision_comparisons", ["item_id"], unique=False
    )
    op.create_index(
        op.f("ix_revision_comparisons_status"), "revision_comparisons", ["status"], unique=False
    )
    op.create_index(
        op.f("ix_revision_comparisons_to_revision_id"),
        "revision_comparisons",
        ["to_revision_id"],
        unique=False,
    )
    op.create_table(
        "revision_content_snapshots",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("commit_id", sa.UUID(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_revision_content_snapshots_sequence"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "revision_id", "sequence", name="uq_revision_content_snapshot_sequence"
        ),
    )
    op.create_index(
        op.f("ix_revision_content_snapshots_commit_id"),
        "revision_content_snapshots",
        ["commit_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_revision_content_snapshots_revision_id"),
        "revision_content_snapshots",
        ["revision_id"],
        unique=False,
    )
    op.create_table(
        "revision_relationships",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_revision_id", sa.UUID(), nullable=False),
        sa.Column("target_revision_id", sa.UUID(), nullable=True),
        sa.Column("target_item_id", sa.UUID(), nullable=True),
        sa.Column("relationship_type", sa.String(length=32), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "relationship_type IN ('SPECIFICATION', 'MATERIAL_SPEC', 'REFERENCE', 'TEST_PROCEDURE')",
            name="ck_revision_relationships_type",
        ),
        sa.CheckConstraint(
            "target_revision_id IS NOT NULL OR target_item_id IS NOT NULL",
            name="ck_revision_relationships_target",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["target_item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["target_revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_revision_id",
            "target_revision_id",
            "target_item_id",
            "relationship_type",
            name="uq_revision_relationships_target_type",
        ),
    )
    op.create_index(
        op.f("ix_revision_relationships_source_revision_id"),
        "revision_relationships",
        ["source_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_relationships_target_item_id"),
        "revision_relationships",
        ["target_item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_relationships_target_revision_id"),
        "revision_relationships",
        ["target_revision_id"],
        unique=False,
    )
    op.create_table(
        "artifact_files",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("artifact_id", sa.UUID(), nullable=True),
        sa.Column("content_blob_id", sa.UUID(), nullable=True),
        sa.Column("reference_name", sa.String(length=100), nullable=True),
        sa.Column("role", sa.String(length=24), nullable=True),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("required", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IS NULL OR role IN ('PRIMARY', 'SECONDARY', 'AUXILIARY')",
            name="ck_artifact_files_role",
        ),
        sa.CheckConstraint("byte_size >= 0", name="ck_artifact_files_byte_size"),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["artifacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["content_blob_id"],
            ["content_blobs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("artifact_id", "reference_name", name="uq_artifact_files_reference"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(
        op.f("ix_artifact_files_artifact_id"), "artifact_files", ["artifact_id"], unique=False
    )
    op.create_index(
        op.f("ix_artifact_files_content_blob_id"),
        "artifact_files",
        ["content_blob_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_artifact_files_revision_id"), "artifact_files", ["revision_id"], unique=False
    )
    op.create_index(
        "ix_artifacts_filename_search_en",
        "artifact_files",
        [
            sa.literal_column(
                "to_tsvector('english'::regconfig, COALESCE(original_filename, ''::character varying)::text)"
            )
        ],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_artifacts_verified_native_sha256",
        "artifact_files",
        ["sha256", "byte_size"],
        unique=False,
        postgresql_where=sa.text(
            "(((kind)::text = 'NATIVE'::text) AND ((state)::text = 'VERIFIED'::text))"
        ),
    )
    op.create_table(
        "bom_view_revisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("sequence", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_bom_view_revisions_sequence"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("revision_id", "sequence", name="uq_bom_view_revisions_sequence"),
        sa.UniqueConstraint("snapshot_id"),
    )
    op.create_index(
        op.f("ix_bom_view_revisions_revision_id"),
        "bom_view_revisions",
        ["revision_id"],
        unique=False,
    )
    op.create_table(
        "checkouts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("part_id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("base_snapshot_id", sa.UUID(), nullable=True),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("checkout_group_id", sa.UUID(), nullable=False),
        sa.Column("root_revision_id", sa.UUID(), nullable=True),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("scope IN ('SINGLE', 'STRUCTURE')", name="ck_checkouts_scope"),
        sa.ForeignKeyConstraint(
            ["base_snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["part_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["root_revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_checkouts_checkout_group_id"), "checkouts", ["checkout_group_id"], unique=False
    )
    op.create_index(op.f("ix_checkouts_expires_at"), "checkouts", ["expires_at"], unique=False)
    op.create_index(op.f("ix_checkouts_part_id"), "checkouts", ["part_id"], unique=False)
    op.create_index(op.f("ix_checkouts_revision_id"), "checkouts", ["revision_id"], unique=True)
    op.create_index(
        op.f("ix_checkouts_root_revision_id"), "checkouts", ["root_revision_id"], unique=False
    )
    op.create_index(
        "uq_checkouts_unversioned_item",
        "checkouts",
        ["part_id"],
        unique=True,
        postgresql_where=sa.text("(revision_id IS NULL)"),
    )
    op.create_table(
        "engineering_change_revisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("change_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("before_revision_id", sa.UUID(), nullable=True),
        sa.Column("after_revision_id", sa.UUID(), nullable=False),
        sa.Column("before_snapshot_id", sa.UUID(), nullable=True),
        sa.Column("after_snapshot_id", sa.UUID(), nullable=True),
        sa.Column("comparison_id", sa.UUID(), nullable=True),
        sa.Column("after_evidence_hash", sa.String(length=64), nullable=True),
        sa.Column("impact", sa.Text(), nullable=False),
        sa.Column("baseline_override_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "before_revision_id IS NULL OR before_revision_id <> after_revision_id",
            name="ck_engineering_change_revisions_distinct",
        ),
        sa.ForeignKeyConstraint(
            ["after_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["after_snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.ForeignKeyConstraint(
            ["before_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["before_snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.ForeignKeyConstraint(["change_id"], ["engineering_changes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["comparison_id"],
            ["revision_comparisons.id"],
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("change_id", "item_id", name="uq_engineering_change_revisions_item"),
    )
    op.create_index(
        op.f("ix_engineering_change_revisions_after_revision_id"),
        "engineering_change_revisions",
        ["after_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_engineering_change_revisions_change_id"),
        "engineering_change_revisions",
        ["change_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_engineering_change_revisions_item_id"),
        "engineering_change_revisions",
        ["item_id"],
        unique=False,
    )
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=False),
        sa.Column("section", sa.String(length=255), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.vector.VECTOR(dim=1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=255), nullable=True),
        sa.Column("location_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["knowledge_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "section", "ordinal", name="uq_knowledge_chunks_location"),
    )
    op.create_index(
        "ix_knowledge_chunks_content_fts",
        "knowledge_chunks",
        [sa.literal_column("to_tsvector('english'::regconfig, content)")],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        op.f("ix_knowledge_chunks_content_sha256"),
        "knowledge_chunks",
        ["content_sha256"],
        unique=False,
    )
    op.create_index(
        "ix_knowledge_chunks_embedding_hnsw",
        "knowledge_chunks",
        ["embedding"],
        unique=False,
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_using="hnsw",
    )
    op.create_index(
        op.f("ix_knowledge_chunks_source_id"), "knowledge_chunks", ["source_id"], unique=False
    )
    op.create_table(
        "knowledge_index_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_id", sa.UUID(), nullable=True),
        sa.Column("source_object_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_id", sa.UUID(), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED')",
            name="ck_knowledge_index_jobs_state",
        ),
        sa.ForeignKeyConstraint(["source_id"], ["knowledge_sources.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_knowledge_index_jobs_source_id"),
        "knowledge_index_jobs",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_index_jobs_source_object_id"),
        "knowledge_index_jobs",
        ["source_object_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_index_jobs_state"), "knowledge_index_jobs", ["state"], unique=False
    )
    op.create_table(
        "knowledge_relations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("from_source_id", sa.UUID(), nullable=False),
        sa.Column("to_source_id", sa.UUID(), nullable=False),
        sa.Column("relation_type", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["from_source_id"], ["knowledge_sources.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["to_source_id"], ["knowledge_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "from_source_id", "to_source_id", "relation_type", name="uq_knowledge_relations_edge"
        ),
    )
    op.create_index(
        op.f("ix_knowledge_relations_from_source_id"),
        "knowledge_relations",
        ["from_source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_relations_relation_type"),
        "knowledge_relations",
        ["relation_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_knowledge_relations_to_source_id"),
        "knowledge_relations",
        ["to_source_id"],
        unique=False,
    )
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column(
            "stage",
            sa.String(length=32),
            server_default=sa.text("'QUEUED'::character varying"),
            nullable=False,
        ),
        sa.Column("progress_percent", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("converter_version", sa.String(length=64), nullable=True),
        sa.Column("cache_key", sa.String(length=128), nullable=True),
        sa.Column("diagnostics_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED')",
            name="ck_processing_jobs_state",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        op.f("ix_processing_jobs_cache_key"), "processing_jobs", ["cache_key"], unique=False
    )
    op.create_index(
        op.f("ix_processing_jobs_revision_id"), "processing_jobs", ["revision_id"], unique=False
    )
    op.create_index(
        op.f("ix_processing_jobs_snapshot_id"), "processing_jobs", ["snapshot_id"], unique=False
    )
    op.create_index(op.f("ix_processing_jobs_state"), "processing_jobs", ["state"], unique=False)
    op.create_table(
        "revision_approval_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("reviewer_group_id", sa.UUID(), nullable=True),
        sa.Column("reviewer_group_name", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column("policy_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("required_approvals", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_comment", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.UUID(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decision_comment", sa.Text(), nullable=True),
        sa.Column("warnings_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'WITHDRAWN', 'STALE', 'EXPIRED')",
            name="ck_revision_approval_requests_status",
        ),
        sa.CheckConstraint(
            "decided_by IS NULL OR decided_by != requested_by",
            name="ck_revision_approval_requests_separation_of_duties",
        ),
        sa.CheckConstraint(
            "required_approvals BETWEEN 1 AND 5",
            name="ck_revision_approval_requests_required_approvals",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_group_id"],
            ["approval_reviewer_groups.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_revision_approval_requests_due_at"),
        "revision_approval_requests",
        ["due_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_approval_requests_revision_id"),
        "revision_approval_requests",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_approval_requests_snapshot_id"),
        "revision_approval_requests",
        ["snapshot_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_approval_requests_status"),
        "revision_approval_requests",
        ["status"],
        unique=False,
    )
    op.create_index(
        "uq_revision_approval_requests_pending",
        "revision_approval_requests",
        ["revision_id"],
        unique=True,
        postgresql_where=sa.text("((status)::text = 'PENDING'::text)"),
    )
    op.create_table(
        "revision_artifact_relations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("artifact_id", sa.UUID(), nullable=False),
        sa.Column("relation_type", sa.String(length=32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "relation_type IN ('SPECIFICATION', 'REFERENCE', 'DRAWING', 'REPRESENTATION', 'THUMBNAIL', 'ANALYSIS', 'ATTACHMENT')",
            name="ck_revision_artifact_relations_type",
        ),
        sa.CheckConstraint("sequence >= 0", name="ck_revision_artifact_relations_sequence"),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["artifacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "revision_id", "artifact_id", "relation_type", name="uq_revision_artifact_relation"
        ),
    )
    op.create_index(
        op.f("ix_revision_artifact_relations_artifact_id"),
        "revision_artifact_relations",
        ["artifact_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_artifact_relations_relation_type"),
        "revision_artifact_relations",
        ["relation_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_artifact_relations_revision_id"),
        "revision_artifact_relations",
        ["revision_id"],
        unique=False,
    )
    op.create_table(
        "revision_comparison_domains",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("comparison_id", sa.UUID(), nullable=False),
        sa.Column("domain", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("engine_version", sa.String(length=64), nullable=False),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("result_hash", sa.String(length=64), nullable=False),
        sa.Column("change_count", sa.Integer(), nullable=False),
        sa.Column("warnings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'UNCHANGED', 'UNSUPPORTED', 'FAILED')",
            name="ck_revision_comparison_domains_status",
        ),
        sa.ForeignKeyConstraint(["comparison_id"], ["revision_comparisons.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("comparison_id", "domain", name="uq_revision_comparison_domains_name"),
    )
    op.create_index(
        op.f("ix_revision_comparison_domains_comparison_id"),
        "revision_comparison_domains",
        ["comparison_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_comparison_domains_domain"),
        "revision_comparison_domains",
        ["domain"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_comparison_domains_status"),
        "revision_comparison_domains",
        ["status"],
        unique=False,
    )
    op.create_table(
        "revision_comparison_explanations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("comparison_id", sa.UUID(), nullable=False),
        sa.Column("comparison_result_hash", sa.String(length=64), nullable=False),
        sa.Column("level", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("contract_version", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=128), nullable=False),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "cited_change_keys_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("cited_source_ids_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("warnings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "level IN ('QUICK', 'ENGINEERING', 'DETAILED')", name="ck_comparison_explanations_level"
        ),
        sa.CheckConstraint(
            "mode IN ('AI', 'DETERMINISTIC')", name="ck_comparison_explanations_mode"
        ),
        sa.ForeignKeyConstraint(["comparison_id"], ["revision_comparisons.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_revision_comparison_explanations_cache_key"),
        "revision_comparison_explanations",
        ["cache_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_revision_comparison_explanations_comparison_id"),
        "revision_comparison_explanations",
        ["comparison_id"],
        unique=False,
    )
    op.create_table(
        "staging_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("client_staging_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "operation",
            sa.String(length=32),
            server_default=sa.text("'CREATE_ITEM'::character varying"),
            nullable=False,
        ),
        sa.Column("snapshot_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("base_revision_id", sa.UUID(), nullable=True),
        sa.Column("base_snapshot_id", sa.UUID(), nullable=True),
        sa.Column("package_sha256", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "proposal_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("commit_id", sa.UUID(), nullable=True),
        sa.Column(
            "result_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "operation IN ('CREATE_ITEM', 'CREATE_REVISION', 'EDIT_ITEM_REVISION', 'ADD_ARTIFACT', 'CHECKIN_REVISION', 'CHECKIN_STRUCTURE', 'EDIT_ITEM_ATTACHMENT', 'EDIT_REVISION_ATTACHMENT')",
            name="ck_staging_sessions_operation",
        ),
        sa.CheckConstraint(
            "status IN ('HASHED', 'METADATA_READY', 'REVIEW_REQUIRED', 'APPROVED', 'PREPARING', 'READY_TO_COMMIT', 'COMMITTING', 'COMPLETED', 'FAILED', 'CANCELLED', 'PROMOTED')",
            name="ck_staging_sessions_status",
        ),
        sa.CheckConstraint("snapshot_version >= 1", name="ck_staging_sessions_snapshot_version"),
        sa.ForeignKeyConstraint(
            ["base_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["base_snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_staging_id"),
        sa.UniqueConstraint("commit_id"),
    )
    op.create_index(
        op.f("ix_staging_sessions_base_revision_id"),
        "staging_sessions",
        ["base_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_staging_sessions_operation"), "staging_sessions", ["operation"], unique=False
    )
    op.create_index(
        op.f("ix_staging_sessions_package_sha256"),
        "staging_sessions",
        ["package_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_staging_sessions_status"), "staging_sessions", ["status"], unique=False
    )
    op.create_table(
        "additional_file_stages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("client_staging_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("task_id", sa.UUID(), nullable=True),
        sa.Column("attachment_id", sa.UUID(), nullable=True),
        sa.Column("base_version_id", sa.UUID(), nullable=True),
        sa.Column("content_blob_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("duplicate_action", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("attachment_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column("commit_id", sa.UUID(), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('CREATE', 'NEW_VERSION', 'REMOVE')", name="ck_additional_file_stage_action"
        ),
        sa.CheckConstraint(
            "duplicate_action IN ('UPLOAD', 'REUSE_EXISTING')",
            name="ck_additional_file_stage_duplicate_action",
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'READY', 'COMPLETED', 'CANCELLED')",
            name="ck_additional_file_stage_status",
        ),
        sa.CheckConstraint("byte_size > 0", name="ck_additional_file_stage_byte_size"),
        sa.ForeignKeyConstraint(
            ["attachment_id"],
            ["attachments.id"],
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id"],
            ["artifacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["content_blob_id"],
            ["content_blobs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["staging_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_staging_id"),
        sa.UniqueConstraint("commit_id"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(
        op.f("ix_additional_file_stages_attachment_id"),
        "additional_file_stages",
        ["attachment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_additional_file_stages_item_id"),
        "additional_file_stages",
        ["item_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_additional_file_stages_revision_id"),
        "additional_file_stages",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_additional_file_stages_sha256"), "additional_file_stages", ["sha256"], unique=False
    )
    op.create_index(
        op.f("ix_additional_file_stages_status"), "additional_file_stages", ["status"], unique=False
    )
    op.create_index(
        op.f("ix_additional_file_stages_task_id"),
        "additional_file_stages",
        ["task_id"],
        unique=False,
    )
    op.create_table(
        "attachment_checkouts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("attachment_id", sa.UUID(), nullable=True),
        sa.Column("base_version_id", sa.UUID(), nullable=True),
        sa.Column("revision_id", sa.UUID(), nullable=True),
        sa.Column("task_id", sa.UUID(), nullable=True),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["attachment_id"],
            ["attachments.id"],
        ),
        sa.ForeignKeyConstraint(
            ["base_version_id"],
            ["artifacts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["parts.id"],
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["staging_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_attachment_checkouts_attachment_id"),
        "attachment_checkouts",
        ["attachment_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_attachment_checkouts_expires_at"),
        "attachment_checkouts",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_attachment_checkouts_item_id"), "attachment_checkouts", ["item_id"], unique=False
    )
    op.create_index(
        op.f("ix_attachment_checkouts_revision_id"),
        "attachment_checkouts",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_attachment_checkouts_task_id"), "attachment_checkouts", ["task_id"], unique=False
    )
    op.create_index(
        "uq_attachment_checkouts_item_create",
        "attachment_checkouts",
        ["item_id"],
        unique=True,
        postgresql_where=sa.text("(attachment_id IS NULL)"),
    )
    op.create_table(
        "bom_lines",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("bom_view_revision_id", sa.UUID(), nullable=False),
        sa.Column("parent_revision_id", sa.UUID(), nullable=False),
        sa.Column("child_revision_id", sa.UUID(), nullable=False),
        sa.Column("occurrence_key", sa.String(length=255), nullable=False),
        sa.Column(
            "source_reference",
            sa.String(length=500),
            server_default=sa.text("''::character varying"),
            nullable=False,
        ),
        sa.Column("reference_designator", sa.String(length=255), nullable=True),
        sa.Column(
            "transform",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_suppressed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_visible", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "properties_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("quantity", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("sequence", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_bom_lines_quantity"),
        sa.CheckConstraint("sequence >= 0", name="ck_bom_lines_sequence"),
        sa.ForeignKeyConstraint(
            ["bom_view_revision_id"], ["bom_view_revisions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["child_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["parent_revision_id"],
            ["revisions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "bom_view_revision_id",
            "parent_revision_id",
            "occurrence_key",
            name="uq_bom_lines_occurrence",
        ),
    )
    op.create_index(
        op.f("ix_bom_lines_bom_view_revision_id"),
        "bom_lines",
        ["bom_view_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_bom_lines_child_revision_id"), "bom_lines", ["child_revision_id"], unique=False
    )
    op.create_index(
        op.f("ix_bom_lines_parent_revision_id"), "bom_lines", ["parent_revision_id"], unique=False
    )
    op.create_table(
        "cad_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("source_artifact_id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("workspace_key", sa.String(length=1024), nullable=False),
        sa.Column("lock_version", sa.Integer(), nullable=False),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('CREATED', 'OPENING', 'READY', 'EXECUTING', 'VERIFYING', 'READY_TO_REVIEW', 'COMMITTED', 'FAILED', 'DISCARDED', 'CANCELLED', 'EXPIRED')",
            name="ck_cad_sessions_status",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_artifact_id"],
            ["artifact_files.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_key"),
    )
    op.create_index(
        op.f("ix_cad_sessions_expires_at"), "cad_sessions", ["expires_at"], unique=False
    )
    op.create_index(op.f("ix_cad_sessions_owner_id"), "cad_sessions", ["owner_id"], unique=False)
    op.create_index(
        op.f("ix_cad_sessions_revision_id"), "cad_sessions", ["revision_id"], unique=False
    )
    op.create_index(
        op.f("ix_cad_sessions_source_artifact_id"),
        "cad_sessions",
        ["source_artifact_id"],
        unique=False,
    )
    op.create_index(op.f("ix_cad_sessions_status"), "cad_sessions", ["status"], unique=False)
    op.create_index(op.f("ix_cad_sessions_worker_id"), "cad_sessions", ["worker_id"], unique=False)
    op.create_index(
        "uq_cad_sessions_active_revision",
        "cad_sessions",
        ["revision_id"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('CREATED', 'OPENING', 'READY', 'EXECUTING', 'VERIFYING', 'READY_TO_REVIEW')"
        ),
    )
    op.create_table(
        "download_bundles",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=True),
        sa.Column("processing_job_id", sa.UUID(), nullable=False),
        sa.Column("artifact_id", sa.UUID(), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("source_signature", sa.String(length=64), nullable=True),
        sa.Column(
            "revision_snapshots_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "workspace_state",
            sa.String(length=32),
            server_default=sa.text("'ACTIVE'::character varying"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "state IN ('PENDING', 'RUNNING', 'READY', 'FAILED')", name="ck_download_bundles_state"
        ),
        sa.CheckConstraint(
            "workspace_state IN ('ACTIVE', 'ARCHIVED', 'REMOVED')",
            name="ck_download_bundles_workspace_state",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["artifact_files.id"],
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["processing_job_id"],
            ["processing_jobs.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("processing_job_id"),
    )
    op.create_index(
        op.f("ix_download_bundles_revision_id"), "download_bundles", ["revision_id"], unique=False
    )
    op.create_index(
        op.f("ix_download_bundles_snapshot_id"), "download_bundles", ["snapshot_id"], unique=False
    )
    op.create_index(
        op.f("ix_download_bundles_source_signature"),
        "download_bundles",
        ["source_signature"],
        unique=False,
    )
    op.create_index(op.f("ix_download_bundles_state"), "download_bundles", ["state"], unique=False)
    op.create_index(
        op.f("ix_download_bundles_workspace_state"),
        "download_bundles",
        ["workspace_state"],
        unique=False,
    )
    op.create_table(
        "duplicate_checks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_revision_id", sa.UUID(), nullable=True),
        sa.Column("source_staging_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("algorithm_version", sa.String(length=64), nullable=False),
        sa.Column("candidate_count_before_filter", sa.Integer(), nullable=False),
        sa.Column("candidate_count_after_filter", sa.Integer(), nullable=False),
        sa.Column("exact_match_found", sa.Boolean(), nullable=False),
        sa.Column(
            "total_duration_ms",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "metadata_duration_ms",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "vector_duration_ms",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "ai_duration_ms",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('COMPLETED', 'FAILED')", name="ck_duplicate_checks_status"),
        sa.CheckConstraint(
            "(source_revision_id IS NOT NULL) <> (source_staging_id IS NOT NULL)",
            name="ck_duplicate_checks_one_source",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["source_staging_id"],
            ["staging_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_duplicate_checks_source_revision_id"),
        "duplicate_checks",
        ["source_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_duplicate_checks_source_staging_id"),
        "duplicate_checks",
        ["source_staging_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_duplicate_checks_status"), "duplicate_checks", ["status"], unique=False
    )
    op.create_table(
        "metadata_extractions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=True),
        sa.Column("raw_artifact_id", sa.UUID(), nullable=True),
        sa.Column("schema_version", sa.String(length=32), nullable=False),
        sa.Column("worker_type", sa.String(length=100), nullable=False),
        sa.Column("worker_version", sa.String(length=100), nullable=False),
        sa.Column("source_system", sa.String(length=100), nullable=False),
        sa.Column("source_system_version", sa.String(length=512), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "derived_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.String(length=32),
            server_default=sa.text("'unknown'::character varying"),
            nullable=False,
        ),
        sa.Column("material", sa.String(length=255), nullable=True),
        sa.Column(
            "bbox_x_mm", sa.Float(), server_default=sa.text("'0'::double precision"), nullable=False
        ),
        sa.Column(
            "bbox_y_mm", sa.Float(), server_default=sa.text("'0'::double precision"), nullable=False
        ),
        sa.Column(
            "bbox_z_mm", sa.Float(), server_default=sa.text("'0'::double precision"), nullable=False
        ),
        sa.Column(
            "bbox_min_mm",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "bbox_mid_mm",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "bbox_max_mm",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "volume_mm3",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column(
            "surface_area_mm2",
            sa.Float(),
            server_default=sa.text("'0'::double precision"),
            nullable=False,
        ),
        sa.Column("mass_kg", sa.Float(), nullable=True),
        sa.Column("density_kg_m3", sa.Float(), nullable=True),
        sa.Column("hole_diameter_min_mm", sa.Float(), nullable=True),
        sa.Column("hole_diameter_max_mm", sa.Float(), nullable=True),
        sa.Column("drawing_count", sa.Integer(), nullable=True),
        sa.Column("tolerance_count", sa.Integer(), nullable=True),
        sa.Column("instance_count", sa.Integer(), nullable=True),
        sa.Column("solid_count", sa.Integer(), nullable=True),
        sa.Column("face_count", sa.Integer(), nullable=True),
        sa.Column("edge_count", sa.Integer(), nullable=True),
        sa.Column("hole_count", sa.Integer(), nullable=True),
        sa.Column("fillet_count", sa.Integer(), nullable=True),
        sa.Column("chamfer_count", sa.Integer(), nullable=True),
        sa.Column("extrusion_count", sa.Integer(), nullable=True),
        sa.Column("revolution_count", sa.Integer(), nullable=True),
        sa.Column("pocket_count", sa.Integer(), nullable=True),
        sa.Column("pattern_count", sa.Integer(), nullable=True),
        sa.Column("thread_count", sa.Integer(), nullable=True),
        sa.Column("warnings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("errors_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('READY', 'PARTIAL', 'INVALID')", name="ck_metadata_extractions_status"
        ),
        sa.ForeignKeyConstraint(
            ["raw_artifact_id"],
            ["artifact_files.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_metadata_extractions_bbox_max_mm"),
        "metadata_extractions",
        ["bbox_max_mm"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_chamfer_count",
        "metadata_extractions",
        ["chamfer_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_density_kg_m3",
        "metadata_extractions",
        ["density_kg_m3"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_drawing_count",
        "metadata_extractions",
        ["drawing_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_engineering_search_en",
        "metadata_extractions",
        [
            sa.literal_column(
                "to_tsvector('english'::regconfig, (metadata_json::text || ' '::text) || derived_json::text)"
            )
        ],
        unique=False,
        postgresql_using="gin",
    )
    op.create_index(
        "ix_metadata_extractions_extrusion_count",
        "metadata_extractions",
        ["extrusion_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_fillet_count",
        "metadata_extractions",
        ["fillet_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_hole_count", "metadata_extractions", ["hole_count"], unique=False
    )
    op.create_index(
        "ix_metadata_extractions_hole_diameter_max_mm",
        "metadata_extractions",
        ["hole_diameter_max_mm"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_hole_diameter_min_mm",
        "metadata_extractions",
        ["hole_diameter_min_mm"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_instance_count",
        "metadata_extractions",
        ["instance_count"],
        unique=False,
    )
    op.create_index(
        op.f("ix_metadata_extractions_kind"), "metadata_extractions", ["kind"], unique=False
    )
    op.create_index(
        op.f("ix_metadata_extractions_material"), "metadata_extractions", ["material"], unique=False
    )
    op.create_index(
        "ix_metadata_extractions_pattern_count",
        "metadata_extractions",
        ["pattern_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_pocket_count",
        "metadata_extractions",
        ["pocket_count"],
        unique=False,
    )
    op.create_index(
        op.f("ix_metadata_extractions_revision_id"),
        "metadata_extractions",
        ["revision_id"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_revolution_count",
        "metadata_extractions",
        ["revolution_count"],
        unique=False,
    )
    op.create_index(
        op.f("ix_metadata_extractions_snapshot_id"),
        "metadata_extractions",
        ["snapshot_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_metadata_extractions_status"), "metadata_extractions", ["status"], unique=False
    )
    op.create_index(
        "ix_metadata_extractions_thread_count",
        "metadata_extractions",
        ["thread_count"],
        unique=False,
    )
    op.create_index(
        "ix_metadata_extractions_tolerance_count",
        "metadata_extractions",
        ["tolerance_count"],
        unique=False,
    )
    op.create_index(
        op.f("ix_metadata_extractions_volume_mm3"),
        "metadata_extractions",
        ["volume_mm3"],
        unique=False,
    )
    op.create_table(
        "revision_approval_decisions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("approval_request_id", sa.UUID(), nullable=False),
        sa.Column("decision", sa.String(length=24), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("warnings_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.UUID(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "decision IN ('APPROVED', 'REJECTED')", name="ck_revision_approval_decisions_decision"
        ),
        sa.ForeignKeyConstraint(
            ["approval_request_id"], ["revision_approval_requests.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "approval_request_id", "decided_by", name="uq_revision_approval_decisions_reviewer"
        ),
    )
    op.create_index(
        op.f("ix_revision_approval_decisions_approval_request_id"),
        "revision_approval_decisions",
        ["approval_request_id"],
        unique=False,
    )
    op.create_table(
        "revision_comparison_changes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("domain_id", sa.UUID(), nullable=False),
        sa.Column("change_key", sa.String(length=512), nullable=False),
        sa.Column("change_type", sa.String(length=32), nullable=False),
        sa.Column("property_path", sa.String(length=512), nullable=False),
        sa.Column("old_value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("new_value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("delta", sa.Float(), nullable=True),
        sa.Column("percent_change", sa.Float(), nullable=True),
        sa.Column("significance", sa.String(length=32), nullable=False),
        sa.Column("categories_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("provenance", sa.String(length=32), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "change_type IN ('ADDED', 'REMOVED', 'MODIFIED', 'UNCHANGED', 'MOVED', 'RENAMED', 'REPLACED', 'UNKNOWN')",
            name="ck_revision_comparison_changes_type",
        ),
        sa.CheckConstraint(
            "significance IN ('INFO', 'MINOR', 'MODERATE', 'MAJOR', 'CRITICAL')",
            name="ck_revision_comparison_changes_significance",
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name="ck_revision_comparison_changes_confidence"
        ),
        sa.ForeignKeyConstraint(
            ["domain_id"], ["revision_comparison_domains.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("domain_id", "change_key", name="uq_revision_comparison_changes_key"),
    )
    op.create_index(
        op.f("ix_revision_comparison_changes_change_type"),
        "revision_comparison_changes",
        ["change_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_comparison_changes_domain_id"),
        "revision_comparison_changes",
        ["domain_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_revision_comparison_changes_significance"),
        "revision_comparison_changes",
        ["significance"],
        unique=False,
    )
    op.create_table(
        "revision_content_snapshot_artifacts",
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("relation_id", sa.UUID(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.CheckConstraint("sequence >= 0", name="ck_snapshot_artifacts_sequence"),
        sa.ForeignKeyConstraint(
            ["relation_id"],
            ["revision_artifact_relations.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("snapshot_id", "relation_id"),
    )
    op.create_table(
        "revision_releases",
        sa.Column("revision_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_id", sa.UUID(), nullable=False),
        sa.Column("approval_id", sa.UUID(), nullable=True),
        sa.Column("change_id", sa.UUID(), nullable=True),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["revision_approval_requests.id"],
        ),
        sa.ForeignKeyConstraint(
            ["change_id"],
            ["engineering_changes.id"],
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["revision_content_snapshots.id"],
        ),
        sa.PrimaryKeyConstraint("revision_id"),
    )
    op.create_table(
        "staging_files",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("staging_id", sa.UUID(), nullable=False),
        sa.Column("logical_path", sa.String(length=1024), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "mime_type",
            sa.String(length=255),
            server_default=sa.text("'application/octet-stream'::character varying"),
            nullable=False,
        ),
        sa.Column("storage_key", sa.String(length=1024), nullable=False),
        sa.Column(
            "state",
            sa.String(length=32),
            server_default=sa.text("'PENDING'::character varying"),
            nullable=False,
        ),
        sa.CheckConstraint("state IN ('PENDING', 'VERIFIED')", name="ck_staging_files_state"),
        sa.ForeignKeyConstraint(
            ["staging_id"],
            ["staging_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("staging_id", "logical_path", name="uq_staging_files_logical_path"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(op.f("ix_staging_files_sha256"), "staging_files", ["sha256"], unique=False)
    op.create_index(
        op.f("ix_staging_files_staging_id"), "staging_files", ["staging_id"], unique=False
    )
    op.create_index(op.f("ix_staging_files_state"), "staging_files", ["state"], unique=False)
    op.create_table(
        "validation_runs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("staging_id", sa.UUID(), nullable=False),
        sa.Column("snapshot_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("run_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("report_hash", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("validator_states_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('READY', 'READY_WITH_WARNINGS', 'BLOCKED', 'ERROR')",
            name="ck_validation_runs_status",
        ),
        sa.CheckConstraint("snapshot_version >= 1", name="ck_validation_runs_snapshot_version"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["staging_id"],
            ["staging_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("staging_id", "run_number", name="uq_validation_runs_staging_number"),
    )
    op.create_index(
        op.f("ix_validation_runs_report_hash"), "validation_runs", ["report_hash"], unique=False
    )
    op.create_index(
        op.f("ix_validation_runs_staging_id"), "validation_runs", ["staging_id"], unique=False
    )
    op.create_index(op.f("ix_validation_runs_status"), "validation_runs", ["status"], unique=False)
    op.create_table(
        "cad_commit_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("revision_code", sa.String(length=50), nullable=False),
        sa.Column("state_token", sa.String(length=64), nullable=False),
        sa.Column("preview_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("requested_by", sa.UUID(), nullable=False),
        sa.Column("confirmed_by", sa.UUID(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("committed_revision_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING', 'COMMITTED', 'CANCELLED', 'EXPIRED', 'STALE', 'FAILED')",
            name="ck_cad_commit_plans_status",
        ),
        sa.ForeignKeyConstraint(
            ["committed_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["cad_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_cad_commit_plans_expires_at"), "cad_commit_plans", ["expires_at"], unique=False
    )
    op.create_index(
        op.f("ix_cad_commit_plans_idempotency_key"),
        "cad_commit_plans",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_cad_commit_plans_session_id"), "cad_commit_plans", ["session_id"], unique=False
    )
    op.create_index(
        op.f("ix_cad_commit_plans_state_token"), "cad_commit_plans", ["state_token"], unique=False
    )
    op.create_index(
        op.f("ix_cad_commit_plans_status"), "cad_commit_plans", ["status"], unique=False
    )
    op.create_table(
        "cad_operation_plans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("risk", sa.String(length=16), nullable=False),
        sa.Column("operation", sa.String(length=100), nullable=False),
        sa.Column("target_id", sa.String(length=255), nullable=False),
        sa.Column("parameter", sa.String(length=100), nullable=False),
        sa.Column("expected_value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("new_value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unit", sa.String(length=16), nullable=True),
        sa.Column("preview_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("state_token", sa.String(length=64), nullable=False),
        sa.Column("requested_by", sa.UUID(), nullable=False),
        sa.Column("confirmed_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "operation IN ('feature.parameter.set_value', 'sketch.constraint.set_value', 'material.set', 'sketch.create', 'feature.create_pad', 'feature.create_pocket', 'feature.create_hole', 'feature.create_fillet')",
            name="ck_cad_operation_plans_operation",
        ),
        sa.CheckConstraint("risk IN ('MEDIUM')", name="ck_cad_operation_plans_risk"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'CONFIRMED', 'EXECUTING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED', 'STALE')",
            name="ck_cad_operation_plans_status",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["cad_sessions.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_cad_operation_plans_expires_at"),
        "cad_operation_plans",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cad_operation_plans_session_id"),
        "cad_operation_plans",
        ["session_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cad_operation_plans_state_token"),
        "cad_operation_plans",
        ["state_token"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cad_operation_plans_status"), "cad_operation_plans", ["status"], unique=False
    )
    op.create_table(
        "duplicate_candidates",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("duplicate_check_id", sa.UUID(), nullable=False),
        sa.Column("candidate_revision_id", sa.UUID(), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("score_breakdown_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reasons_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("differences_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("recommended_action", sa.String(length=32), nullable=False),
        sa.Column("ai_result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["candidate_revision_id"],
            ["revisions.id"],
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_check_id"],
            ["duplicate_checks.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "duplicate_check_id",
            "candidate_revision_id",
            name="uq_duplicate_candidates_check_revision",
        ),
    )
    op.create_index(
        op.f("ix_duplicate_candidates_candidate_revision_id"),
        "duplicate_candidates",
        ["candidate_revision_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_duplicate_candidates_classification"),
        "duplicate_candidates",
        ["classification"],
        unique=False,
    )
    op.create_index(
        op.f("ix_duplicate_candidates_duplicate_check_id"),
        "duplicate_candidates",
        ["duplicate_check_id"],
        unique=False,
    )
    op.create_table(
        "validation_ai_analyses",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("validation_run_id", sa.UUID(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=255), nullable=True),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("warnings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('AI', 'DETERMINISTIC')", name="ck_validation_ai_mode"),
        sa.ForeignKeyConstraint(["validation_run_id"], ["validation_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_validation_ai_analyses_cache_key"),
        "validation_ai_analyses",
        ["cache_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_validation_ai_analyses_validation_run_id"),
        "validation_ai_analyses",
        ["validation_run_id"],
        unique=False,
    )
    op.create_table(
        "validation_findings",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("validation_run_id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("blocking", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("source_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("location_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("details_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("actions_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "severity IN ('INFO', 'WARNING', 'ERROR', 'CRITICAL')",
            name="ck_validation_findings_severity",
        ),
        sa.CheckConstraint(
            "state IN ('ACTIVE', 'RESOLVED', 'IGNORED', 'SUPERSEDED')",
            name="ck_validation_findings_state",
        ),
        sa.ForeignKeyConstraint(["validation_run_id"], ["validation_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_validation_findings_blocking"), "validation_findings", ["blocking"], unique=False
    )
    op.create_index(
        op.f("ix_validation_findings_category"), "validation_findings", ["category"], unique=False
    )
    op.create_index(
        op.f("ix_validation_findings_code"), "validation_findings", ["code"], unique=False
    )
    op.create_index(
        op.f("ix_validation_findings_severity"), "validation_findings", ["severity"], unique=False
    )
    op.create_index(
        op.f("ix_validation_findings_state"), "validation_findings", ["state"], unique=False
    )
    op.create_index(
        op.f("ix_validation_findings_validation_run_id"),
        "validation_findings",
        ["validation_run_id"],
        unique=False,
    )
    op.create_table(
        "cad_executions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("plan_id", sa.UUID(), nullable=False),
        sa.Column("processing_job_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')",
            name="ck_cad_executions_status",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["cad_operation_plans.id"],
        ),
        sa.ForeignKeyConstraint(
            ["processing_job_id"],
            ["processing_jobs.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_cad_executions_idempotency_key"),
        "cad_executions",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(op.f("ix_cad_executions_plan_id"), "cad_executions", ["plan_id"], unique=True)
    op.create_index(
        op.f("ix_cad_executions_processing_job_id"),
        "cad_executions",
        ["processing_job_id"],
        unique=True,
    )
    op.create_index(op.f("ix_cad_executions_status"), "cad_executions", ["status"], unique=False)
    op.create_table(
        "duplicate_feedback",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("duplicate_check_id", sa.UUID(), nullable=False),
        sa.Column("candidate_id", sa.UUID(), nullable=True),
        sa.Column("user_decision", sa.String(length=32), nullable=False),
        sa.Column("system_classification", sa.String(length=32), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "user_decision IN ('USE_EXISTING', 'CREATE_NEW', 'NOT_DUPLICATE')",
            name="ck_duplicate_feedback_decision",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_id"],
            ["duplicate_candidates.id"],
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_check_id"],
            ["duplicate_checks.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_duplicate_feedback_candidate_id"),
        "duplicate_feedback",
        ["candidate_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_duplicate_feedback_duplicate_check_id"),
        "duplicate_feedback",
        ["duplicate_check_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_duplicate_feedback_user_decision"),
        "duplicate_feedback",
        ["user_decision"],
        unique=False,
    )
    op.create_table(
        "validation_finding_actions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("finding_id", sa.UUID(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("comment", sa.String(length=500), nullable=True),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('ACKNOWLEDGED')", name="ck_validation_finding_actions_action"
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(["finding_id"], ["validation_findings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_validation_finding_actions_finding_id"),
        "validation_finding_actions",
        ["finding_id"],
        unique=True,
    )

    # Foreign keys that close reference cycles are added once every table exists.
    op.create_foreign_key(
        "fk_parts_current_revision", "parts", "revisions", ["current_revision_id"], ["id"]
    )
    op.create_foreign_key(
        "fk_revisions_current_metadata_extraction",
        "revisions",
        "metadata_extractions",
        ["current_metadata_extraction_id"],
        ["id"],
    )

    # Fresh-install data previously seeded by modelryx.initialize_database.
    op.execute(
        "INSERT INTO item_number_templates (id, name, part_pattern, assembly_pattern, "
        "part_next_value, assembly_next_value, is_enabled, is_selected) VALUES "
        "(gen_random_uuid(), 'Default numbering', 'PART-{sequence:06d}', "
        "'ASM-{sequence:06d}', 1, 1, true, true)"
    )
    op.execute(
        sa.text(
            "INSERT INTO database_schema (id, fingerprint) VALUES (1, :fingerprint)"
        ).bindparams(fingerprint=BASELINE_FINGERPRINT)
    )


def downgrade() -> None:
    raise NotImplementedError(
        "The baseline cannot be downgraded: it would drop every Modelryx table and its data. "
        "Restore a backup or use an empty database instead."
    )
