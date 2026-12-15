"""Refresh recovery uses real PostgreSQL transactions and independent sessions."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.core.db import SessionLocal
from modelryx.knowledge.models import KnowledgeFilter, KnowledgeSearchRequest
from modelryx.knowledge.refresh import (
    claim_refresh,
    enqueue_refresh,
    fail_refresh,
    process_refresh,
    reconcile_refreshes,
)
from modelryx.knowledge.service import search_knowledge
from modelryx.models import AiDocument, Item, KnowledgeIndexJob, KnowledgeSource, Revision
from modelryx.services.ai import AiGateway
from sqlalchemy import delete, select
from test_assistant_phase31a import _assistant_item

client = TestClient(app)


def fixture_revision():
    item_id, revision_id = _assistant_item()
    return uuid.UUID(item_id), uuid.UUID(revision_id)


def pending(db, revision_id):
    return list(
        db.scalars(
            select(KnowledgeIndexJob).where(
                KnowledgeIndexJob.source_object_id == revision_id,
                KnowledgeIndexJob.state == "PENDING",
            )
        )
    )


def test_source_transaction_enqueues_once_and_rollback_does_not_invalidate():
    item_id, revision_id = fixture_revision()
    with SessionLocal() as db:
        assert len(pending(db, revision_id)) == 1
        revision = db.get(Revision, revision_id)
        revision.metadata_json = {"changed": True}
        db.flush()
        db.get(Item, item_id).name = "latest title"
        db.flush()
        assert len(pending(db, revision_id)) == 1
        db.rollback()
        assert db.get(Revision, revision_id).metadata_json == {}
        assert db.get(Item, item_id).name != "latest title"


def test_refresh_uses_latest_source_and_publishes_both_projections_atomically(monkeypatch):
    item_id, revision_id = fixture_revision()
    settings = Settings(ai_embedding_model="", ai_gateway_base_url="")
    with SessionLocal() as db:
        claim = claim_refresh(db, revision_id)
    with SessionLocal() as db:
        # The update arrives after the old claim. The job must read fresh evidence.
        db.get(Item, item_id).name = "Latest committed housing"
        db.commit()
        assert len(pending(db, revision_id)) == 1
        assert process_refresh(db, *claim, settings)
        documents = list(
            db.scalars(select(AiDocument).where(AiDocument.revision_id == revision_id))
        )
        assert any("Latest committed housing" in document.content for document in documents)
        source = db.scalar(
            select(KnowledgeSource).where(KnowledgeSource.revision_id == revision_id)
        )
        assert source and not source.is_stale

    from modelryx.knowledge import service

    def broken(*_):
        raise RuntimeError("secret provider body")

    monkeypatch.setattr(service, "index_revision_knowledge", broken)
    with SessionLocal() as db:
        next_claim = claim_refresh(db, revision_id)
        with pytest.raises(RuntimeError):
            process_refresh(db, *next_claim, settings)
        fail_refresh(db, *next_claim)
        # The legacy replacement was rolled back with the failed knowledge write.
        assert {
            document.id
            for document in db.scalars(
                select(AiDocument).where(AiDocument.revision_id == revision_id)
            )
        } == {document.id for document in documents}
        job = db.get(KnowledgeIndexJob, next_claim[0])
        assert job.state == "PENDING" and "secret" not in job.error_detail
        assert claim_refresh(db, revision_id) is None  # retry cooldown


def test_abandoned_claim_is_fenced_and_live_transaction_is_not_recovered():
    _, revision_id = fixture_revision()
    settings = Settings(processing_stale_seconds=1)
    with SessionLocal() as first, SessionLocal() as second:
        claim = claim_refresh(first, revision_id)
        assert claim_refresh(second, revision_id) is None
        job = first.get(KnowledgeIndexJob, claim[0])
        job.started_at = datetime.now(UTC) - timedelta(days=1)
        first.commit()
        first.execute(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.id == job.id).with_for_update()
        )
        reconcile_refreshes(second, settings)
        second.refresh(second.get(KnowledgeIndexJob, job.id))
        assert second.get(KnowledgeIndexJob, job.id).state == "RUNNING"
        second.rollback()
        first.rollback()
        reconcile_refreshes(second, settings)
        recovered = second.get(KnowledgeIndexJob, job.id)
        assert recovered.state == "PENDING"
        recovered.finished_at = datetime.now(UTC) - timedelta(days=1)
        second.commit()
        replacement = claim_refresh(second, revision_id)
        assert replacement[1] > claim[1]
        assert process_refresh(first, *claim, settings) is False


def test_source_change_marks_old_index_stale_and_retry_api_is_authorized():
    item_id, revision_id = fixture_revision()
    settings = Settings(ai_embedding_model="", ai_gateway_base_url="")
    with SessionLocal() as db:
        claim = claim_refresh(db, revision_id)
        process_refresh(db, *claim, settings)
        db.get(Item, item_id).description = "changed authoritative description"
        db.commit()
        source = db.scalar(
            select(KnowledgeSource).where(KnowledgeSource.revision_id == revision_id)
        )
        assert source.is_stale
        assert all(
            document.metadata_json.get("refreshPending")
            for document in db.scalars(
                select(AiDocument).where(AiDocument.revision_id == revision_id)
            )
        )
    route = f"/api/v1/knowledge/revisions/{revision_id}/refresh"
    assert client.post(route).status_code == 401
    response = client.post(route, headers=AUTH)
    assert response.status_code == 202
    assert client.post(route, headers=AUTH).json()["id"] == response.json()["id"]
    assert client.get("/api/v1/knowledge/index-jobs?limit=1", headers=AUTH).status_code == 200
    assert client.get("/api/v1/knowledge/index-jobs?limit=101", headers=AUTH).status_code == 422


def test_two_api_sessions_coalesce_a_new_refresh():
    _, revision_id = fixture_revision()
    with SessionLocal() as db:
        db.execute(
            delete(KnowledgeIndexJob).where(KnowledgeIndexJob.source_object_id == revision_id)
        )
        db.commit()

    def enqueue(_):
        with SessionLocal() as db:
            job = enqueue_refresh(db, revision_id)
            db.commit()
            return job.id

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(enqueue, range(2)))
    assert ids[0] == ids[1]
    with SessionLocal() as db:
        assert len(pending(db, revision_id)) == 1


def test_rolled_back_source_write_preserves_published_index():
    item_id, revision_id = fixture_revision()
    settings = Settings(ai_embedding_model="", ai_gateway_base_url="")
    with SessionLocal() as db:
        process_refresh(db, *claim_refresh(db, revision_id), settings)
        db.get(Item, item_id).name = "uncommitted title"
        db.flush()
        assert len(pending(db, revision_id)) == 1
        db.rollback()
        assert pending(db, revision_id) == []
        source = db.scalar(
            select(KnowledgeSource).where(KnowledgeSource.revision_id == revision_id)
        )
        assert source.is_stale is False
        assert not any(
            document.metadata_json.get("refreshPending")
            for document in db.scalars(
                select(AiDocument).where(AiDocument.revision_id == revision_id)
            )
        )


def test_provider_outage_retains_lexical_results_and_exhausts_bounded_retries(monkeypatch):
    _, revision_id = fixture_revision()
    baseline = client.get("/api/v1/ai/status", headers=AUTH).json()["failed_refresh_jobs"]

    def offline(*_):
        raise HTTPException(502, "offline")

    monkeypatch.setattr(AiGateway, "embed", offline)
    settings = Settings(ai_gateway_base_url="http://gateway", ai_embedding_model="test")
    with SessionLocal() as db:
        for attempt in range(1, 4):
            claim = claim_refresh(db, revision_id)
            assert claim[1] == attempt
            process_refresh(db, *claim, settings)
            job = db.get(KnowledgeIndexJob, claim[0])
            assert job.state == ("FAILED" if attempt == 3 else "PENDING")
            assert "lexical projections published" in job.error_detail
            job.finished_at = datetime.now(UTC) - timedelta(days=1)
            db.commit()
        assert claim_refresh(db, revision_id) is None
        documents = list(
            db.scalars(select(AiDocument).where(AiDocument.revision_id == revision_id))
        )
        assert documents and all(document.embedding is None for document in documents)
        assert not any(document.metadata_json.get("refreshPending") for document in documents)
    assert (
        client.get("/api/v1/ai/status", headers=AUTH).json()["failed_refresh_jobs"] == baseline + 1
    )
    assert (
        client.post(f"/api/v1/knowledge/revisions/{revision_id}/refresh", headers=AUTH).status_code
        == 202
    )
    assert client.get("/api/v1/ai/status", headers=AUTH).json()["failed_refresh_jobs"] == baseline


def test_reconciliation_repairs_a_missed_job_and_deleted_sources_are_not_retrieved():
    item_id, revision_id = fixture_revision()
    settings = Settings(ai_embedding_model="", ai_gateway_base_url="")
    with SessionLocal() as db:
        db.execute(
            delete(KnowledgeIndexJob).where(KnowledgeIndexJob.source_object_id == revision_id)
        )
        db.commit()
        reconcile_refreshes(db, settings)
        assert len(pending(db, revision_id)) == 1
        process_refresh(db, *claim_refresh(db, revision_id), settings)
        db.get(Item, item_id).status = "DELETED"
        db.commit()
        result = search_knowledge(
            db,
            Principal("test", "Test", ("administrator",)),
            settings,
            KnowledgeSearchRequest(
                query="housing",
                filters=KnowledgeFilter(revision_ids=[revision_id], include_stale=True),
            ),
        )
        assert result.results == []
        process_refresh(db, *claim_refresh(db, revision_id), settings)
        assert (
            list(db.scalars(select(AiDocument).where(AiDocument.revision_id == revision_id))) == []
        )
