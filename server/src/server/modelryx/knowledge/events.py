"""Enqueue projection changes in the same transaction as authoritative writes."""

from sqlalchemy import event, inspect, select


def install_refresh_events(session_factory):
    from modelryx.knowledge.generation_lock import shared_generation_lock

    @event.listens_for(session_factory, "do_orm_execute")
    def guard_writes(execution):
        statement = execution.statement
        if (
            execution.is_update
            or execution.is_delete
            or execution.is_insert
            or getattr(statement, "_for_update_arg", None) is not None
        ):
            shared_generation_lock(execution.session)

    @event.listens_for(session_factory, "before_flush")
    def collect(session, *_):
        shared_generation_lock(session)
        from modelryx.models import (
            Artifact,
            Attachment,
            Item,
            MetadataExtraction,
            ProcessingJob,
            Revision,
            RevisionContentSnapshot,
        )

        revisions, items, attachments = [], [], []
        item_ids = set()
        direct_revisions = set()
        for value in session.new | session.dirty | session.deleted:
            if value in session.dirty and not session.is_modified(value, include_collections=False):
                continue
            if isinstance(value, Revision):
                fields = {
                    "metadata_json",
                    "derived_metadata_json",
                    "state",
                    "lifecycle_state",
                    "current_metadata_extraction_id",
                    "current_content_snapshot_id",
                }
                if (
                    value in session.new
                    or value in session.deleted
                    or any(
                        inspect(value).attrs[key].history.has_changes()
                        for key in fields
                        if key in inspect(value).attrs
                    )
                ):
                    revisions.append(value)
            elif isinstance(value, Item):
                fields = {"part_number", "name", "description", "category", "status", "part_type"}
                if (
                    value in session.new
                    or value in session.deleted
                    or any(inspect(value).attrs[key].history.has_changes() for key in fields)
                ):
                    items.append(value)
            elif isinstance(value, Attachment):
                item_ids.add(value.item_id)
            elif isinstance(value, Artifact) and value.attachment_id:
                attachments.append(value.attachment_id)
            elif isinstance(value, (MetadataExtraction, RevisionContentSnapshot)):
                direct_revisions.add(value.revision_id)
            elif isinstance(value, ProcessingJob) and value.state in {"SUCCEEDED", "FAILED"}:
                direct_revisions.add(value.revision_id)
        session.info["knowledge_refresh_changes"] = (
            revisions,
            items,
            attachments,
            item_ids,
            direct_revisions,
        )

    @event.listens_for(session_factory, "after_flush_postexec")
    def enqueue(session, *_):
        from modelryx.knowledge.refresh import enqueue_refresh
        from modelryx.models import Attachment, Revision

        revisions, items, attachments, item_ids, revision_ids = session.info.pop(
            "knowledge_refresh_changes", ([], [], [], set(), set())
        )
        revision_ids.update(value.id for value in revisions if value.id)
        revision_ids.discard(None)
        item_ids.update(value.id for value in items if value.id)
        if attachments:
            item_ids.update(
                session.scalars(select(Attachment.item_id).where(Attachment.id.in_(attachments)))
            )
        if item_ids:
            revision_ids.update(
                session.scalars(select(Revision.id).where(Revision.part_id.in_(item_ids)))
            )
        for revision_id in sorted(revision_ids):
            enqueue_refresh(session, revision_id)

    @event.listens_for(session_factory, "after_soft_rollback")
    def clear(session, *_):
        session.info.pop("knowledge_refresh_changes", None)
