import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from conftest import LEGACY_TEST_ROLES
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.feedback import KEY, source_version
from modelryx.engineering_search.models import SearchRequest
from modelryx.models import AiSearchFeedback, AiSearchSession, AuditLog, Item, Revision, User
from sqlalchemy import select

client = TestClient(app)


def identity(role="reader"):
    subject = f"feedback-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        user = User(external_subject=subject, display_name=subject, role=role, is_active=True)
        db.add(user)
        db.commit()
        user_id = user.id
    principal = Principal(subject, subject, LEGACY_TEST_ROLES[role])
    return user_id, principal, {"Authorization": "Bearer " + create_access_token(principal)}


@pytest.fixture
def candidate_context():
    user_id, principal, headers = identity()
    request = SearchRequest().model_dump(mode="json")
    event_id = str(uuid.uuid4())
    with SessionLocal() as db:
        session = AiSearchSession(
            created_by=user_id,
            current_request_json=request,
            history_json=[{"event_id": event_id, "request": request, "source_versions": []}],
        )
        db.add(session)
        db.commit()
        session_id = str(session.id)
    return user_id, principal, headers, session_id, event_id


def create(context, **changes):
    _, _, headers, session_id, event_id = context
    payload = {
        "category": "incorrect_interpretation",
        "search_event_id": event_id,
        "comment": "private-comment-unique",
        "proposed_correction": "Use missing material",
        "corrected_request": {"filters": {"material_presence": "missing"}},
        **changes,
    }
    return client.post(
        f"/api/v1/ai/search/sessions/{session_id}/feedback", headers=headers, json=payload
    )


def candidate(context, **changes):
    response = create(context, **changes)
    assert response.status_code == 201, response.text
    feedback_id = response.json()["id"]
    read = client.get(f"/api/v1/ai/feedback/{feedback_id}", headers=context[2])
    assert read.status_code == 200, read.text
    return read.json()


def review(feedback, headers=AUTH, **changes):
    return client.post(
        f"/api/v1/ai/feedback/{feedback['id']}/review",
        headers=headers,
        json={
            "expected_version": feedback["version"],
            "decision": "APPROVED_FOR_EVALUATION",
            "note": "Independent expected-filter check",
            **changes,
        },
    )


def test_private_feedback_is_owner_only_even_for_admin(candidate_context):
    feedback = candidate(candidate_context)
    path = f"/api/v1/ai/feedback/{feedback['id']}"
    assert feedback["state"] == "PENDING"
    assert feedback["evidence_available"] is True
    assert client.get(path, headers=AUTH).status_code == 404
    assert (
        client.post(
            path + "/review",
            headers=AUTH,
            json={
                "expected_version": 1,
                "decision": "REJECTED",
                "note": "No consent",
            },
        ).status_code
        == 404
    )
    queue = client.get("/api/v1/ai/feedback/review-queue", headers=AUTH)
    assert feedback["id"] not in [row["id"] for row in queue.json()]
    assert (
        client.get("/api/v1/ai/feedback/review-queue", headers=candidate_context[2]).status_code
        == 403
    )
    other = identity()[2]
    assert client.get(path, headers=other).status_code == 404
    assert client.delete(path, headers=other).status_code == 404
    assert client.put(path, headers=other, json={"expected_version": 1}).status_code == 404
    mine = client.get("/api/v1/ai/feedback", headers=candidate_context[2])
    assert feedback["id"] in [row["id"] for row in mine.json()]


def test_shared_feedback_review_is_versioned_audited_and_never_executed(candidate_context):
    feedback = candidate(candidate_context, share_for_review=True)
    queue = client.get("/api/v1/ai/feedback/review-queue", headers=AUTH)
    assert feedback["id"] in [row["id"] for row in queue.json()]
    response = review(feedback)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "APPROVED_FOR_EVALUATION"
    assert response.json()["version"] == 2
    assert review(feedback).status_code == 409
    with SessionLocal() as db:
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        assert session.current_request_json["filters"]["material_presence"] is None
        logs = list(
            db.scalars(select(AuditLog).where(AuditLog.entity_id == uuid.UUID(feedback["id"])))
        )
        assert {log.action for log in logs} == {"ai.feedback.created", "ai.feedback.reviewed"}
        assert all("private-comment-unique" not in str(log.details_json) for log in logs)
        assert all("Use missing material" not in str(log.details_json) for log in logs)


