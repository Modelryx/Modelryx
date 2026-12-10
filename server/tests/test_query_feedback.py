import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AiConversation,
    AiDocument,
    AiMessage,
    AiSearchFeedback,
    AiSearchSession,
    AiToolExecution,
    AuditLog,
    BomLine,
    Item,
    MetadataExtraction,
    Revision,
)
from modelryx.services.ai import AiGateway, index_revision
from modelryx.services.ai_tool_protocol import ToolTurn
from modelryx.services.revision_release import release_revision
from sqlalchemy import func, select
from test_ai_feedback import identity
from test_ai_tools import adapter, call
from test_assembly_feature_search import ADMIN, _line, _node
from test_assistant_feedback import candidate, review, submit
from test_assistant_phase31a import _assembly_item, _assistant_item

client = TestClient(app)


@pytest.fixture
def query_context():
    item_id, revision_id = _assistant_item()
    user_id, _, headers = identity()
    with SessionLocal() as db:
        index_revision(db, db.get(Revision, uuid.UUID(revision_id)), get_settings())
    return {"item_id": item_id, "revision_id": revision_id, "user_id": user_id, "headers": headers}


def query(context, **changes):
    return client.post(
        "/api/v1/ai/query",
        headers=context["headers"],
        json={
            "question": "Motor Housing",
            "item_id": context["item_id"],
            **changes,
        },
    )


def retained(context, **changes):
    response = query(context, retain_for_feedback=True, **changes)
    assert response.status_code == 200, response.text
    assert response.json()["feedback_available"] is True, response.text
    return {**context, **response.json()}


def assert_no_retained_exchange(context):
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(AiConversation)
                .where(AiConversation.created_by == context["user_id"])
            )
            == 0
        )


def document_for(context):
    with SessionLocal() as db:
        return db.scalar(
            select(AiDocument.id)
            .where(AiDocument.revision_id == uuid.UUID(context["revision_id"]))
            .limit(1)
        )


def test_default_global_query_remains_stateless(query_context):
    response = query(query_context)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"].startswith("Matching indexed items:")
    assert len(body["sources"]) == 1
    assert body["message_id"] is None
    assert body["conversation_id"] is None
    assert body["feedback_available"] is False
    assert body["retained_until"] is None
    assert_no_retained_exchange(query_context)


@pytest.mark.parametrize("lookup", ["description", "part_number"])
def test_global_assembly_impact_rechecks_paths_in_private_history(monkeypatch, lookup):
    from modelryx.api import ai

    _, assembly_revision, part_id, part_revision, occurrence = _assembly_item()
    with SessionLocal() as db:
        part_number = db.get(Item, uuid.UUID(part_id)).part_number
    user_id, _, headers = identity()
    context = {"item_id": None, "user_id": user_id, "headers": headers}
    turns = (
        ToolTurn("", [call(request={"filters": {"identifiers": [part_number]}})]),
        ToolTurn(
            "",
            [
                call(
                    "c2",
                    "get_where_used",
                    item_id=part_id,
                    revision_id=part_revision,
                    scope="current",
                )
            ],
        ),
        ToolTurn("The part is used in the assembly. [T2]"),
    )

    def gateway(_):
        assert lookup == "description", "An exact part-number lookup should never use a provider"
        return SimpleNamespace(chat_enabled=True, chat_adapter=adapter(*turns))

    monkeypatch.setattr(ai, "AiGateway", gateway)
    settings = get_settings().model_copy(
        update={"ai_tool_calling_enabled": lookup == "description"}
    )
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    body = {
        "question": f"Find {part_number}" if lookup == "description" else part_number.lower(),
        "assembly_scope": "current",
        "assembly_lookup": lookup,
    }
    response = query(context, **body)
    assert response.status_code == 200, response.text
    assert any(
        row["label"] == "T2" and row["revision_id"] == assembly_revision
        for row in response.json()["sources"]
    )
    assert_no_retained_exchange(context)

    exchange = retained(context, **body)
    feedback = candidate(exchange, share_for_review=True)
    path = f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}"
    history = client.get(path, headers=headers)
    assert history.status_code == 200, history.text
    original = next(row for row in history.json()["messages"] if row["role"] == "assistant")
    assert original["response"]["query_evidence"]["mode"] == "assembly_impact"
    assert original["response"]["assembly_impact_matches"] == exchange["assembly_impact_matches"]
    with SessionLocal() as db:
        tools = db.scalars(
            select(AiToolExecution.tool_name).where(
                AiToolExecution.message_id == uuid.UUID(exchange["message_id"])
            )
        ).all()
        assert sorted(tools) == ["get_where_used", "search_items"]
        db.get(BomLine, uuid.UUID(occurrence)).quantity = 3
        db.commit()

    messages = client.get(path, headers=headers).json()["messages"]
    assert all("withheld" in message["content"].lower() for message in messages)
    assert submit(exchange).status_code == 409
    assert review(feedback).status_code == 409


