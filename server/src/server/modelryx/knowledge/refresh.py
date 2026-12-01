"""Durable, coalesced refresh of both revision search projections."""

import hashlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, or_, select, text, update

from modelryx.models import (
    AiDocument,
    Item,
    KnowledgeChunk,
    KnowledgeIndexJob,
    KnowledgeSource,
    Revision,
)

logger = logging.getLogger("modelryx.knowledge.refresh")
JOB_TYPE = "revision"
MAX_ATTEMPTS = 3


def enqueue_refresh(db, revision_id):
    # Serialize coalescing across API replicas without changing the existing schema.
    key = int.from_bytes(
        hashlib.sha256(f"knowledge:{revision_id}".encode()).digest()[:8], "big", signed=True
    )
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    job = db.scalar(
        select(KnowledgeIndexJob)
        .where(
            KnowledgeIndexJob.source_object_type == JOB_TYPE,
            KnowledgeIndexJob.source_object_id == revision_id,
            KnowledgeIndexJob.state == "PENDING",
        )
        .order_by(KnowledgeIndexJob.created_at)
        .limit(1)
    )
    if job is None:
        job = KnowledgeIndexJob(source_object_type=JOB_TYPE, source_object_id=revision_id)
        db.add(job)
    db.execute(
        update(KnowledgeSource)
        .where(
            KnowledgeSource.source_object_type == JOB_TYPE,
            KnowledgeSource.source_object_id == revision_id,
        )
        .values(is_stale=True)
    )
    db.execute(
        update(AiDocument)
        .where(AiDocument.revision_id == revision_id)
        .values(metadata_json=AiDocument.metadata_json.op("||")({"refreshPending": True}))
        .execution_options(synchronize_session=False)
    )
    return job


