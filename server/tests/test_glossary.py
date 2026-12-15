"""Organization glossary (L3): learned from reviewed feedback, activated by an administrator."""

import uuid

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.glossary import (
    GlossaryEntry,
    apply_glossary,
    glossary_payload,
    proposal_from_feedback,
)
from modelryx.engineering_search.models import AISearchRequest
from modelryx.models import AiSearchFeedback, AuditLog, GlossaryTerm
from sqlalchemy import select
from test_ai_feedback import identity

client = TestClient(app)


@pytest.fixture
def word():
    """A unique organization word, so tests on the shared database do not collide."""
    value = f"zq{uuid.uuid4().hex[:6]}"
    yield value
    with SessionLocal() as db:
        for row in db.scalars(select(GlossaryTerm).where(GlossaryTerm.term == value)):
            db.delete(row)
        db.commit()


def _search(headers, query):
    response = client.post("/api/v1/ai/search", headers=headers, json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()


def _approved_correction(word, corrected_request, headers=None):
    """A user searches with an organization word and an independent admin approves the fix."""
    headers = headers or identity("reader")[2]
    body = _search(headers, f"find {word} brackets")
    feedback = client.post(
        f"/api/v1/ai/search/sessions/{body['session_id']}/feedback",
        headers=headers,
        json={
            "category": "incorrect_interpretation",
            "search_event_id": body["search_event_id"],
            "proposed_correction": f"{word} is our word for this",
            "corrected_request": corrected_request,
            "share_for_review": True,
        },
    )
    assert feedback.status_code == 201, feedback.text
    review = client.post(
        f"/api/v1/ai/feedback/{feedback.json()['id']}/review",
        headers=AUTH,
        json={
            "expected_version": 1,
            "decision": "APPROVED_FOR_EVALUATION",
            "note": "Checked the expected filters",
        },
    )
    assert review.status_code == 200, review.text
    return feedback.json()["id"]


def _terms(word, status="PROPOSED"):
    response = client.get(f"/api/v1/ai/glossary?status={status}", headers=AUTH)
    assert response.status_code == 200, response.text
    return [row for row in response.json() if row["term"] == word]


STAINLESS = {
    "text": {"terms": ["brackets"]},
    "filters": {"material": {"family": "stainless_steel", "raw": "stainless steel"}},
}


def test_rewrite_is_whole_word_longest_first_and_single_pass() -> None:
    glossary = [
        GlossaryEntry("ss", "stainless steel"),
        GlossaryEntry("ss bkt", "stainless steel bracket"),
        GlossaryEntry("steel", "ss"),
    ]
    rewritten, applied = apply_glossary("Find SS BKT and ss parts, not ssd or bss", glossary)
    assert rewritten == "Find stainless steel bracket and stainless steel parts, not ssd or bss"
    assert [entry.term for entry in applied] == ["ss bkt", "ss"]
    payload, notes = glossary_payload(AISearchRequest(query="find bkt"), [])
    assert payload.query == "find bkt" and notes == []


def test_approved_correction_proposes_a_term_that_does_nothing_until_activated(word) -> None:
    feedback_id = _approved_correction(word, STAINLESS)
    [proposal] = _terms(word)
    assert proposal["meaning"] == "stainless steel"
    assert proposal["origin"] == "feedback" and proposal["support_count"] == 1
    # Not active yet: search still reads the word as text.
    before = _search(AUTH, f"find {word} brackets")
    assert word in before["interpretation"]["text"]["terms"]
    assert before["interpretation"]["filters"]["material"] is None

    # A second, independent correction adds support instead of a second row.
    _approved_correction(word, STAINLESS)
    [proposal] = _terms(word)
    assert proposal["support_count"] == 2

    activated = client.post(
        f"/api/v1/ai/glossary/{proposal['id']}/status", headers=AUTH, json={"status": "ACTIVE"}
    )
    assert activated.status_code == 200, activated.text
    after = _search(identity("reader")[2], f"Find {word.upper()} brackets")
    assert after["interpretation"]["filters"]["material"]["family"] == "stainless_steel"
    assert word not in after["interpretation"]["text"]["terms"]
    assert f'Organization glossary: read "{word}" as "stainless steel".' in after["warnings"]
    # Everyone can see the active glossary; proposals are for administrators.
    reader = identity("reader")[2]
    listed = client.get("/api/v1/ai/glossary", headers=reader).json()
    assert word in [row["term"] for row in listed]
    assert client.get("/api/v1/ai/glossary?status=PROPOSED", headers=reader).status_code == 403

    retired = client.post(
        f"/api/v1/ai/glossary/{proposal['id']}/status", headers=AUTH, json={"status": "RETIRED"}
    )
    assert retired.status_code == 200
    assert word in _search(AUTH, f"find {word} brackets")["interpretation"]["text"]["terms"]
    with SessionLocal() as db:
        actions = set(
            db.scalars(
                select(AuditLog.action).where(
                    AuditLog.entity_id == uuid.UUID(proposal["id"]),
                    AuditLog.entity_type == "glossary_term",
                )
            )
        )
        assert actions == {"ai.glossary.activated", "ai.glossary.retired"}
        stored = db.get(AiSearchFeedback, uuid.UUID(feedback_id))
        assert proposal_from_feedback(stored) == GlossaryEntry(word, "stainless steel")


def test_text_synonyms_and_what_is_not_learned(word) -> None:
    _approved_correction(word, {"text": {"terms": ["bracket", "brackets"]}})
    [proposal] = _terms(word)
    assert proposal["meaning"] == "bracket"
    other = f"{word}x"
    try:
        # Two dropped words, or a correction that only changes filters, teach nothing.
        _approved_correction(other, {"text": {"terms": []}, "filters": STAINLESS["filters"]})
        _approved_correction(other, {"text": {"terms": ["brackets"]}})
        assert _terms(other) == []
        learned = client.post("/api/v1/ai/glossary/learn", headers=AUTH)
        assert learned.status_code == 200 and learned.json()["examined"] >= 3
        assert _terms(other) == []
        assert len(_terms(word)) == 1
    finally:
        with SessionLocal() as db:
            for row in db.scalars(select(GlossaryTerm).where(GlossaryTerm.term == other)):
                db.delete(row)
            db.commit()


def test_rejected_or_private_feedback_teaches_nothing(word) -> None:
    headers = identity("reader")[2]
    body = _search(headers, f"find {word} brackets")
    created = client.post(
        f"/api/v1/ai/search/sessions/{body['session_id']}/feedback",
        headers=headers,
        json={
            "category": "incorrect_interpretation",
            "search_event_id": body["search_event_id"],
            "proposed_correction": "x",
            "corrected_request": STAINLESS,
            "share_for_review": True,
        },
    ).json()
    rejected = client.post(
        f"/api/v1/ai/feedback/{created['id']}/review",
        headers=AUTH,
        json={"expected_version": 1, "decision": "REJECTED", "note": "Not our word"},
    )
    assert rejected.status_code == 200
    client.post("/api/v1/ai/glossary/learn", headers=AUTH)
    assert _terms(word) == []


def test_manual_terms_one_meaning_at_a_time_and_admin_only(word) -> None:
    reader = identity("reader")[2]
    # A learned proposal exists before an administrator adds another meaning by hand.
    _approved_correction(word, STAINLESS)
    [proposal] = _terms(word)
    payload = {"term": f" {word.upper()} ", "meaning": "Bracket", "notes": "Shop-floor slang"}
    assert client.post("/api/v1/ai/glossary", headers=reader, json=payload).status_code == 403
    created = client.post("/api/v1/ai/glossary", headers=AUTH, json=payload)
    assert created.status_code == 201, created.text
    row = created.json()
    assert (row["term"], row["meaning"], row["status"], row["origin"]) == (
        word,
        "Bracket",
        "ACTIVE",
        "manual",
    )
    clash = client.post("/api/v1/ai/glossary", headers=AUTH, json={**payload, "meaning": "x"})
    assert clash.status_code == 409
    for bad in (
        {"term": "a b c d e f g h i j k l m n o p q r s t u v", "meaning": "x"},
        {"term": word, "meaning": word},
        {"term": word, "meaning": f"big {word}"},
        {"term": "<script>", "meaning": "x"},
    ):
        assert client.post("/api/v1/ai/glossary", headers=AUTH, json=bad).status_code == 422
    # The learned meaning cannot be activated while another meaning is active.
    response = client.post(
        f"/api/v1/ai/glossary/{proposal['id']}/status", headers=AUTH, json={"status": "ACTIVE"}
    )
    assert response.status_code == 409
    assert "Bracket" in _search(reader, f"find {word}")["warnings"][0]


def test_ask_modelryx_search_uses_the_glossary(word) -> None:
    created = client.post(
        "/api/v1/ai/glossary", headers=AUTH, json={"term": word, "meaning": "stainless steel"}
    )
    assert created.status_code == 201
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=identity("reader")[2],
        json={"message": f"Find {word} brackets", "context": {}},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["intent"] == "ENGINEERING_SEARCH", body
    assert f'Organization glossary: read "{word}" as "stainless steel".' in body["answer"]
    assert body["references"] == [] or all(
        ref["type"] == "SEARCH_RESULT" for ref in body["references"]
    )