@pytest.mark.parametrize("scope, coverage", [("current", "partial"), ("released", "complete")])
def test_pilot_assembly_impact_uses_exact_current_or_released_bom(monkeypatch, scope, coverage):
    from modelryx.api import ai

    with SessionLocal() as db:
        part, part_revision = _node(db)
        parent, released = _node(db, assembly=True)
        _line(db, released, part_revision, 2)
        release_revision(
            db,
            parent.id,
            released.id,
            ADMIN,
            released.created_by,
            "pilot",
            require_approval=False,
        )
        _, current = _node(db, assembly=True, item=parent, code="B")
        _line(db, current, part_revision, 5)
        _, outer = _node(db, assembly=True)
        _line(db, outer, current, 3)
        _, restricted = _node(db, assembly=True, state="DRAFT")
        _line(db, restricted, part_revision, 7)
        part_number = part.part_number
        item_id, revision_id = str(part.id), str(part_revision.id)
        parent_id = str(parent.id)
        expected = str(current.id if scope == "current" else released.id)
        db.commit()

    user_id, _, headers = identity()
    turns = (
        ToolTurn("", [call(request={"filters": {"identifiers": [part_number]}})]),
        ToolTurn(
            "",
            [
                call(
                    "c2",
                    "get_where_used",
                    item_id=item_id,
                    revision_id=revision_id,
                    scope=scope,
                    depth=1,
                )
            ],
        ),
        ToolTurn("Assembly usage confirmed. [T2]"),
    )
    monkeypatch.setattr(
        ai, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True, chat_adapter=adapter(*turns))
    )
    settings = get_settings().model_copy(update={"ai_tool_calling_enabled": True})
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    context = {"item_id": None, "user_id": user_id, "headers": headers}
    response = query(context, question=f"Find {part_number}", assembly_scope=scope)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["assembly_scope"] == scope
    assert body["assembly_impact_coverage"] == {
        "status": coverage,
        "retrieved_revisions": 1,
        "checked_revisions": 1,
    }
    assert bool(body["warnings"]) is (scope == "current")
    (match,) = body["assembly_impact_matches"]
    assert match["revision_id"] == revision_id
    assert match["usage"]["partial"] is (scope == "current")
    assert [row["revision_id"] for row in match["usage"]["assemblies"]] == [expected]
    assemblies = [row for row in body["sources"] if row["metadata"]["reference_type"] == "ASSEMBLY"]
    assert [(row["label"], row["item_id"], row["revision_id"]) for row in assemblies] == [
        ("T2", parent_id, expected)
    ]
    assert f"Recorded quantity {5 if scope == 'current' else 2}" in assemblies[0]["excerpt"]
    assert body["conversation_id"] is None and body["message_id"] is None
    assert_no_retained_exchange(context)


