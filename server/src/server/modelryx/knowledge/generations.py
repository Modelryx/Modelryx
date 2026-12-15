"""Retained corpus snapshots with explicit, atomic activation and rollback.

Generation envelopes are internal derived KnowledgeSources; their chunks are
never searchable. Active canonical projection tables retain their existing schema.
"""

import hashlib
import json
import struct
import uuid
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import DateTime, delete, select
from sqlalchemy.dialects.postgresql import UUID

from modelryx.knowledge.generation_lock import exclusive_generation_lock, shared_generation_lock
from modelryx.models import (
    AiDocument,
    ApplicationSetting,
    Artifact,
    Attachment,
    Item,
    KnowledgeChunk,
    KnowledgeSource,
    MetadataExtraction,
    ProcessingJob,
    Revision,
    RevisionContentSnapshot,
)

GENERATION_TYPE = "index_generation"
ACTIVE_KEY = "ai.active_index_generation"
MAX_REVISIONS = 1000


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def vector_values(vector):
    if vector is None:
        return None
    # PostgreSQL vector stores float32; bind integrity to those stored values.
    return [struct.unpack("!f", struct.pack("!f", float(value)))[0] for value in vector]


def archive_digest(content, vector, model, metadata):
    return digest(
        {
            "content": content,
            "embedding": vector_values(vector),
            "model": model,
            "metadata": metadata,
        }
    )


def active_generation(db):
    setting = db.get(ApplicationSetting, ACTIVE_KEY)
    if not isinstance(setting, ApplicationSetting) or not setting.value:
        return None
    try:
        generation = db.get(KnowledgeSource, uuid.UUID(setting.value))
    except ValueError:
        raise HTTPException(503, "The active index generation is invalid") from None
    if generation is None or generation.source_object_type != GENERATION_TYPE:
        raise HTTPException(503, "The active index generation is unavailable")
    return generation


def generation_settings(db, settings):
    generation = active_generation(db)
    if generation is None:
        return settings
    config = generation.metadata_json["config"]
    if not same_provider(config, settings):
        # Never send a saved model configuration or credentials to a different provider.
        return settings.model_copy(update={"ai_embedding_model": ""})
    return settings.model_copy(update=config_settings(config))


def same_provider(config, settings):
    """A generation's vectors came from this provider and endpoint (AI-09)."""
    from modelryx.services.embedding_adapters import embedding_endpoint

    return config.get("provider", "openai_compatible") == settings.ai_embedding_provider and (
        config["endpoint"] == embedding_endpoint(settings)
    )


def config_settings(config):
    # Generations built before AI-09 have no dimensions: they were all 1,536.
    return {
        "ai_embedding_model": config["model"],
        "ai_embedding_space_version": config["version"],
        "ai_embedding_dimensions": config.get("dimensions", 1536),
    }


def source_manifest(db, revision_id=None):
    revisions = list(
        db.scalars(
            select(Revision)
            .join(Item, Item.id == Revision.part_id)
            .where(
                Item.status == "ACTIVE",
                Revision.state.in_(["READY", "READY_WITH_WARNINGS"]),
                *([Revision.id == revision_id] if revision_id else []),
            )
            .order_by(Revision.id)
            .limit(MAX_REVISIONS + 1)
        )
    )
    if len(revisions) > MAX_REVISIONS:
        raise HTTPException(409, "Generation qualification currently supports up to 1000 revisions")
    result = {}
    for revision in revisions:
        item = db.get(Item, revision.part_id)
        attachments = db.execute(
            select(Attachment, Artifact)
            .join(Artifact, Artifact.attachment_id == Attachment.id)
            .where(Attachment.item_id == item.id, Artifact.state == "READY")
            .order_by(Attachment.id, Artifact.id)
        ).all()
        jobs = list(
            db.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.revision_id == revision.id)
                .order_by(ProcessingJob.id)
            )
        )
        snapshots = list(
            db.scalars(
                select(RevisionContentSnapshot.id)
                .where(RevisionContentSnapshot.revision_id == revision.id)
                .order_by(RevisionContentSnapshot.id)
            )
        )
        extraction = (
            db.get(MetadataExtraction, revision.current_metadata_extraction_id)
            if revision.current_metadata_extraction_id
            else None
        )
        result[str(revision.id)] = digest(
            {
                "revision": dump_row(revision),
                "item": dump_row(item),
                "extraction": dump_row(extraction) if extraction else None,
                "attachments": [(dump_row(a), dump_row(v)) for a, v in attachments],
                "jobs": [dump_row(job) for job in jobs],
                "snapshots": snapshots,
            }
        )
    return result


