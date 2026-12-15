import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.history import expire_history
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.feedback import KEY
from modelryx.models import (
    AiConversation,
    AiMessage,
    AiSearchFeedback,
    AiSearchSession,
    AiToolExecution,
    AuditLog,
    Revision,
)
from sqlalchemy import delete, select
from test_ai_feedback import identity
from test_assistant_phase31a import _assistant_item

client = TestClient(app)


@pytest.fixture
def exchange():
    item_id, revision_id = _assistant_item()
    _, _, headers = identity()
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=headers,
        json={
            "message": "What material is this?",
            "context": {"item": {"item_id": item_id, "revision_id": revision_id}},
        },
    )
    assert response.status_code == 201, response.text
    return {**response.json(), "headers": headers, "item_id": item_id, "revision_id": revision_id}


def submit(exchange, **changes):
    return client.post(
        f"/api/v1/ai/assistant/messages/{exchange['message_id']}/feedback",
        headers=exchange["headers"],
        json={
            "kind": "answer",
            "comment": "Please check this answer",
            "proposed_correction": "Cite the material recorded in the revision",
            **changes,
        },
    )


def candidate(exchange, **changes):
    response = submit(exchange, **changes)
    assert response.status_code == 201, response.text
    feedback = client.get(
        f"/api/v1/ai/feedback/{response.json()['id']}", headers=exchange["headers"]
    )
    assert feedback.status_code == 200, feedback.text
    return feedback.json()


def review(feedback, **changes):
    return client.post(
        f"/api/v1/ai/feedback/{feedback['id']}/review",
        headers=AUTH,
        json={
            "expected_version": feedback["version"],
            "decision": "APPROVED_FOR_EVALUATION",
            "note": "Independently checked against the recorded revision",
            **changes,
        },
    )


def test_answer_feedback_is_private_and_bound_to_original_exchange(exchange):
    feedback = candidate(exchange)
    assert feedback["origin"] == "assistant"
    assert feedback["kind"] == "answer"
    assert feedback["interpretation"] is None
    assert feedback["assistant"]["question"] == "What material is this?"
    assert feedback["assistant"]["answer"] == exchange["answer"]
    assert feedback["assistant"]["message_id"] == exchange["message_id"]
    assert feedback["source_versions"][0]["revision_id"] == exchange["revision_id"]
    assert client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).status_code == 404
    with SessionLocal() as db:
        stored = db.get(AiSearchFeedback, uuid.UUID(feedback["id"]))
        assert "What material is this?" not in str(stored.interpretation_json)
        assert exchange["answer"] not in str(stored.interpretation_json)
        assert "Aluminum 6061-T6" not in str(stored.interpretation_json)
        assert stored.interpretation_json[KEY]["assistant_message_id"] == exchange["message_id"]


def test_shared_answer_requires_independent_review_and_does_not_change_records(exchange):
    feedback = candidate(exchange, share_for_review=True)
    visible = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH)
    assert visible.status_code == 200
    assert visible.json()["assistant"]["answer"] == exchange["answer"]
    response = review(feedback)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "APPROVED_FOR_EVALUATION"
    with SessionLocal() as db:
        assert db.get(AiMessage, uuid.UUID(exchange["message_id"])).content == exchange["answer"]
        assert db.get(Revision, uuid.UUID(exchange["revision_id"])).metadata_json == {}
        logs = list(
            db.scalars(select(AuditLog).where(AuditLog.entity_id == uuid.UUID(feedback["id"])))
        )
        assert {row.action for row in logs} == {"ai.feedback.created", "ai.feedback.reviewed"}
        assert all("What material is this?" not in str(row.details_json) for row in logs)