def test_opt_in_retains_private_original_without_copying_index_excerpts(query_context):
    exchange = retained(query_context)
    path = f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}"
    history = client.get(path, headers=query_context["headers"])
    assert history.status_code == 200, history.text
    assert len(history.json()["messages"]) == 2
    original = next(row for row in history.json()["messages"] if row["role"] == "assistant")
    assert original["content"] == exchange["answer"]
    assert original["response"]["surface"] == "global_query"
    assert original["response"]["query_evidence"]["mode"] == "indexed_documents"
    assert client.get(path, headers=AUTH).status_code == 404
    with SessionLocal() as db:
        document = db.get(AiDocument, document_for(query_context))
        assert document.content not in str(original["response"])
        assert "excerpt" not in original["response"]
        logs = list(
            db.scalars(
                select(AuditLog).where(AuditLog.entity_id == uuid.UUID(exchange["conversation_id"]))
            )
        )
        assert [row.action for row in logs] == ["ai.query.retained"]
        assert "Motor Housing" not in str(logs[0].details_json)
        assert logs[0].details_json["source_count"] >= 1
    expiry = datetime.fromisoformat(exchange["retained_until"])
    assert expiry > datetime.now(UTC)


def test_retention_policy_is_exposed_before_user_opts_in(query_context):
    response = client.get("/api/v1/ai/status", headers=query_context["headers"])
    assert response.status_code == 200
    assert response.json()["assistant_retention_days"] == get_settings().ai_assistant_retention_days
    assert response.json()["feedback_retention_days"] == get_settings().ai_feedback_retention_days
    # S10: Ask Modelryx is labelled Preview until the pilot gates pass.
    assert response.json()["release_stage"] == "preview"


def test_global_query_uses_existing_private_feedback_and_independent_review(query_context):
    exchange = retained(query_context)
    private = candidate(exchange)
    assert private["assistant"]["surface"] == "global_query"
    assert private["assistant"]["question"] == "Motor Housing"
    assert private["assistant"]["answer"] == exchange["answer"]
    assert client.get(f"/api/v1/ai/feedback/{private['id']}", headers=AUTH).status_code == 404
    shared = candidate(exchange, share_for_review=True)
    response = review(shared)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "APPROVED_FOR_EVALUATION"


@pytest.mark.parametrize("change", ["content", "deleted", "reindexed", "metadata", "revoked"])
def test_changed_projection_or_source_invalidates_feedback_and_history(query_context, change):
    exchange = retained(query_context)
    feedback = candidate(exchange, share_for_review=True)
    with SessionLocal() as db:
        document = db.get(AiDocument, document_for(query_context))
        revision = db.get(Revision, uuid.UUID(query_context["revision_id"]))
        if change == "content":
            # Changing content without updating its advertised hash is still detected.
            document.content = "tampered source text"
        elif change == "deleted":
            db.delete(document)
        elif change == "reindexed":
            index_revision(db, revision, get_settings())
        elif change == "metadata":
            revision.metadata_json = {"changed": True}
        else:
            revision.state = "DRAFT"
        db.commit()
    response = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["assistant"] is None
    assert response.json()["evidence_available"] is False
    assert review(feedback).status_code == 409
    assert submit(exchange).status_code == 409
    history = client.get(
        f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}",
        headers=query_context["headers"],
    )
    assert history.status_code == 200
    assert all(row["response"] == {} for row in history.json()["messages"])
    assert all(row["context"] == {} for row in history.json()["messages"])


def test_document_change_during_generation_cannot_be_sealed_as_current(query_context, monkeypatch):
    def change_source(*args):
        with SessionLocal() as db:
            db.get(AiDocument, document_for(query_context)).content = "changed during generation"
            db.commit()
        return "An answer from the old projection."

    monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: True))
    monkeypatch.setattr(AiGateway, "answer", change_source)
    response = query(query_context, retain_for_feedback=True)
    assert response.status_code == 409, response.text
    assert_no_retained_exchange(query_context)