def claim_refresh(db, revision_id=None):
    job = db.scalar(
        select(KnowledgeIndexJob)
        .where(
            KnowledgeIndexJob.source_object_type == JOB_TYPE,
            KnowledgeIndexJob.state == "PENDING",
            KnowledgeIndexJob.attempt_count < MAX_ATTEMPTS,
            *([KnowledgeIndexJob.source_object_id == revision_id] if revision_id else []),
            or_(
                KnowledgeIndexJob.finished_at.is_(None),
                KnowledgeIndexJob.finished_at < datetime.now(UTC) - timedelta(seconds=30),
            ),
        )
        .order_by(KnowledgeIndexJob.created_at, KnowledgeIndexJob.id)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if job is None:
        return None
    job.state = "RUNNING"
    job.attempt_count += 1
    job.started_at = datetime.now(UTC)
    job.finished_at = None
    db.commit()
    return job.id, job.attempt_count


def process_refresh(db, job_id, attempt, settings):
    from modelryx.knowledge.generations import generation_settings

    settings = generation_settings(db, settings)
    # Hold the job lock through publication. Recovery skips live work, even if
    # a slow provider exceeds the stale threshold. Attempt fencing rejects old claims.
    job = db.scalar(
        select(KnowledgeIndexJob)
        .where(
            KnowledgeIndexJob.id == job_id,
        )
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if job is None or job.state != "RUNNING" or job.attempt_count != attempt:
        db.rollback()
        return False
    revision = db.scalar(
        select(Revision)
        .where(
            Revision.id == job.source_object_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    item = db.get(Item, revision.part_id) if revision else None
    if revision is None or item is None or item.status != "ACTIVE":
        db.execute(delete(AiDocument).where(AiDocument.revision_id == job.source_object_id))
        db.execute(
            update(KnowledgeSource)
            .where(
                KnowledgeSource.revision_id == job.source_object_id,
            )
            .values(status="WITHDRAWN", is_stale=True)
        )
    elif revision.state in {"READY", "READY_WITH_WARNINGS"}:
        from modelryx.knowledge.service import index_revision_knowledge
        from modelryx.services.ai import index_revision

        index_revision(db, revision, settings, commit=False)
        source, _ = index_revision_knowledge(db, revision, settings)
        job.source_id = source.id
    # A revision still being processed stays stale; its ready transition queues
    # another refresh in that publication transaction.
    job.state = "SUCCEEDED"
    job.error_detail = None
    job.finished_at = datetime.now(UTC)
    if (
        revision
        and item
        and item.status == "ACTIVE"
        and revision.state in {"READY", "READY_WITH_WARNINGS"}
    ):
        from modelryx.services.ai import AiGateway

        db.flush()
        missing_legacy = exists(
            select(AiDocument.id).where(
                AiDocument.revision_id == revision.id, AiDocument.embedding.is_(None)
            )
        )
        missing_knowledge = exists(
            select(KnowledgeChunk.id).where(
                KnowledgeChunk.source_id == source.id,
                KnowledgeChunk.section.not_like("attachment:%"),
                KnowledgeChunk.section.not_like("processing-job:%"),
                KnowledgeChunk.embedding.is_(None),
            )
        )
        if AiGateway(settings).embeddings_enabled and db.scalar(
            select(or_(missing_legacy, missing_knowledge))
        ):
            job.state = "FAILED" if attempt >= MAX_ATTEMPTS else "PENDING"
            job.error_detail = "Embedding service unavailable; lexical projections published."
    db.commit()
    return True


def fail_refresh(db, job_id, attempt):
    db.rollback()
    job = db.scalar(
        select(KnowledgeIndexJob)
        .where(
            KnowledgeIndexJob.id == job_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job and job.state == "RUNNING" and job.attempt_count == attempt:
        job.state = "FAILED" if attempt >= MAX_ATTEMPTS else "PENDING"
        # Provider bodies and engineering content must not become diagnostics.
        job.error_detail = "Index refresh failed; inspect server diagnostics using the job ID."
        job.finished_at = datetime.now(UTC)
    db.commit()


def run_one_refresh(db, settings, *, claim=None):
    claim = claim or claim_refresh(db)
    if claim is None:
        return False
    try:
        process_refresh(db, *claim, settings)
    except Exception:
        logger.error("knowledge_refresh_failed job_id=%s attempt=%s", *claim)
        fail_refresh(db, *claim)
    return True


def reconcile_refreshes(db, settings, limit=100):
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.processing_stale_seconds)
    abandoned = list(
        db.scalars(
            select(KnowledgeIndexJob)
            .where(
                KnowledgeIndexJob.source_object_type == JOB_TYPE,
                KnowledgeIndexJob.state == "RUNNING",
                KnowledgeIndexJob.started_at < cutoff,
            )
            .order_by(KnowledgeIndexJob.started_at)
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
    )
    for job in abandoned:
        job.state = "FAILED" if job.attempt_count >= MAX_ATTEMPTS else "PENDING"
        job.error_detail = "Interrupted index refresh recovered."
        job.finished_at = datetime.now(UTC)
    # Repair missed enqueue operations or projections absent after an earlier deployment.
    pending = exists(
        select(KnowledgeIndexJob.id).where(
            KnowledgeIndexJob.source_object_id == Revision.id,
            KnowledgeIndexJob.source_object_type == JOB_TYPE,
            KnowledgeIndexJob.state.in_(["PENDING", "RUNNING", "FAILED"]),
        )
    )
    legacy = exists(
        select(AiDocument.id).where(
            AiDocument.revision_id == Revision.id,
            AiDocument.metadata_json["refreshPending"].astext.is_distinct_from("true"),
        )
    )
    knowledge = exists(
        select(KnowledgeSource.id).where(
            KnowledgeSource.revision_id == Revision.id,
            KnowledgeSource.external_key == "canonical",
            KnowledgeSource.status == "ACTIVE",
            KnowledgeSource.is_stale.is_(False),
        )
    )
    revisions = list(
        db.scalars(
            select(Revision.id)
            .join(Item, Item.id == Revision.part_id)
            .where(
                Revision.state.in_(["READY", "READY_WITH_WARNINGS"]),
                Item.status == "ACTIVE",
                ~pending,
                or_(~legacy, ~knowledge),
            )
            .order_by(Revision.created_at, Revision.id)
            .limit(limit)
        )
    )
    for revision_id in revisions:
        enqueue_refresh(db, revision_id)
    db.commit()
    return len(abandoned), len(revisions)
