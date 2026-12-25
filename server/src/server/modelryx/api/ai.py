import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictBool, model_validator
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from modelryx.api.admin import require_admin
from modelryx.api.assemblies import WhereUsedScope
from modelryx.api.items import readable_item_revision
from modelryx.api.parts import require_engineer
from modelryx.assistant.assembly_impact import (
    AssemblyImpactCoverage,
    AssemblyImpactMatch,
    assembly_impact_coverage,
    describe_assembly_impact,
    group_assembly_impact,
    lookup_assembly_impact_by_part_number,
)
from modelryx.assistant.feature_search import (
    AssemblyFeatureSearch,
    requested_features,
    validate_feature_question,
)
from modelryx.assistant.global_answers import assembly_impact_available
from modelryx.assistant.query_feedback import (
    capture_assembly_impact,
    capture_features,
    capture_indexed,
    retain_query,
)
from modelryx.assistant.tool_loop import run_tool_loop
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import ProviderAvailability, Settings, get_settings
from modelryx.core.db import get_db
from modelryx.models import AiDocument, Item, KnowledgeIndexJob, Revision
from modelryx.services.ai import AiGateway, embedding_space, index_revision, retrieve

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])
Db = Annotated[Session, Depends(get_db)]
Actor = Annotated[Principal, Depends(current_principal)]
Config = Annotated[Settings, Depends(get_settings)]


class AiIndexResponse(BaseModel):
    revision_id: uuid.UUID
    chunks: int
    embeddings: bool


class AiBackfillResponse(BaseModel):
    indexed_revisions: int
    indexed_chunks: int
    embeddings: bool


class AiQueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    item_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    limit: int | None = Field(default=None, ge=1, le=20)
    retain_for_feedback: StrictBool = False
    assembly_scope: WhereUsedScope | None = None
    assembly_lookup: Literal["description", "part_number"] = "description"

    @model_validator(mode="after")
    def validate_lookup(self) -> "AiQueryRequest":
        if self.assembly_lookup == "part_number":
            if self.assembly_scope is None:
                raise ValueError("Choose an assembly scope for an exact part-number lookup")
            self.question = self.question.strip()
            if not 1 <= len(self.question) <= 100:
                raise ValueError("Enter a part number between 1 and 100 characters")
        elif len(self.question) < 2:
            raise ValueError("Enter at least two characters for a question")
        return self