@pytest.mark.parametrize("retain", [False, True])
def test_access_is_rechecked_before_provider_call(query_context, monkeypatch, retain):
    from modelryx.api import ai

    original = ai.retrieve

    def revoke_after_retrieval(*args, **kwargs):
        sources = original(*args, **kwargs)
        with SessionLocal() as db:
            db.get(Revision, uuid.UUID(query_context["revision_id"])).state = "DRAFT"
            db.commit()
        return sources

    def forbidden(*args):
        pytest.fail("An inaccessible source must not be sent to the provider")

    monkeypatch.setattr(ai, "retrieve", revoke_after_retrieval)
    monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: True))
    monkeypatch.setattr(AiGateway, "answer", forbidden)
    assert query(query_context, retain_for_feedback=retain).status_code == 404
    assert_no_retained_exchange(query_context)


@pytest.mark.parametrize("retain", [False, True])
def test_access_is_rechecked_after_provider_generation(query_context, monkeypatch, retain):
    def revoke(*args):
        with SessionLocal() as db:
            db.get(Revision, uuid.UUID(query_context["revision_id"])).state = "DRAFT"
            db.commit()
        return "This source is no longer accessible."

    monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: True))
    monkeypatch.setattr(AiGateway, "answer", revoke)
    assert query(query_context, retain_for_feedback=retain).status_code == 404
    assert_no_retained_exchange(query_context)


def test_deleting_global_exchange_cascades_to_feedback_and_bridge(query_context):
    exchange = retained(query_context)
    feedback = candidate(exchange)
    path = f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}"
    assert client.delete(path, headers=AUTH).status_code == 404
    assert client.delete(path, headers=query_context["headers"]).status_code == 204
    with SessionLocal() as db:
        assert db.get(AiMessage, uuid.UUID(exchange["message_id"])) is None
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None
        assert db.get(AiSearchSession, uuid.UUID(feedback["session_id"])) is None


def test_expired_global_exchange_is_purged_with_feedback(query_context):
    exchange = retained(query_context)
    feedback = candidate(exchange)
    with SessionLocal() as db:
        db.get(AiConversation, uuid.UUID(exchange["conversation_id"])).updated_at = datetime.now(
            UTC
        ) - timedelta(days=31)
        db.commit()
    response = client.get("/api/v1/ai/assistant/conversations", headers=query_context["headers"])
    assert response.status_code == 200
    with SessionLocal() as db:
        assert db.get(AiConversation, uuid.UUID(exchange["conversation_id"])) is None
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None


def test_capture_limit_preserves_answer_without_retaining_raw_exchange(query_context, monkeypatch):
    monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_QUERY_SOURCES", 1)
    response = query(query_context, retain_for_feedback=True)
    assert response.status_code == 200, response.text
    assert response.json()["feedback_available"] is False
    assert response.json()["message_id"] is None
    assert any("capture limits" in row for row in response.json()["warnings"])
    assert_no_retained_exchange(query_context)


def feature_query(context):
    return client.post(
        "/api/v1/ai/query",
        headers=context["headers"],
        json={
            "question": "Find parts with holes",
            "retain_for_feedback": True,
            "limit": 20,
        },
    )


def test_feature_discovery_retention_tracks_undisplayed_child_evidence(query_context):
    with SessionLocal() as db:
        child_ids = []
        _, root = _node(db, assembly=True)
        for _ in range(26):
            _, child = _node(db, holes=2)
            _line(db, root, child, 1)
            child_ids.append(child.id)
        db.commit()
        root_id = root.id
    response = feature_query(query_context)
    assert response.status_code == 200, response.text
    assert response.json()["feedback_available"] is True, response.text
    exchange = {**query_context, **response.json()}
    feedback = candidate(exchange, share_for_review=True)
    with SessionLocal() as db:
        message = db.get(AiMessage, uuid.UUID(exchange["message_id"]))
        evidence = message.response_json["query_evidence"]
        tracked = {v["revision_id"] for v in evidence["source_versions"]}
        assert set(map(str, child_ids)) <= tracked
        assert str(root_id) in tracked
        assert any(row["revision_id"] == str(root_id) for row in evidence["boms"])
        revision = db.get(Revision, child_ids[-1])
        db.get(MetadataExtraction, revision.current_metadata_extraction_id).hole_count = 99
        db.commit()
    visible = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).json()
    assert visible["evidence_available"] is False
    assert visible["assistant"] is None
    assert review(feedback).status_code == 409


