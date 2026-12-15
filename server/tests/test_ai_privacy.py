import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant import history
from modelryx.core.auth import Principal
from modelryx.core.config import Settings
from modelryx.core.db import SessionLocal
from modelryx.models import AiConversation, AiDocument, AiMessage, AiToolExecution, User
from modelryx.services.ai import AiGateway, embedding_space, retrieve
from sqlalchemy import select
from test_assistant_phase31a import _assistant_item

client = TestClient(app)


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"index": 1, "embedding": [0.0] * 1536}],
        [{"index": False, "embedding": [0.0] * 1536}],
        [{"index": 0, "embedding": [True] * 1536}],
        [{"index": 0, "embedding": [float("nan")] * 1536}],
        [{"index": 0, "embedding": [float("inf")] * 1536}],
        [{"index": 0, "embedding": "bad"}],
        [{"embedding": []}],
        None,
    ],
)
def test_invalid_embeddings_are_normalized(monkeypatch, rows):
    gateway = AiGateway(Settings(ai_gateway_base_url="http://gateway", ai_embedding_model="m"))
    monkeypatch.setattr("modelryx.services.embedding_adapters._post", lambda *_: {"data": rows})
    with pytest.raises(HTTPException) as error:
        gateway.embed(["text"])
    assert error.value.status_code == 502


def test_embedding_order_and_space_identity(monkeypatch):
    settings = Settings(ai_gateway_base_url="http://a", ai_embedding_model="one")
    gateway = AiGateway(settings)
    monkeypatch.setattr(
        "modelryx.services.embedding_adapters._post",
        lambda *_: {
            "data": [
                {"index": 1, "embedding": [1.0] * 1536},
                {"index": 0, "embedding": [0.0] * 1536},
            ]
        },
    )
    assert gateway.embed(["zero", "one"])[0] == [0.0] * 1536
    assert embedding_space(settings) != embedding_space(
        settings.model_copy(update={"ai_gateway_base_url": "http://b"})
    )
    assert embedding_space(settings) != embedding_space(
        settings.model_copy(update={"ai_embedding_model": "two"})
    )


def test_history_rechecks_every_source_and_withholds_untraceable_answers(monkeypatch):
    item_id, revision_id = uuid.uuid4(), uuid.uuid4()
    db = SimpleNamespace(get=lambda *_: SimpleNamespace(status="ACTIVE"))
    message = SimpleNamespace(
        role="assistant",
        context_snapshot_json={},
        response_json={"references": [{"item_id": str(item_id), "revision_id": str(revision_id)}]},
    )
    monkeypatch.setattr(history, "readable_item_revision", lambda *_: None)
    assert history.visible_message(db, object(), message)

    def revoked(*_):
        raise HTTPException(404, "gone")

    monkeypatch.setattr(history, "readable_item_revision", revoked)
    assert not history.visible_message(db, object(), message)
    message.response_json = {}
    assert not history.visible_message(db, object(), message)


def test_history_withholds_a_changed_snapshot(monkeypatch):
    item_id, revision_id, snapshot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    db = SimpleNamespace(get=lambda *_: SimpleNamespace(status="ACTIVE"))
    message = SimpleNamespace(
        role="assistant",
        context_snapshot_json={},
        response_json={
            "references": [{"item_id": str(item_id), "revision_id": str(revision_id)}],
            "source_versions": [{"revision_id": str(revision_id), "snapshot_id": str(snapshot_id)}],
        },
    )
    monkeypatch.setattr(history, "readable_item_revision", lambda *_: None)
    monkeypatch.setattr(history, "latest_content_snapshot_id", lambda *_: snapshot_id)
    assert history.visible_message(db, object(), message)
    monkeypatch.setattr(history, "latest_content_snapshot_id", lambda *_: uuid.uuid4())
    assert not history.visible_message(db, object(), message)


