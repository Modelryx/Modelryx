"""Retained generation qualification against real PostgreSQL projections."""

import uuid

import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.knowledge import generations
from modelryx.knowledge.generation_lock import exclusive_generation_lock
from modelryx.models import (
    AiDocument,
    ApplicationSetting,
    Item,
    KnowledgeChunk,
    KnowledgeRelation,
    KnowledgeSource,
)
from modelryx.services.ai import AiGateway, retrieve
from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from test_assistant_phase31a import _assistant_item

client = TestClient(app)
BASE = "/api/v1/ai/index-generations"


@pytest.fixture
def corpus(monkeypatch):
    items = [_assistant_item(), _assistant_item()]
    ids = [uuid.UUID(revision_id) for _, revision_id in items]
    original_manifest = generations.source_manifest

    def scoped(db, revision_id=None):
        # Keep qualification fixtures independent of unrelated tests' retained data.
        chosen = [revision_id] if revision_id else ids
        result = {}
        for value in chosen:
            if value in ids:
                result.update(original_manifest(db, value))
        return result

    monkeypatch.setattr(generations, "source_manifest", scoped)
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_gateway_base_url", "http://embedding-fixture")
    monkeypatch.setattr(settings, "ai_embedding_model", "first")
    monkeypatch.setattr(settings, "ai_embedding_space_version", "1")
    monkeypatch.setattr(
        AiGateway, "embed", lambda self, texts: [[0.123456789] * 1536 for _ in texts]
    )
    yield items, ids
    with SessionLocal() as db:
        db.execute(
            delete(ApplicationSetting).where(ApplicationSetting.key == generations.ACTIVE_KEY)
        )
        db.execute(
            delete(KnowledgeSource).where(
                KnowledgeSource.source_object_type == generations.GENERATION_TYPE
            )
        )
        db.commit()


def create(model=None, version=None):
    payload = {}
    if model is not None:
        payload["model"] = model
    if version is not None:
        payload["space_version"] = version
    result = client.post(BASE, headers=AUTH, json=payload)
    assert result.status_code == 201, result.text
    return result.json()["id"]


def build(generation_id, limit=10):
    result = client.post(f"{BASE}/{generation_id}/build?limit={limit}", headers=AUTH)
    assert result.status_code == 200, result.text
    return result.json()


def activate(generation_id):
    return client.post(f"{BASE}/{generation_id}/activate", headers=AUTH)


def baseline():
    generation_id = create()
    assert build(generation_id)["state"] == "READY"
    result = activate(generation_id)
    assert result.status_code == 200, result.text
    return generation_id


def live_ids(ids):
    with SessionLocal() as db:
        return set(db.scalars(select(AiDocument.id).where(AiDocument.revision_id.in_(ids))))


def test_partial_build_model_switch_and_rollback_preserve_active_results(corpus, monkeypatch):
    _, ids = corpus
    first = baseline()
    before = live_ids(ids)
    second = create(model="second", version="2")
    assert activate(second).status_code == 409
    assert build(second, limit=1)["state"] == "BUILDING"
    assert live_ids(ids) == before
    assert activate(second).status_code == 409
    assert build(second, limit=1)["state"] == "READY"
    assert live_ids(ids) == before
    switched = activate(second)
    assert switched.status_code == 200, switched.text
    with SessionLocal() as db:
        settings = generations.generation_settings(db, get_settings())
        assert settings.ai_embedding_model == "second"
        assert all(
            row.embedding_model == "second"
            for row in db.scalars(select(AiDocument).where(AiDocument.revision_id.in_(ids)))
        )
        calls = []
        original = AiGateway.embed

        def tracked(self, texts):
            calls.append(self.settings.ai_embedding_model)
            return original(self, texts)

        monkeypatch.setattr(AiGateway, "embed", tracked)
        results = retrieve(
            db,
            "unmatchable",
            Principal("test", "Test", ("administrator",)),
            get_settings(),
            item_id=uuid.UUID(corpus[0][0][0]),
        )
        assert results and calls[-1] == "second"
        changed_endpoint = get_settings().model_copy(update={"ai_gateway_base_url": "http://other"})
        assert generations.generation_settings(db, changed_endpoint).ai_embedding_model == ""
    rolled_back = activate(first)
    assert rolled_back.status_code == 200, rolled_back.text
    assert live_ids(ids) == before
    with SessionLocal() as db:
        assert generations.generation_settings(db, get_settings()).ai_embedding_model == "first"
    assert client.delete(f"{BASE}/{first}", headers=AUTH).status_code == 409
    assert client.delete(f"{BASE}/{second}", headers=AUTH).status_code == 204