def test_feature_discovery_retention_tracks_bom_relationship_changes(query_context):
    with SessionLocal() as db:
        _, child = _node(db, holes=2)
        _, root = _node(db, assembly=True)
        line_id = _line(db, root, child, 2).id
        db.commit()
    response = feature_query(query_context)
    assert response.status_code == 200, response.text
    exchange = {**query_context, **response.json()}
    feedback = candidate(exchange, share_for_review=True)
    with SessionLocal() as db:
        db.get(BomLine, line_id).quantity = 5
        db.commit()
    assert review(feedback).status_code == 409
    assert submit(exchange).status_code == 409


def test_empty_feature_answer_can_be_reported_but_cannot_prove_factual_correction(query_context):
    response = client.post(
        "/api/v1/ai/query",
        headers=query_context["headers"],
        json={
            "question": "Find parts with ribs",
            "retain_for_feedback": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["sources"] == []
    assert response.json()["feedback_available"] is True
    exchange = {**query_context, **response.json()}
    feedback = candidate(exchange, kind="missing_evidence", share_for_review=True)
    assert feedback["evidence_available"] is True
    assert review(feedback).status_code == 409
    history = client.get(
        f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}",
        headers=query_context["headers"],
    )
    assert history.status_code == 200
    stored = next(row for row in history.json()["messages"] if row["role"] == "assistant")
    assert stored["content"] == exchange["answer"]


def test_queries_without_matches_or_authentication_do_not_retain(query_context):
    response = query(query_context, question=uuid.uuid4().hex, retain_for_feedback=True)
    assert response.status_code == 404
    assert (
        client.post(
            "/api/v1/ai/query",
            json={
                "question": "Motor Housing",
                "retain_for_feedback": True,
            },
        ).status_code
        == 401
    )
    assert_no_retained_exchange(query_context)


@pytest.mark.parametrize("value", ["true", 1, {}])
def test_retention_requires_an_explicit_boolean(query_context, value):
    assert query(query_context, retain_for_feedback=value).status_code == 422
    assert_no_retained_exchange(query_context)


def test_missing_reference_provenance_cannot_create_a_retained_answer(query_context, monkeypatch):
    monkeypatch.setattr(
        "modelryx.api.ai.capture_indexed",
        lambda *args: {
            "schema": 1,
            "mode": "indexed_documents",
            "source_versions": [],
            "documents": [],
            "boms": [],
        },
    )
    response = query(query_context, retain_for_feedback=True)
    assert response.status_code == 409, response.text
    assert_no_retained_exchange(query_context)


def test_feature_capture_limit_keeps_existing_answer_without_new_storage(
    query_context, monkeypatch
):
    with SessionLocal() as db:
        _, child = _node(db, holes=2)
        _, root = _node(db, assembly=True)
        _line(db, root, child, 1)
        db.commit()
    monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_QUERY_GRAPH_LINES", 0)
    response = feature_query(query_context)
    assert response.status_code == 200, response.text
    assert response.json()["sources"]
    assert response.json()["feedback_available"] is False
    assert_no_retained_exchange(query_context)


def test_revision_only_scope_retains_authorized_provenance(query_context):
    exchange = retained(query_context, item_id=None, revision_id=query_context["revision_id"])
    feedback = candidate(exchange)
    assert feedback["evidence_available"] is True
    assert [v["revision_id"] for v in feedback["source_versions"]] == [query_context["revision_id"]]