def test_owner_history_pagination_retention_deletion_and_trace_cascade():
    # Establish the authenticated fixture user before creating owned records.
    client.get("/api/v1/ai/assistant/conversations", headers=AUTH)
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        conversation = AiConversation(created_by=owner.id, title="sensitive engineering title")
        expired = AiConversation(
            created_by=owner.id, updated_at=datetime.now(UTC) - timedelta(days=4000)
        )
        db.add_all([conversation, expired])
        db.flush()
        messages = [
            AiMessage(
                conversation_id=conversation.id,
                role="assistant",
                content="secret",
                response_json={},
            )
            for _ in range(3)
        ]
        db.add_all(messages)
        db.flush()
        trace = AiToolExecution(message_id=messages[0].id, tool_name="test", status="COMPLETED")
        db.add(trace)
        db.commit()
        conversation_id, expired_id, trace_id = conversation.id, expired.id, trace.id
    route = f"/api/v1/ai/assistant/conversations/{conversation_id}"
    assert client.get(route).status_code == 401
    page = client.get(route + "?limit=1&offset=1", headers=AUTH)
    assert page.status_code == 200
    assert page.json()["title"] == "Modelryx Assistant"
    assert len(page.json()["messages"]) == 1
    assert page.json()["messages"][0]["content"] == history.WITHHELD
    assert page.json()["messages"][0]["response"] == {}
    assert client.get(route + "?limit=101", headers=AUTH).status_code == 422
    expired_route = f"/api/v1/ai/assistant/conversations/{expired_id}"
    assert client.get(expired_route, headers=AUTH).status_code == 404
    assert client.delete(route, headers=AUTH).status_code == 204
    assert client.get(route, headers=AUTH).status_code == 404
    with SessionLocal() as db:
        assert db.get(AiToolExecution, trace_id) is None


def test_incompatible_vectors_are_excluded_and_gateway_failure_preserves_lexical(monkeypatch):
    item_id, revision_id = _assistant_item()
    settings = Settings(ai_gateway_base_url="http://active", ai_embedding_model="active")
    vector = [1.0] + [0.0] * 1535
    monkeypatch.setattr(AiGateway, "embed", lambda *_: [vector])
    with SessionLocal() as db:
        for name, space, model in [
            ("compatible", embedding_space(settings), "active"),
            ("old", "old-space", "active"),
            ("other", embedding_space(settings), "other-model"),
        ]:
            db.add(
                AiDocument(
                    item_id=uuid.UUID(item_id),
                    revision_id=uuid.UUID(revision_id),
                    chunk_key=name,
                    title=name,
                    content="lexical bracket",
                    content_sha256="a" * 64,
                    embedding=vector,
                    embedding_model=model,
                    metadata_json={"embeddingSpace": space},
                )
            )
        db.commit()
        principal = Principal("test", "Test", ("administrator",))
        results = retrieve(db, "unmatchable", principal, settings, item_id=uuid.UUID(item_id))
        assert [result.document.chunk_key for result in results] == ["compatible"]

        def failed(*_):
            raise HTTPException(502, "provider failure")

        monkeypatch.setattr(AiGateway, "embed", failed)
        warnings = []
        results = retrieve(
            db, "bracket", principal, settings, item_id=uuid.UUID(item_id), warnings=warnings
        )
        assert len(results) == 3
        assert warnings


def test_history_api_hides_revoked_answer_and_navigation(monkeypatch):
    item_id, revision_id = _assistant_item()
    result = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": "Summarize this part",
            "context": {"item": {"item_id": item_id, "revision_id": revision_id}},
        },
    )
    assert result.status_code == 201, result.text
    route = "/api/v1/ai/assistant/conversations/" + result.json()["conversation_id"]
    assert "Assistant Motor Housing" in client.get(route, headers=AUTH).text

    def revoked(*_):
        raise HTTPException(404, "revoked")

    monkeypatch.setattr(history, "readable_item_revision", revoked)
    replay = client.get(route, headers=AUTH)
    assert replay.status_code == 200
    assert "Assistant Motor Housing" not in replay.text
    assert all(
        message["context"] == {}
        and message["response"] == {}
        and message["content"] == history.WITHHELD
        for message in replay.json()["messages"]
    )