class AiSource(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    revision_id: uuid.UUID
    label: str
    title: str
    item_number: str
    revision_code: str
    chunk_key: str
    excerpt: str
    score: float
    metadata: dict


AiAssemblyImpactCoverage = AssemblyImpactCoverage


class AiQueryResponse(BaseModel):
    answer: str
    sources: list[AiSource]
    warnings: list[str] = Field(default_factory=list)
    conversation_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    feedback_available: bool = False
    retained_until: datetime | None = None
    assembly_scope: WhereUsedScope | None = None
    assembly_impact_coverage: AiAssemblyImpactCoverage | None = None
    assembly_impact_matches: list[AssemblyImpactMatch] | None = None


class AiStatusResponse(BaseModel):
    gateway_configured: bool
    embeddings_configured: bool
    chat_status: ProviderAvailability
    assembly_impact_available: bool
    embedding_status: ProviderAvailability
    indexed_chunks: int
    indexed_revisions: int
    embedding_space: str
    # AI-09: which embedding provider and vector size the active space uses.
    embedding_provider: str = "openai_compatible"
    embedding_dimensions: int = 1536
    compatible_embedding_chunks: int
    pending_refresh_jobs: int
    failed_refresh_jobs: int
    assistant_retention_days: int
    feedback_retention_days: int
    # S10: "preview" until every pilot release gate passes.
    release_stage: Literal["preview", "general"] = "preview"


@router.get("/status", response_model=AiStatusResponse)
def ai_status(db: Db, _: Actor, settings: Config) -> AiStatusResponse:
    from modelryx.knowledge.generations import generation_settings

    settings = generation_settings(db, settings)
    gateway = AiGateway(settings)
    latest_jobs = select(
        KnowledgeIndexJob.state,
        func.row_number()
        .over(
            partition_by=[KnowledgeIndexJob.source_object_type, KnowledgeIndexJob.source_object_id],
            order_by=[KnowledgeIndexJob.created_at.desc(), KnowledgeIndexJob.id.desc()],
        )
        .label("position"),
    ).subquery()
    return AiStatusResponse(
        gateway_configured=gateway.chat_enabled,
        embeddings_configured=gateway.embeddings_enabled,
        chat_status=gateway.chat_status,
        assembly_impact_available=assembly_impact_available(settings, gateway),
        embedding_status=gateway.embedding_status,
        indexed_chunks=db.scalar(select(func.count()).select_from(AiDocument)) or 0,
        indexed_revisions=(
            db.scalar(select(func.count(func.distinct(AiDocument.revision_id)))) or 0
        ),
        embedding_space=embedding_space(settings),
        embedding_provider=settings.ai_embedding_provider,
        embedding_dimensions=settings.ai_embedding_dimensions,
        compatible_embedding_chunks=db.scalar(
            select(func.count())
            .select_from(AiDocument)
            .where(
                AiDocument.embedding.is_not(None),
                AiDocument.embedding_model == settings.ai_embedding_model,
                AiDocument.metadata_json["embeddingSpace"].astext == embedding_space(settings),
            )
        )
        or 0,
        pending_refresh_jobs=db.scalar(
            select(func.count())
            .select_from(KnowledgeIndexJob)
            .where(KnowledgeIndexJob.state.in_(["PENDING", "RUNNING"]))
        )
        or 0,
        failed_refresh_jobs=db.scalar(
            select(func.count())
            .select_from(latest_jobs)
            .where(latest_jobs.c.position == 1, latest_jobs.c.state == "FAILED")
        )
        or 0,
        assistant_retention_days=settings.ai_assistant_retention_days,
        feedback_retention_days=settings.ai_feedback_retention_days,
        release_stage=settings.ai_release_stage,
    )


@router.post(
    "/items/{item_id}/revisions/{revision_id}/index",
    response_model=AiIndexResponse,
)
def index_item_revision(
    item_id: uuid.UUID,
    revision_id: uuid.UUID,
    db: Db,
    principal: Actor,
    settings: Config,
) -> AiIndexResponse:
    from modelryx.knowledge.generations import generation_settings

    settings = generation_settings(db, settings)
    require_engineer(principal)
    revision = readable_item_revision(db, item_id, revision_id, principal)
    chunks = index_revision(db, revision, settings)
    return AiIndexResponse(
        revision_id=revision.id,
        chunks=chunks,
        embeddings=AiGateway(settings).embeddings_enabled,
    )


@router.post("/index-missing", response_model=AiBackfillResponse)
def index_missing_revisions(
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    rebuild_embeddings: bool = False,
) -> AiBackfillResponse:
    """Backfill revisions that became ready before AI indexing was enabled."""
    require_admin(principal)
    from modelryx.knowledge.generations import generation_settings

    settings = generation_settings(db, settings)
    indexed = exists(select(AiDocument.id).where(AiDocument.revision_id == Revision.id))
    if rebuild_embeddings:
        embedding_status = AiGateway(settings).embedding_status
        if embedding_status == "blocked":
            raise HTTPException(422, "The embedding provider is blocked by deployment policy")
        if embedding_status != "available":
            raise HTTPException(422, "Configure an embedding provider before rebuilding embeddings")
        indexed = exists(
            select(AiDocument.id).where(
                AiDocument.revision_id == Revision.id,
                AiDocument.embedding.is_not(None),
                AiDocument.metadata_json["embeddingSpace"].astext == embedding_space(settings),
            )
        )
    revisions = db.scalars(
        select(Revision)
        .where(
            Revision.state.in_(["READY", "READY_WITH_WARNINGS"]),
            ~indexed,
        )
        .order_by(Revision.committed_at.desc().nullslast(), Revision.created_at.desc())
        .limit(limit)
    ).all()
    chunks = 0
    for revision in revisions:
        chunks += index_revision(db, revision, settings)
    return AiBackfillResponse(
        indexed_revisions=len(revisions),
        indexed_chunks=chunks,
        embeddings=AiGateway(settings).embeddings_enabled,
    )


def authorize_query_sources(db, principal, sources):
    for item_id, revision_id in {
        (row.document.item_id, row.document.revision_id) for row in sources
    }:
        item = db.get(Item, item_id, populate_existing=True)
        db.get(Revision, revision_id, populate_existing=True)
        if item is None or item.status != "ACTIVE":
            raise HTTPException(404, "Query evidence is unavailable")
        try:
            readable_item_revision(db, item_id, revision_id, principal)
        except HTTPException:
            raise HTTPException(404, "Query evidence is unavailable") from None


def _query_assembly_impact(
    payload: AiQueryRequest,
    request: Request,
    db: Session,
    principal: Principal,
    settings: Settings,
    scope: WhereUsedScope,
) -> AiQueryResponse:
    if payload.item_id is not None or payload.revision_id is not None or payload.limit is not None:
        raise HTTPException(422, "Assembly impact searches use the question and assembly scope.")
    if not payload.question.strip():
        raise HTTPException(422, "Enter the part number or describe the parts to search for.")
    registry = EngineeringToolRegistry(db, principal)
    if payload.assembly_lookup == "part_number":
        run = lookup_assembly_impact_by_part_number(
            registry, payload.question, scope, settings.ai_tool_timeout_seconds
        )
    else:
        gateway = AiGateway(settings)
        if not assembly_impact_available(settings, gateway):
            raise HTTPException(
                409,
                "Assembly impact search is unavailable. Enter an exact part number to check usage.",
            )
        run = run_tool_loop(
            gateway.chat_adapter,
            registry,
            settings,
            payload.question,
            {},
            assembly_scope=scope,
        )
    sources = []
    for label, result in run.evidence:
        assembly_rows = {row["revision_id"]: row for row in result.data.get("assemblies", [])}
        for ref in result.references:
            row = assembly_rows.get(str(ref.revision_id))
            if row:
                title = "Assembly revision"
                directness = "Direct" if row["direct"] else "Indirect"
                excerpt = (
                    f"{directness} usage of {result.data['item_number']} revision "
                    f"{result.data['revision_code']} · Recorded quantity {row['total_quantity']}"
                )
            else:
                title = "Checked revision" if result.where_used_check else "Search match"
                excerpt = ""
            sources.append(
                AiSource(
                    id=ref.revision_id,
                    item_id=ref.item_id,
                    revision_id=ref.revision_id,
                    label=label,
                    title=title,
                    item_number=ref.item_number,
                    revision_code=ref.revision_code,
                    chunk_key="assembly-impact-tool",
                    excerpt=excerpt,
                    score=1.0,
                    metadata={"reference_type": ref.type},
                )
            )
    coverage = assembly_impact_coverage(run)
    matches = group_assembly_impact(run)
    response = AiQueryResponse(
        answer=describe_assembly_impact(matches, scope, unverified=coverage.status == "unverified"),
        sources=sources,
        warnings=run.warnings,
        assembly_scope=scope,
        assembly_impact_coverage=coverage,
        assembly_impact_matches=matches,
    )
    if not payload.retain_for_feedback:
        return response
    if not run.evidence:
        response.warnings.append("The exchange could not be saved without verified evidence.")
        return response
    return retain_query(
        db,
        principal,
        settings,
        request,
        payload,
        response,
        capture_assembly_impact(db, principal, run),
        executions=run.executions,
    )


@router.post("/query", response_model=AiQueryResponse)
def query_modelryx(
    payload: AiQueryRequest,
    request: Request,
    db: Db,
    principal: Actor,
    settings: Config,
) -> AiQueryResponse:
    if payload.assembly_scope is not None:
        return _query_assembly_impact(
            payload, request, db, principal, settings, payload.assembly_scope
        )
    features = requested_features(payload.question)
    if features and payload.item_id is None and payload.revision_id is None:
        validate_feature_question(payload.question, discovery=True)
        engine = AssemblyFeatureSearch(db, principal)
        reports, paths, warnings = engine.discover(
            features,
            limit=payload.limit or 20,
            match_any=bool(re.search(r"\bor\b", payload.question, re.I)),
        )
        answer = "Matching parts and parent assemblies from authorized feature evidence."
        for index, report in enumerate(reports, 1):
            answer += f"\n[S{index}] " + report.text()
        if not reports:
            answer += " No matches were confirmed; missing coverage is not evidence of absence."
        if warnings:
            answer += "\n" + "\n".join(sorted(warnings))
        response = AiQueryResponse(
            answer=answer,
            sources=[
                AiSource(
                    id=report.revision.id,
                    item_id=report.item.id,
                    revision_id=report.revision.id,
                    label=f"S{index}",
                    title="Authoritative feature evidence",
                    item_number=report.item.part_number,
                    revision_code=report.revision.revision_code,
                    chunk_key="assembly-feature-evidence",
                    excerpt=report.text()[:500],
                    score=1.0,
                    metadata={
                        **report.summary(),
                        "discovery_paths": paths.get(report.revision.id, []),
                    },
                )
                for index, report in enumerate(reports, 1)
            ],
        )
        return (
            retain_query(
                db,
                principal,
                settings,
                request,
                payload,
                response,
                capture_features(db, principal, engine),
            )
            if payload.retain_for_feedback
            else response
        )
    if payload.revision_id and db.get(Revision, payload.revision_id) is None:
        raise HTTPException(status_code=404, detail="Revision not found")
    warnings = []
    sources = retrieve(
        db,
        payload.question,
        principal,
        settings,
        item_id=payload.item_id,
        revision_id=payload.revision_id,
        limit=payload.limit,
        warnings=warnings,
    )
    if not sources:
        raise HTTPException(
            status_code=404,
            detail="No indexed Modelryx sources matched the question",
        )
    authorize_query_sources(db, principal, sources)
    gateway = AiGateway(settings)
    evidence = (
        capture_indexed(db, principal, payload, sources) if payload.retain_for_feedback else None
    )
    answer = None
    if gateway.chat_enabled:
        try:
            answer = gateway.answer(payload.question, sources)
        except HTTPException as exc:
            if exc.status_code not in {413, 429, 502, 503}:
                raise
            warnings.append("AI explanation unavailable. Showing matching indexed items.")
    elif gateway.chat_status == "blocked":
        warnings.append("AI explanations are disabled by deployment policy.")
    if answer is None:
        matches = []
        seen = set()
        for index, source in enumerate(sources, 1):
            key = (source.item_number, source.revision_code)
            if key not in seen:
                seen.add(key)
                matches.append(
                    f"- {source.item_number}, revision {source.revision_code} [S{index}]"
                )
        answer = "Matching indexed items:\n" + "\n".join(matches)
    response = AiQueryResponse(
        answer=answer,
        warnings=warnings,
        sources=[
            AiSource(
                id=source.document.id,
                item_id=source.document.item_id,
                revision_id=source.document.revision_id,
                label=f"S{index}",
                title=source.document.title,
                item_number=source.item_number,
                revision_code=source.revision_code,
                chunk_key=source.document.chunk_key,
                excerpt=source.document.content[:500],
                score=source.score,
                metadata=source.document.metadata_json,
            )
            for index, source in enumerate(sources, 1)
        ],
    )
    authorize_query_sources(db, principal, sources)
    return (
        retain_query(db, principal, settings, request, payload, response, evidence)
        if payload.retain_for_feedback
        else response
    )


@router.get("/search", response_model=list[AiSource])
def search_ai_documents(
    question: Annotated[str, Query(min_length=2, max_length=4000)],
    db: Db,
    principal: Actor,
    settings: Config,
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> list[AiSource]:
    return [
        AiSource(
            id=source.document.id,
            item_id=source.document.item_id,
            revision_id=source.document.revision_id,
            label=f"S{index}",
            title=source.document.title,
            item_number=source.item_number,
            revision_code=source.revision_code,
            chunk_key=source.document.chunk_key,
            excerpt=source.document.content[:500],
            score=source.score,
            metadata=source.document.metadata_json,
        )
        for index, source in enumerate(retrieve(db, question, principal, settings, limit=limit), 1)
    ]


class RevisionInsightRelated(BaseModel):
    item_id: uuid.UUID
    # None for a library part without a CAD file.
    revision_id: uuid.UUID | None
    item_number: str
    revision_code: str | None


class RevisionInsight(BaseModel):
    code: str
    severity: Literal["warning", "info"]
    title: str
    message: str
    related: list[RevisionInsightRelated]


class RevisionInsightsResponse(BaseModel):
    item_id: uuid.UUID
    revision_id: uuid.UUID
    insights: list[RevisionInsight]
    checks: dict[str, str]


@router.get(
    "/items/{item_id}/revisions/{revision_id}/insights",
    response_model=RevisionInsightsResponse,
)
def get_revision_insights(
    item_id: uuid.UUID, revision_id: uuid.UUID, db: Db, principal: Actor
) -> RevisionInsightsResponse:
    """L3: what Modelryx noticed about a revision after upload; no provider needed."""
    from modelryx.assistant.insights import revision_insights

    revision = readable_item_revision(db, item_id, revision_id, principal)
    item = db.get(Item, item_id)
    return RevisionInsightsResponse.model_validate(
        revision_insights(db, principal, item, revision).data()
    )