def dump_row(row, exclude=()):
    result = {}
    for column in row.__table__.columns:
        if column.key in exclude:
            continue
        value = getattr(row, column.key)
        result[column.key] = str(value) if isinstance(value, (uuid.UUID, datetime)) else value
    return result


def restore_values(model, record):
    result = dict(record)
    for column in model.__table__.columns:
        value = result.get(column.key)
        if value is not None:
            if isinstance(column.type, UUID):
                result[column.key] = uuid.UUID(value)
            elif isinstance(column.type, DateTime):
                result[column.key] = datetime.fromisoformat(value)
    return result


def get_generation(db, generation_id, lock=False):
    query = select(KnowledgeSource).where(
        KnowledgeSource.id == generation_id, KnowledgeSource.source_object_type == GENERATION_TYPE
    )
    if lock:
        query = query.with_for_update()
    row = db.scalar(query.execution_options(populate_existing=True))
    if row is None:
        raise HTTPException(404, "Index generation not found")
    return row


def frozen_identity(metadata):
    return {"config": metadata["config"], "manifest": metadata["manifest"]}


def create_generation(db, settings, *, model=None, version=None, dimensions=None):
    from modelryx.services.ai import embedding_space
    from modelryx.services.embedding_adapters import embedding_configured, embedding_endpoint

    exclusive_generation_lock(db)
    current = generation_settings(db, settings)
    target = current.model_copy(
        update={
            "ai_embedding_model": model if model is not None else current.ai_embedding_model,
            "ai_embedding_space_version": version or current.ai_embedding_space_version,
            "ai_embedding_dimensions": dimensions or current.ai_embedding_dimensions,
        }
    )
    if target.ai_embedding_model and not embedding_configured(target):
        raise HTTPException(422, "Configure the embedding gateway before building vector indexes")
    if target.ai_embedding_model and not target.allows_ai_provider(
        "embedding", embedding_endpoint(target)
    ):
        raise HTTPException(422, "The embedding provider is blocked by deployment policy")
    metadata = {
        "state": "BUILDING",
        "built": [],
        "errors": {},
        "config": {
            "model": target.ai_embedding_model,
            "version": target.ai_embedding_space_version,
            "endpoint": embedding_endpoint(target),
            "provider": target.ai_embedding_provider,
            "dimensions": target.ai_embedding_dimensions,
            "space": embedding_space(target),
        },
        "manifest": source_manifest(db),
    }
    generation_id = uuid.uuid4()
    row = KnowledgeSource(
        id=generation_id,
        source_type="ENGINEERING_DOCUMENT",
        source_object_type=GENERATION_TYPE,
        source_object_id=generation_id,
        external_key=str(generation_id),
        title="Retained index generation",
        status="WITHDRAWN",
        security_scope="PDM",
        authority_rank=0,
        index_version="generation-v1",
        content_hash=digest(frozen_identity(metadata)),
        metadata_json=metadata,
    )
    db.add(row)
    db.flush()
    return row


def target_settings(row, settings):
    from modelryx.services.ai import embedding_space

    if row.index_version != "generation-v1":
        raise HTTPException(409, "This generation archive version is unsupported")
    config = row.metadata_json["config"]
    if not same_provider(config, settings):
        raise HTTPException(409, "The embedding gateway changed; build a new generation")
    target = settings.model_copy(update=config_settings(config))
    if embedding_space(target) != config["space"]:
        raise HTTPException(409, "Index preprocessing changed; build a new generation")
    return target


def archive_projection(db, row, revision_id):
    documents = list(db.scalars(select(AiDocument).where(AiDocument.revision_id == revision_id)))
    source = db.scalar(
        select(KnowledgeSource).where(
            KnowledgeSource.revision_id == revision_id,
            KnowledgeSource.source_object_type == "revision",
            KnowledgeSource.external_key == "canonical",
        )
    )
    chunks = list(db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.source_id == source.id)))
    records = []
    for kind, values in [("ai", documents), ("knowledge", chunks)]:
        for ordinal, value in enumerate(values):
            records.append(
                {
                    "section": f"{kind}:{revision_id}",
                    "ordinal": ordinal,
                    "content": value.content,
                    "content_sha256": hashlib.sha256(value.content.encode()).hexdigest(),
                    "embedding": vector_values(value.embedding),
                    "embedding_model": value.embedding_model,
                    "metadata_json": {"record": dump_row(value, {"content", "embedding"})},
                }
            )
    header = {
        "source": dump_row(source),
        "ai_count": len(documents),
        "knowledge_count": len(chunks),
    }
    records.append(
        {
            "section": f"revision:{revision_id}",
            "ordinal": 0,
            "content": row.metadata_json["manifest"][str(revision_id)],
            "content_sha256": hashlib.sha256(
                row.metadata_json["manifest"][str(revision_id)].encode()
            ).hexdigest(),
            "metadata_json": header,
        }
    )
    for record in records:
        record["location_json"] = {
            "integrity": archive_digest(
                record["content"],
                record.get("embedding"),
                record.get("embedding_model"),
                record["metadata_json"],
            )
        }
    return records