def test_tool_choice_feedback_validates_but_never_executes_expected_tool(exchange, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Feedback must not execute tools or invoke a provider")

    monkeypatch.setattr("modelryx.assistant.tools.EngineeringToolRegistry.execute", forbidden)
    monkeypatch.setattr("modelryx.services.embedding_adapters._post", forbidden)
    feedback = candidate(
        exchange,
        kind="tool_choice",
        share_for_review=True,
        expected_tool={
            "name": "get_item_revision",
            "arguments": {
                "item_id": exchange["item_id"],
                "revision_id": exchange["revision_id"],
            },
        },
    )
    assert feedback["expected_tool"]["name"] == "get_item_revision"
    assert len(feedback["correction_versions"]) == 1
    assert review(feedback).status_code == 200


@pytest.mark.parametrize(
    "tool",
    [
        {"name": "delete_item", "arguments": {}},
        {"name": "search_items", "arguments": {"request": {"limit": 21}}},
        {"name": "search_items", "arguments": {"request": {"offset": 1001}}},
        {"name": "get_item_revision", "arguments": {"item_id": "bad", "revision_id": "bad"}},
        {"name": "search_items", "arguments": {"request": {}, "sql": "SELECT secret"}},
    ],
)
def test_unknown_tools_and_invalid_arguments_are_rejected(exchange, tool):
    assert submit(exchange, kind="tool_choice", expected_tool=tool).status_code == 422


def test_tool_choice_requires_expected_tool_before_approval(exchange):
    feedback = candidate(exchange, kind="tool_choice", share_for_review=True)
    assert review(feedback).status_code == 409
    assert review(feedback, decision="REJECTED").status_code == 200
    assert (
        submit(
            exchange,
            kind="answer",
            expected_tool={
                "name": "search_items",
                "arguments": {"request": {}},
            },
        ).status_code
        == 422
    )


def test_missing_evidence_needs_revision_support_before_approval(exchange, monkeypatch):
    from modelryx.assistant.tool_loop import ToolExecution, ToolRun

    monkeypatch.setitem(
        app.dependency_overrides,
        get_settings,
        lambda: get_settings().model_copy(update={"ai_tool_calling_enabled": True}),
    )
    monkeypatch.setattr("modelryx.services.ai.AiGateway.chat_enabled", property(lambda _: True))
    monkeypatch.setattr(
        "modelryx.api.assistant.run_tool_loop",
        lambda *args, **kwargs: ToolRun(
            answer="No matching revisions were found.",
            executions=[
                ToolExecution(
                    "search_items",
                    {"request": {"limit": 20}},
                    "COMPLETED",
                    1,
                    {"count": 0},
                )
            ],
        ),
    )
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=exchange["headers"],
        json={
            "message": f"find {uuid.uuid4().hex}",
            "context": {"workspace": {"page": "search"}},
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["references"] == []
    empty = {**exchange, **response.json()}
    feedback = candidate(empty, kind="missing_evidence", share_for_review=True)
    assert feedback["evidence_available"] is True
    assert feedback["source_versions"] == []
    assert review(feedback).status_code == 409
    corrected = client.put(
        f"/api/v1/ai/feedback/{feedback['id']}",
        headers=empty["headers"],
        json={
            "expected_version": 1,
            "proposed_correction": "This revision supplies the missing evidence",
            "correction_sources": [
                {"item_id": exchange["item_id"], "revision_id": exchange["revision_id"]}
            ],
            "share_for_review": True,
        },
    )
    assert corrected.status_code == 200, corrected.text
    assert review(corrected.json()).status_code == 200


def test_original_metadata_change_before_submission_cannot_be_rebased(exchange):
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(exchange["revision_id"])).metadata_json = {
            "material": "new value"
        }
        db.commit()
    response = submit(exchange)
    assert response.status_code == 409
    assert "changed" in response.text


@pytest.mark.parametrize("change", ["metadata", "revoked", "question", "answer", "trace"])
def test_changed_or_revoked_original_is_withheld_from_shared_review(exchange, change):
    feedback = candidate(exchange, share_for_review=True)
    with SessionLocal() as db:
        message = db.get(AiMessage, uuid.UUID(exchange["message_id"]))
        if change == "metadata":
            db.get(Revision, uuid.UUID(exchange["revision_id"])).metadata_json = {"changed": True}
        elif change == "revoked":
            db.get(Revision, uuid.UUID(exchange["revision_id"])).state = "DRAFT"
        elif change == "question":
            question_id = message.response_json["feedback_provenance"]["request_message_id"]
            db.get(AiMessage, uuid.UUID(question_id)).content = "a different question"
        elif change == "answer":
            message.content = "a different answer"
        else:
            db.scalar(
                select(AiToolExecution).where(AiToolExecution.message_id == message.id)
            ).status = "FAILED"
        db.commit()
    response = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["evidence_available"] is False
    assert body["assistant"] is None
    assert body["comment"] is None
    assert body["proposed_correction"] is None
    assert body["expected_tool"] is None
    assert review(feedback).status_code == 409


def test_feedback_cannot_target_foreign_or_user_messages(exchange):
    other = {**exchange, "headers": identity()[2]}
    assert submit(other).status_code == 404
    with SessionLocal() as db:
        message = db.get(AiMessage, uuid.UUID(exchange["message_id"]))
        question_id = message.response_json["feedback_provenance"]["request_message_id"]
    assert submit({**exchange, "message_id": question_id}).status_code == 404
    assert submit({**exchange, "message_id": str(uuid.uuid4())}).status_code == 404


def test_bridge_cannot_be_reused_as_a_search_session(exchange):
    feedback = candidate(exchange)
    headers = exchange["headers"]
    session_id = feedback["session_id"]
    assert (
        client.get(f"/api/v1/ai/search/sessions/{session_id}", headers=headers).status_code == 404
    )
    assert (
        client.post(
            "/api/v1/ai/search",
            headers=headers,
            json={
                "session_id": session_id,
                "query": "find all parts",
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/ai/search/sessions/{session_id}/feedback",
            headers=headers,
            json={
                "category": "other",
            },
        ).status_code
        == 404
    )


def test_retries_use_one_bridge_and_one_candidate(exchange):
    submission_id = str(uuid.uuid4())
    first = submit(exchange, client_feedback_id=submission_id)
    second = submit(exchange, client_feedback_id=submission_id)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert submit(exchange, client_feedback_id=submission_id, comment="changed").status_code == 409
    with SessionLocal() as db:
        marker = AiSearchSession.history_json[0]
        bridges = list(
            db.scalars(
                select(AiSearchSession).where(
                    marker["assistant_message_id"].as_string() == exchange["message_id"]
                )
            )
        )
        assert len(bridges) == 1
        rows = list(
            db.scalars(select(AiSearchFeedback).where(AiSearchFeedback.session_id == bridges[0].id))
        )
        assert len(rows) == 1


def test_conversation_delete_cascades_to_feedback_and_bridge(exchange):
    feedback = candidate(exchange)
    path = f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}"
    assert client.delete(path, headers=identity()[2]).status_code == 404
    assert client.delete(path, headers=exchange["headers"]).status_code == 204
    assert (
        client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=exchange["headers"]).status_code
        == 404
    )
    with SessionLocal() as db:
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None
        assert db.get(AiSearchSession, uuid.UUID(feedback["session_id"])) is None
        assert db.get(AiMessage, uuid.UUID(exchange["message_id"])) is None