def test_provider_failure_does_not_replace_active_projection(corpus, monkeypatch):
    _, ids = corpus
    first = baseline()
    before = live_ids(ids)
    second = create(model="second")
    original = AiGateway.embed

    def failed(self, texts):
        raise HTTPException(502, "provider body must stay private")

    monkeypatch.setattr(AiGateway, "embed", failed)
    result = build(second)
    assert result["state"] == "BUILDING" and len(result["errors"]) == 2
    assert "provider body" not in str(result)
    assert live_ids(ids) == before
    assert activate(second).status_code == 409
    assert client.get(BASE, headers=AUTH).json()["active_generation_id"] == first
    monkeypatch.setattr(AiGateway, "embed", original)
    assert build(second)["state"] == "READY"
    assert activate(second).status_code == 200


def test_corrupt_archive_rejects_whole_activation_and_changed_sources_reject_rollback(corpus):
    items, ids = corpus
    first = baseline()
    before = live_ids(ids)
    second = create(model="second")
    assert build(second)["state"] == "READY"
    with SessionLocal() as db:
        last = sorted(ids)[-1]
        row = db.scalar(
            select(KnowledgeChunk).where(
                KnowledgeChunk.source_id == uuid.UUID(second),
                KnowledgeChunk.section == f"ai:{last}",
            )
        )
        db.delete(row)
        db.commit()
    assert activate(second).status_code == 409
    assert live_ids(ids) == before  # earlier revisions also roll back
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(items[0][0])).description = "new authoritative content"
        db.commit()
    assert activate(first).status_code == 409
    assert build(second)["state"] == "STALE"
    assert client.get(f"/api/v1/knowledge/sources/{first}", headers=AUTH).status_code == 404


def test_initial_switch_needs_baseline_and_source_writes_are_guarded(corpus):
    items, _ = corpus
    second = create(model="second")
    assert build(second)["state"] == "READY"
    assert activate(second).status_code == 409
    with SessionLocal() as activation, SessionLocal() as writer:
        exclusive_generation_lock(activation)
        writer.execute(text("SET LOCAL lock_timeout = '100ms'"))
        item = writer.get(Item, uuid.UUID(items[0][0]))
        item.description = "blocked change"
        with pytest.raises(OperationalError):
            writer.flush()
        writer.rollback()
        activation.rollback()
        writer.get(Item, uuid.UUID(items[0][0])).description = "unblocked change"
        writer.commit()
    assert client.post(BASE, json={}).status_code == 401
    assert client.get(BASE + "?limit=101", headers=AUTH).status_code == 422
    monkeypatch = pytest.MonkeyPatch()
    with monkeypatch.context() as patch:
        patch.setitem(
            app.dependency_overrides,
            current_principal,
            lambda: Principal("reader", "Reader", ("reader",)),
        )
        assert client.get(BASE, headers=AUTH).status_code == 403
        assert client.post(BASE, headers=AUTH, json={}).status_code == 403
        assert activate(second).status_code == 403


def test_activation_preserves_existing_canonical_source_relationships(corpus):
    _, ids = corpus
    generation_id = create()
    assert build(generation_id)["state"] == "READY"
    # A regular refresh can create canonical sources after a draft has been built.
    for revision_id in ids:
        result = client.post(f"/api/v1/knowledge/revisions/{revision_id}/index", headers=AUTH)
        assert result.status_code == 200, result.text
    with SessionLocal() as db:
        source_ids = list(
            db.scalars(
                select(KnowledgeSource.id).where(
                    KnowledgeSource.revision_id.in_(ids),
                    KnowledgeSource.source_object_type == "revision",
                )
            )
        )
        relation = KnowledgeRelation(
            from_source_id=source_ids[0], to_source_id=source_ids[1], relation_type="DOCUMENTS"
        )
        db.add(relation)
        db.commit()
        relation_id = relation.id
    result = activate(generation_id)
    assert result.status_code == 200, result.text
    with SessionLocal() as db:
        assert db.get(KnowledgeRelation, relation_id) is not None
        assert set(
            db.scalars(
                select(KnowledgeSource.id).where(
                    KnowledgeSource.revision_id.in_(ids),
                    KnowledgeSource.source_object_type == "revision",
                )
            )
        ) == set(source_ids)


def test_vector_archive_corruption_is_rejected_without_changing_active_config(corpus):
    _, ids = corpus
    first = baseline()
    before = live_ids(ids)
    candidate = create(model="second")
    assert build(candidate)["state"] == "READY"
    with SessionLocal() as db:
        chunk = db.scalar(
            select(KnowledgeChunk).where(
                KnowledgeChunk.source_id == uuid.UUID(candidate),
                KnowledgeChunk.section == f"ai:{ids[0]}",
            )
        )
        chunk.embedding = [0.5] * 1536
        db.commit()
    failed = activate(candidate)
    assert failed.status_code == 409
    assert "integrity" in failed.json()["detail"]
    assert live_ids(ids) == before
    assert client.get(BASE, headers=AUTH).json()["active_generation_id"] == first