def build_generation(db, generation_id, settings, limit=1):
    from modelryx.knowledge.service import index_revision_knowledge
    from modelryx.services.ai import AiGateway, index_revision

    shared_generation_lock(db)
    row = get_generation(db, generation_id, lock=True)
    if row.metadata_json["state"] not in {"BUILDING", "READY"}:
        raise HTTPException(409, "Only a draft generation can be built")
    target = target_settings(row, settings)
    if target.ai_embedding_model and not AiGateway(target).embeddings_enabled:
        raise HTTPException(409, "Vector builds require a permitted embedding provider")
    metadata = dict(row.metadata_json)
    built, errors = set(metadata["built"]), dict(metadata["errors"])
    pending = [key for key in metadata["manifest"] if key not in built][:limit]
    current = source_manifest(db)
    if current != metadata["manifest"]:
        metadata.update(
            state="STALE",
            errors={
                key: "Source changed; create a new generation"
                for key in current.keys() | metadata["manifest"].keys()
                if current.get(key) != metadata["manifest"].get(key)
            },
        )
        row.metadata_json = metadata
        db.flush()
        return row
    for key in pending:
        if current.get(key) != metadata["manifest"][key]:
            errors[key] = "Source changed; create a new generation"
            continue
        revision_id = uuid.UUID(key)
        records = None
        try:
            # Reuse both existing projection builders, then roll back their temporary
            # writes. Drafts cannot replace live results or advance publication state.
            with db.begin_nested() as temporary:
                revision = db.get(Revision, revision_id)
                index_revision(db, revision, target, commit=False, use_active_generation=False)
                source, _ = index_revision_knowledge(
                    db, revision, target, use_active_generation=False
                )
                db.flush()
                records = archive_projection(db, row, revision_id)
                db.expire_all()
                if source_manifest(db, revision_id).get(key) != metadata["manifest"][key]:
                    raise ValueError("source changed during build")
                if target.ai_embedding_model and any(
                    record.get("embedding") is None
                    for record in records
                    if record["section"].startswith("ai:")
                    or (
                        record["section"].startswith("knowledge:")
                        and not record["metadata_json"]["record"]["section"].startswith(
                            ("attachment:", "processing-job:")
                        )
                    )
                ):
                    raise ValueError("incomplete embeddings")
                temporary.rollback()
        except Exception:
            errors[key] = "Projection build failed; active indexes were preserved"
            continue
        db.execute(
            delete(KnowledgeChunk).where(
                KnowledgeChunk.source_id == row.id,
                KnowledgeChunk.section.in_([f"ai:{key}", f"knowledge:{key}", f"revision:{key}"]),
            )
        )
        for record in records:
            db.add(KnowledgeChunk(source_id=row.id, **record))
        built.add(key)
        errors.pop(key, None)
    metadata.update(
        built=sorted(built),
        errors=errors,
        state="READY" if len(built) == len(metadata["manifest"]) else "BUILDING",
    )
    row.metadata_json = metadata
    db.flush()
    return row