def test_parent_expiry_removes_feedback_even_when_feedback_is_recent(exchange):
    feedback = candidate(exchange)
    with SessionLocal() as db:
        db.get(AiConversation, uuid.UUID(exchange["conversation_id"])).updated_at = datetime.now(
            UTC
        ) - timedelta(days=31)
        db.commit()
    assert (
        client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=exchange["headers"]).status_code
        == 404
    )
    client.get("/api/v1/ai/assistant/conversations", headers=exchange["headers"])
    with SessionLocal() as db:
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None
        assert db.get(AiSearchSession, uuid.UUID(feedback["session_id"])) is None
        assert db.get(AiConversation, uuid.UUID(exchange["conversation_id"])) is None


def test_expiry_skips_locked_conversations_then_cleans_feedback(exchange):
    feedback = candidate(exchange)
    with SessionLocal() as db:
        conversation_id = uuid.UUID(exchange["conversation_id"])
        db.get(AiConversation, conversation_id).updated_at = datetime.now(UTC) - timedelta(days=31)
        db.commit()
        db.scalar(
            select(AiConversation).where(AiConversation.id == conversation_id).with_for_update()
        )
        with SessionLocal() as maintenance:
            expire_history(maintenance, get_settings())
            maintenance.commit()
            assert maintenance.get(AiConversation, conversation_id) is not None
        db.rollback()
    with SessionLocal() as db:
        expire_history(db, get_settings())
        db.commit()
        assert db.get(AiConversation, conversation_id) is None
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None


