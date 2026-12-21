from modelryx import models
from modelryx.core.db import Base
from modelryx.models import entities
from sqlalchemy.orm import configure_mappers

EXPECTED_TABLES = {
    "database_schema",
    "additional_file_stages",
    "ai_action_executions",
    "ai_action_proposals",
    "ai_capacity_reservations",
    "ai_conversations",
    "ai_documents",
    "ai_messages",
    "ai_search_feedback",
    "ai_search_sessions",
    "ai_tool_executions",
    "application_settings",
    "approval_reviewer_delegations",
    "artifact_files",
    "artifacts",
    "attachment_checkouts",
    "attachments",
    "audit_log",
    "auth_sessions",
    "bom_lines",
    "bom_view_revisions",
    "cad_commit_plans",
    "cad_executions",
    "cad_operation_plans",
    "cad_sessions",
    "checkouts",
    "content_blobs",
    "download_bundles",
    "duplicate_candidates",
    "duplicate_checks",
    "duplicate_feedback",
    "glossary_terms",
    "engineering_changes",
    "engineering_change_revisions",
    "engineering_change_submissions",
    "favorites",
    "item_classifications",
    "item_number_templates",
    "knowledge_chunks",
    "part_class_attributes",
    "part_classes",
    "knowledge_index_jobs",
    "knowledge_relations",
    "knowledge_sources",
    "login_attempts",
    "mcp_tokens",
    "metadata_extractions",
    "parts",
    "projects",
    "group_members",
    "group_roles",
    "project_members",
    "project_groups",
    "item_projects",
    "item_duplicate_links",
    "processing_jobs",
    "recently_viewed_items",
    "revision_approval_decisions",
    "revision_approval_requests",
    "revision_artifact_relations",
    "revision_comparison_changes",
    "revision_comparison_domains",
    "revision_comparison_explanations",
    "revision_comparisons",
    "revision_content_snapshot_artifacts",
    "revision_content_snapshots",
    "revision_relationships",
    "revision_releases",
    "revisions",
    "staging_files",
    "staging_sessions",
    "ui_saved_views",
    "user_notifications",
    "user_groups",
    "users",
    "validation_ai_analyses",
    "validation_finding_actions",
    "validation_findings",
    "validation_runs",
    "worker_heartbeats",
}


def test_model_package_registers_every_table() -> None:
    configure_mappers()
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_legacy_entities_module_reexports_public_models() -> None:
    assert entities.Item is models.Item
    assert entities.Part is models.Item
    assert entities.ArtifactFile is models.ArtifactFile
    assert entities.CADSession is models.CADSession