def validated_records(db, row, revision_id):
    key = str(revision_id)
    records = list(
        db.scalars(
            select(KnowledgeChunk).where(
                KnowledgeChunk.source_id == row.id,
                KnowledgeChunk.section.in_([f"ai:{key}", f"knowledge:{key}", f"revision:{key}"]),
            )
        )
    )
    for record in records:
        if hashlib.sha256(record.content.encode()).hexdigest() != record.content_sha256:
            raise HTTPException(409, "Generation archive integrity check failed")
        if (record.location_json or {}).get("integrity") != archive_digest(
            record.content, record.embedding, record.embedding_model, record.metadata_json
        ):
            raise HTTPException(409, "Generation archive integrity check failed")
    headers = [record for record in records if record.section.startswith("revision:")]
    documents = [record for record in records if record.section.startswith("ai:")]
    chunks = [record for record in records if record.section.startswith("knowledge:")]
    if len(headers) != 1 or not documents or not chunks:
        raise HTTPException(409, "Generation archive is incomplete")
    header = headers[0].metadata_json
    if len(documents) != header["ai_count"] or len(chunks) != header["knowledge_count"]:
        raise HTTPException(409, "Generation archive coverage check failed")
    if headers[0].content != row.metadata_json["manifest"][key]:
        raise HTTPException(409, "Generation archive source check failed")
    source = header["source"]
    if (
        source["revision_id"] != key
        or source["source_object_type"] != "revision"
        or source["external_key"] != "canonical"
    ):
        raise HTTPException(409, "Generation archive identity check failed")
    for record in documents:
        identity = record.metadata_json["record"]
        if identity["revision_id"] != key or identity["item_id"] != source["item_id"]:
            raise HTTPException(409, "Generation document identity check failed")
        if row.metadata_json["config"]["model"] and (
            record.embedding is None
            or record.embedding_model != row.metadata_json["config"]["model"]
            or identity["metadata_json"].get("embeddingSpace")
            != row.metadata_json["config"]["space"]
        ):
            raise HTTPException(409, "Generation embedding compatibility check failed")
    for record in chunks:
        identity = record.metadata_json["record"]
        if identity["source_id"] != source["id"]:
            raise HTTPException(409, "Generation chunk identity check failed")
        if (
            row.metadata_json["config"]["model"]
            and not identity["section"].startswith(("attachment:", "processing-job:"))
            and (
                record.embedding is None
                or record.embedding_model != row.metadata_json["config"]["model"]
                or identity["metadata_json"].get("embeddingSpace")
                != row.metadata_json["config"]["space"]
            )
        ):
            raise HTTPException(409, "Generation embedding compatibility check failed")
    return header, documents, chunks


def activate_generation(db, generation_id, settings, actor_id):
    from modelryx.services.ai import embedding_space

    exclusive_generation_lock(db)
    row = get_generation(db, generation_id, lock=True)
    metadata = row.metadata_json
    if metadata["state"] not in {"READY", "RETAINED", "ACTIVE"}:
        raise HTTPException(409, "Finish building this generation before activation")
    target_settings(row, settings)
    if row.content_hash != digest(frozen_identity(metadata)):
        raise HTTPException(409, "Generation manifest integrity check failed")
    if metadata["manifest"] != source_manifest(db):
        raise HTTPException(409, "Engineering sources changed; build a fresh generation")
    previous = active_generation(db)
    if previous is None and metadata["config"]["space"] != embedding_space(settings):
        raise HTTPException(
            409, "Build and activate a baseline with the configured embedding space first"
        )
    for key in metadata["manifest"]:
        revision_id = uuid.UUID(key)
        header, documents, chunks = validated_records(db, row, revision_id)
        db.execute(delete(AiDocument).where(AiDocument.revision_id == revision_id))
        source_values = restore_values(KnowledgeSource, header["source"])
        source = db.scalar(
            select(KnowledgeSource).where(
                KnowledgeSource.revision_id == revision_id,
                KnowledgeSource.source_object_type == "revision",
                KnowledgeSource.external_key == "canonical",
            )
        )
        if source is None:
            source = KnowledgeSource(**source_values)
            db.add(source)
            db.flush()
        else:
            for name, value in source_values.items():
                if name not in {"id", "created_at"}:
                    setattr(source, name, value)
        db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.source_id == source.id))
        for record in documents:
            values = restore_values(AiDocument, record.metadata_json["record"])
            db.add(
                AiDocument(
                    **values,
                    content=record.content,
                    embedding=list(record.embedding) if record.embedding is not None else None,
                )
            )
        for record in chunks:
            values = restore_values(KnowledgeChunk, record.metadata_json["record"])
            values["source_id"] = source.id
            db.add(
                KnowledgeChunk(
                    **values,
                    content=record.content,
                    embedding=list(record.embedding) if record.embedding is not None else None,
                )
            )
        db.flush()
    if previous is not None and previous.id != row.id:
        previous.metadata_json = {**previous.metadata_json, "state": "RETAINED"}
    row.metadata_json = {**metadata, "state": "ACTIVE"}
    setting = db.get(ApplicationSetting, ACTIVE_KEY)
    if setting is None:
        db.add(ApplicationSetting(key=ACTIVE_KEY, value=str(row.id), updated_by=actor_id))
    else:
        setting.value, setting.updated_by = str(row.id), actor_id
    db.flush()
    return row