def test_legacy_untraceable_answer_cannot_be_shared_as_verified_feedback(exchange):
    with SessionLocal() as db:
        message = db.get(AiMessage, uuid.UUID(exchange["message_id"]))
        message.response_json = {
            k: v for k, v in message.response_json.items() if k != "feedback_provenance"
        }
        db.commit()
    assert submit(exchange, share_for_review=True).status_code == 409


def test_bridge_does_not_add_fake_search_metrics(exchange):
    def metrics():
        response = client.get("/api/v1/operations/metrics", headers=AUTH)
        assert response.status_code == 200, response.text
        return [
            line
            for line in response.text.splitlines()
            if line.startswith(
                (
                    "modelryx_ai_search_interpretations",
                    "modelryx_engineering_search_queries",
                )
            )
        ]

    before = metrics()
    candidate(exchange)
    assert metrics() == before


def test_followup_feedback_stays_bound_to_the_selected_answer(exchange):
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=exchange["headers"],
        json={
            "conversation_id": exchange["conversation_id"],
            "message": "Summarize this item",
            "context": {
                "item": {"item_id": exchange["item_id"], "revision_id": exchange["revision_id"]}
            },
        },
    )
    assert response.status_code == 201, response.text
    first = candidate(exchange)
    second = candidate({**exchange, **response.json()})
    assert first["assistant"]["question"] == "What material is this?"
    assert second["assistant"]["question"] == "Summarize this item"
    assert first["assistant"]["message_id"] != second["assistant"]["message_id"]
    assert first["session_id"] != second["session_id"]


def test_tool_choice_edit_resets_review_and_unshares_original_exchange(exchange):
    feedback = candidate(
        exchange,
        kind="tool_choice",
        share_for_review=True,
        expected_tool={
            "name": "search_items",
            "arguments": {"request": {"limit": 10}},
        },
    )
    assert review(feedback).status_code == 200
    path = f"/api/v1/ai/feedback/{feedback['id']}"
    payload = {
        "expected_version": 2,
        "proposed_correction": "Read this specific revision",
        "expected_tool": {
            "name": "get_item_revision",
            "arguments": {
                "item_id": exchange["item_id"],
                "revision_id": exchange["revision_id"],
            },
        },
    }
    response = client.put(path, headers=exchange["headers"], json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "PENDING"
    assert response.json()["kind"] == "tool_choice"
    assert response.json()["expected_tool"]["name"] == "get_item_revision"
    assert response.json()["review"] is None
    assert client.get(path, headers=AUTH).status_code == 404
    assert client.put(path, headers=exchange["headers"], json=payload).status_code == 409


def test_expired_locked_conversation_is_not_replayed(exchange):
    conversation_id = uuid.UUID(exchange["conversation_id"])
    with SessionLocal() as db:
        db.get(AiConversation, conversation_id).updated_at = datetime.now(UTC) - timedelta(days=31)
        db.commit()
        db.scalar(
            select(AiConversation).where(AiConversation.id == conversation_id).with_for_update()
        )
        response = client.get(
            f"/api/v1/ai/assistant/conversations/{conversation_id}", headers=exchange["headers"]
        )
        assert response.status_code == 404
        listed = client.get("/api/v1/ai/assistant/conversations", headers=exchange["headers"])
        assert str(conversation_id) not in [row["id"] for row in listed.json()]
        db.rollback()


def test_orphaned_bridge_is_purged_after_parent_deleted_outside_api(exchange):
    feedback = candidate(exchange)
    with SessionLocal() as db:
        db.execute(
            delete(AiConversation).where(
                AiConversation.id == uuid.UUID(exchange["conversation_id"])
            )
        )
        db.commit()
        assert db.get(AiSearchSession, uuid.UUID(feedback["session_id"])) is not None
    response = client.get("/api/v1/ai/feedback", headers=exchange["headers"])
    assert response.status_code == 200
    assert response.json() == []
    with SessionLocal() as db:
        assert db.get(AiSearchSession, uuid.UUID(feedback["session_id"])) is None
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None


def test_expected_tool_sources_are_authorized_and_arguments_bounded(exchange):
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(exchange["revision_id"])).state = "DRAFT"
        db.commit()
    tool = {
        "name": "get_item_revision",
        "arguments": {
            "item_id": exchange["item_id"],
            "revision_id": exchange["revision_id"],
        },
    }
    denied = submit(exchange, kind="tool_choice", expected_tool=tool)
    assert denied.status_code == 404
    assert denied.json()["detail"] == "Feedback evidence is unavailable"
    oversized = submit(
        exchange,
        kind="tool_choice",
        expected_tool={
            "name": "search_items",
            "arguments": {"request": {"text": {"terms": ["x" * 17000]}}},
        },
    )
    assert oversized.status_code == 413