def test_self_review_requires_an_independent_administrator():
    user_id, principal, headers = identity("administrator")
    event_id = str(uuid.uuid4())
    with SessionLocal() as db:
        request = SearchRequest().model_dump(mode="json")
        session = AiSearchSession(
            created_by=user_id,
            current_request_json=request,
            history_json=[{"event_id": event_id, "request": request}],
        )
        db.add(session)
        db.commit()
        session_id = str(session.id)
    feedback = candidate((user_id, principal, headers, session_id, event_id), share_for_review=True)
    response = review(feedback, headers=headers)
    assert response.status_code == 409
    assert "independent" in response.text


def test_owner_edit_resets_review_unshares_and_rejects_lost_updates(candidate_context):
    feedback = candidate(candidate_context, share_for_review=True)
    approved = review(feedback).json()
    path = f"/api/v1/ai/feedback/{feedback['id']}"
    assert (
        client.put(
            path,
            headers=candidate_context[2],
            json={
                "expected_version": 1,
                "comment": "outdated edit",
            },
        ).status_code
        == 409
    )
    response = client.put(
        path,
        headers=candidate_context[2],
        json={
            "expected_version": approved["version"],
            "comment": "withdraw sharing",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "PENDING"
    assert response.json()["review"] is None
    assert response.json()["share_for_review"] is False
    assert client.get(path, headers=AUTH).status_code == 404
    assert review(response.json()).status_code == 404


@pytest.mark.parametrize(
    "changes",
    [
        {"proposed_correction": None},
        {"proposed_correction": "   "},
        {"corrected_request": None},
    ],
)
def test_approval_requires_a_correction_and_valid_expected_filters(candidate_context, changes):
    feedback = candidate(candidate_context, share_for_review=True, **changes)
    assert review(feedback).status_code == 409
    rejected = review(feedback, decision="REJECTED")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "REJECTED"


def attach_source(context):
    source_owner = identity("administrator")[0]
    with SessionLocal() as db:
        item = Item(
            part_number=f"feedback-{uuid.uuid4().hex}",
            name="Feedback evidence",
            created_by=source_owner,
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="STEP",
            native_format="STEP",
            metadata_json={},
            state="READY",
            created_by=source_owner,
        )
        db.add(revision)
        db.flush()
        item.current_revision_id = revision.id
        db.flush()
        version = source_version(db, context[1], item.id, revision.id)
        session = db.get(AiSearchSession, uuid.UUID(context[3]))
        session.history_json = [{**session.history_json[0], "source_versions": [version]}]
        db.commit()
        return item.id, revision.id


@pytest.mark.parametrize("change", ["metadata", "archived", "revoked", "disabled"])
def test_stale_or_revoked_evidence_is_redacted_and_cannot_be_approved(candidate_context, change):
    item_id, revision_id = attach_source(candidate_context)
    feedback = candidate(candidate_context, share_for_review=True)
    assert len(feedback["source_versions"]) == 1
    with SessionLocal() as db:
        if change == "metadata":
            db.get(Revision, revision_id).metadata_json = {"material": "changed"}
        elif change == "archived":
            db.get(Item, item_id).status = "ARCHIVED"
        elif change == "revoked":
            db.get(Revision, revision_id).state = "DRAFT"
        else:
            db.get(User, candidate_context[0]).is_active = False
        db.commit()
    response = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["evidence_available"] is False
    assert body["comment"] is None
    assert body["interpretation"] is None
    assert body["corrected_request"] is None
    assert body["source_versions"] == []
    assert review(feedback).status_code == 409


def test_feedback_binds_to_the_selected_event_and_rejects_unknown_events(candidate_context):
    with SessionLocal() as db:
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        latest = SearchRequest(filters={"material_presence": "missing"}).model_dump(mode="json")
        session.history_json = [
            *session.history_json,
            {
                "event_id": str(uuid.uuid4()),
                "request": latest,
                "source_versions": [],
            },
        ]
        session.current_request_json = latest
        db.commit()
    first = candidate(candidate_context)
    assert first["interpretation"]["filters"]["material_presence"] is None
    assert first["search_event_id"] == candidate_context[4]
    assert create(candidate_context, search_event_id=str(uuid.uuid4())).status_code == 409
    latest = candidate(candidate_context, search_event_id=None)
    assert latest["interpretation"]["filters"]["material_presence"] == "missing"


def test_retention_is_not_extended_by_edit_and_deletion_removes_candidate(candidate_context):
    feedback = candidate(candidate_context)
    path = f"/api/v1/ai/feedback/{feedback['id']}"
    edited = client.put(path, headers=candidate_context[2], json={"expected_version": 1}).json()
    assert edited["expires_at"] == feedback["expires_at"]
    with SessionLocal() as db:
        db.get(AiSearchFeedback, uuid.UUID(feedback["id"])).created_at = datetime.now(
            UTC
        ) - timedelta(days=31)
        db.commit()
    assert client.get(path, headers=candidate_context[2]).status_code == 404
    assert client.get("/api/v1/ai/feedback", headers=candidate_context[2]).json() == []
    with SessionLocal() as db:
        assert db.get(AiSearchFeedback, uuid.UUID(feedback["id"])) is None
    fresh = candidate(candidate_context)
    assert (
        client.delete(
            f"/api/v1/ai/feedback/{fresh['id']}", headers=candidate_context[2]
        ).status_code
        == 204
    )
    assert (
        client.get(f"/api/v1/ai/feedback/{fresh['id']}", headers=candidate_context[2]).status_code
        == 404
    )


def test_legacy_feedback_is_private_and_cannot_be_silently_promoted(candidate_context):
    with SessionLocal() as db:
        feedback = AiSearchFeedback(
            created_by=candidate_context[0],
            session_id=uuid.UUID(candidate_context[3]),
            category="other",
            interpretation_json=SearchRequest().model_dump(mode="json"),
        )
        db.add(feedback)
        db.commit()
        path = f"/api/v1/ai/feedback/{feedback.id}"
    assert client.get(path, headers=AUTH).status_code == 404
    assert (
        client.put(
            path,
            headers=candidate_context[2],
            json={
                "expected_version": 0,
                "share_for_review": True,
            },
        ).status_code
        == 409
    )
    assert client.delete(path, headers=candidate_context[2]).status_code == 204


def test_source_change_between_search_and_submission_requires_new_search(candidate_context):
    _, revision_id = attach_source(candidate_context)
    with SessionLocal() as db:
        db.get(Revision, revision_id).metadata_json = {"mass": 3}
        db.commit()
    assert create(candidate_context).status_code == 409


def test_correction_sources_are_authorized_before_retaining_them(candidate_context):
    _, revision_id = attach_source(candidate_context)
    with SessionLocal() as db:
        db.get(Revision, revision_id).state = "DRAFT"
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        session.history_json = [{**session.history_json[0], "source_versions": []}]
        db.commit()
    assert (
        create(
            candidate_context,
            corrected_request={
                "similarity": {"source_item_revision_id": str(revision_id)},
            },
        ).status_code
        == 404
    )


def test_corrected_request_is_bounded_and_review_notes_are_required(candidate_context):
    assert (
        create(
            candidate_context,
            corrected_request={
                "text": {"terms": ["x" * 17000]},
            },
        ).status_code
        == 413
    )
    feedback = candidate(candidate_context, share_for_review=True)
    assert review(feedback, note="   ").status_code == 422
    assert create(candidate_context, corrected_request={"unknown_filter": True}).status_code == 422


def test_api_search_generates_traceable_feedback_without_storing_raw_question():
    response = client.post(
        "/api/v1/ai/search",
        headers=AUTH,
        json={
            "query": f"find parts named {uuid.uuid4().hex}",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["search_event_id"]
    feedback = client.post(
        f"/api/v1/ai/search/sessions/{body['session_id']}/feedback",
        headers=AUTH,
        json={"category": "missing_result", "search_event_id": body["search_event_id"]},
    )
    assert feedback.status_code == 201, feedback.text
    with SessionLocal() as db:
        stored = db.get(AiSearchFeedback, uuid.UUID(feedback.json()["id"]))
        meta = stored.interpretation_json[KEY]
        assert len(meta["query_sha256"]) == 64
        assert "query" not in stored.interpretation_json
        session = db.get(AiSearchSession, uuid.UUID(body["session_id"]))
        assert session.history_json[-1]["query"] is None


def test_creation_retries_are_idempotent_but_payload_changes_conflict(candidate_context):
    submission_id = str(uuid.uuid4())
    first = create(candidate_context, client_feedback_id=submission_id)
    second = create(candidate_context, client_feedback_id=submission_id)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert (
        create(
            candidate_context, client_feedback_id=submission_id, comment="different submission"
        ).status_code
        == 409
    )
    with SessionLocal() as db:
        logs = list(
            db.scalars(select(AuditLog).where(AuditLog.entity_id == uuid.UUID(first.json()["id"])))
        )
        assert len(logs) == 1


def test_feedback_per_session_limit_is_enforced(candidate_context):
    with SessionLocal() as db:
        db.add_all(
            [
                AiSearchFeedback(
                    created_by=candidate_context[0],
                    session_id=uuid.UUID(candidate_context[3]),
                    category="other",
                    interpretation_json={},
                )
                for _ in range(50)
            ]
        )
        db.commit()
    response = create(candidate_context)
    assert response.status_code == 409
    assert "Maximum feedback" in response.text


def test_item_without_revision_has_traceable_item_provenance(candidate_context):
    with SessionLocal() as db:
        item = Item(
            part_number=f"feedback-{uuid.uuid4().hex}",
            name="Unprocessed item",
            created_by=candidate_context[0],
        )
        db.add(item)
        db.flush()
        version = source_version(db, candidate_context[1], item.id)
        assert version["revision_id"] is None
        assert version["scope"] == "item"
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        session.history_json = [{**session.history_json[0], "source_versions": [version]}]
        db.commit()
    feedback = candidate(candidate_context, share_for_review=True)
    assert feedback["evidence_available"] is True
    assert review(feedback).status_code == 200


def test_owner_can_replace_a_stale_correction_without_rebasing_original_evidence(candidate_context):
    _, revision_id = attach_source(candidate_context)
    with SessionLocal() as db:
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        session.history_json = [{**session.history_json[0], "source_versions": []}]
        db.commit()
    feedback = candidate(
        candidate_context,
        share_for_review=True,
        corrected_request={
            "similarity": {"source_item_revision_id": str(revision_id)},
        },
    )
    assert len(feedback["correction_versions"]) == 1
    with SessionLocal() as db:
        db.get(Revision, revision_id).metadata_json = {"changed": True}
        db.commit()
    path = f"/api/v1/ai/feedback/{feedback['id']}"
    assert client.get(path, headers=candidate_context[2]).json()["evidence_available"] is False
    response = client.put(
        path,
        headers=candidate_context[2],
        json={
            "expected_version": 1,
            "share_for_review": True,
            "proposed_correction": "Use missing material instead of similarity",
            "corrected_request": {"filters": {"material_presence": "missing"}},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["evidence_available"] is True
    assert response.json()["correction_versions"] == []
    assert review(response.json()).status_code == 200


def test_search_history_with_changed_sources_is_withheld(candidate_context):
    _, revision_id = attach_source(candidate_context)
    path = f"/api/v1/ai/search/sessions/{candidate_context[3]}"
    assert client.get(path, headers=candidate_context[2]).status_code == 200
    with SessionLocal() as db:
        db.get(Revision, revision_id).metadata_json = {"changed": True}
        db.commit()
    assert client.get(path, headers=candidate_context[2]).status_code == 404


def test_search_feedback_can_be_unshared_after_source_revocation(candidate_context):
    _, revision_id = attach_source(candidate_context)
    feedback = candidate(
        candidate_context,
        share_for_review=True,
        corrected_request={
            "similarity": {"source_item_revision_id": str(revision_id)},
        },
    )
    assert review(feedback).status_code == 200
    with SessionLocal() as db:
        db.get(Revision, revision_id).state = "DRAFT"
        db.commit()
    path = f"/api/v1/ai/feedback/{feedback['id']}/unshare"
    response = client.post(path, headers=candidate_context[2])
    assert response.status_code == 200, response.text
    assert response.json()["share_for_review"] is False
    assert response.json()["version"] == 3
    assert client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).status_code == 404
    assert client.post(path, headers=candidate_context[2]).json()["version"] == 3


def test_followup_reauthorizes_previous_source_before_interpretation(
    candidate_context, monkeypatch
):
    _, revision_id = attach_source(candidate_context)
    with SessionLocal() as db:
        session = db.get(AiSearchSession, uuid.UUID(candidate_context[3]))
        session.current_request_json = SearchRequest(
            similarity={
                "source_item_revision_id": revision_id,
            }
        ).model_dump(mode="json")
        db.get(Revision, revision_id).state = "DRAFT"
        db.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("Interpreter must not receive an unauthorized historical source")

    monkeypatch.setattr(
        "modelryx.engineering_search.interpreter.AISearchInterpreter.interpret", forbidden
    )
    response = client.post(
        "/api/v1/ai/search",
        headers=candidate_context[2],
        json={
            "query": "also filter by missing material",
            "session_id": candidate_context[3],
        },
    )
    assert response.status_code == 404