def test_large_evidence_answer_remains_available_but_feedback_requires_qualification(
    exchange, monkeypatch
):
    from types import SimpleNamespace

    from modelryx.assistant.models import AssistantReference

    reference = AssistantReference(
        type="REVISION",
        item_id=exchange["item_id"],
        revision_id=exchange["revision_id"],
        item_number="test",
        label="test",
    )
    monkeypatch.setattr(
        "modelryx.assistant.service.AssistantToolGateway.execute",
        lambda *args: (
            "get_item",
            SimpleNamespace(
                answer="Large reference set", references=[reference] * 201, actions=[], summary={}
            ),
            1,
        ),
    )
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=exchange["headers"],
        json={
            "message": "Summarize this item",
            "context": {
                "item": {
                    "item_id": exchange["item_id"],
                    "revision_id": exchange["revision_id"],
                }
            },
        },
    )
    assert response.status_code == 201, response.text
    assert len(response.json()["references"]) == 201
    assert submit({**exchange, **response.json()}).status_code == 409


def test_assistant_history_withholds_answer_after_metadata_change(exchange):
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(exchange["revision_id"])).metadata_json = {"changed": True}
        db.commit()
    response = client.get(
        f"/api/v1/ai/assistant/conversations/{exchange['conversation_id']}",
        headers=exchange["headers"],
    )
    assert response.status_code == 200
    stored = next(row for row in response.json()["messages"] if row["id"] == exchange["message_id"])
    assert stored["response"] == {}
    assert exchange["answer"] not in stored["content"]


def test_owner_can_withdraw_sharing_after_correction_source_access_is_revoked(exchange):
    feedback = candidate(
        exchange,
        kind="tool_choice",
        share_for_review=True,
        expected_tool={
            "name": "get_item_revision",
            "arguments": {
                "item_id": exchange["item_id"],
                "revision_id": exchange["revision_id"],
            },
        },
    )
    assert review(feedback).status_code == 200
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(exchange["revision_id"])).state = "DRAFT"
        db.commit()
    path = f"/api/v1/ai/feedback/{feedback['id']}/unshare"
    assert client.post(path, headers=AUTH).status_code == 404
    response = client.post(path, headers=exchange["headers"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["share_for_review"] is False
    assert body["state"] == "PENDING"
    assert body["version"] == 3
    assert body["assistant"] is None
    assert client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).status_code == 404
    assert client.post(path, headers=exchange["headers"]).json()["version"] == 3
    with SessionLocal() as db:
        stored = db.get(AiSearchFeedback, uuid.UUID(feedback["id"]))
        assert stored.interpretation_json[KEY]["expected_tool"]["name"] == "get_item_revision"
        assert (
            len(
                list(
                    db.scalars(
                        select(AuditLog).where(
                            AuditLog.entity_id == stored.id,
                            AuditLog.action == "ai.feedback.unshared",
                        )
                    )
                )
            )
            == 1
        )
