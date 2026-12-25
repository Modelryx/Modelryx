"""Saved 3D views that are attached to an approval request."""

import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    Item,
    ItemProject,
    ModelView,
    Project,
    ProjectMember,
    Revision,
)
from modelryx.services.item_purge import purge_item_records
from modelryx.services.revision_purge import purge_revision_records
from sqlalchemy import select
from test_ai_feedback import identity
from test_model_views import STATE, Setup, _delete, _patch, _view

client = TestClient(app)


class Review(Setup):
    """The revision's current content is version 2; views of version 1 are outdated."""

    def __init__(self):
        super().__init__()
        self.requests = (
            f"/api/v1/items/{self.item_id}/revisions/{self.revision_id}/approval-requests"
        )

    def view(self, headers, name="Crack", **changes):
        return self.saved(headers, name, **{"snapshot_id": str(self.version_2), **changes})["id"]

    def submit(self, *view_ids, headers=None, **changes):
        return client.post(
            self.requests,
            headers=headers or self.owner,
            json={"comment": "Please check", "view_ids": list(view_ids), **changes},
        )

    def submitted(self, *view_ids, **changes):
        response = self.submit(*view_ids, **changes)
        assert response.status_code == 201, response.text
        return response.json()

    def inbox(self, headers):
        response = client.get("/api/v1/approval-requests/inbox", headers=headers)
        assert response.status_code == 200, response.text
        return next(
            row["approval"]
            for row in response.json()
            if row["approval"]["revision_id"] == str(self.revision_id)
        )


@pytest.fixture
def review():
    return Review()


def _names(approval):
    return [view["name"] for view in approval["views"]]


def test_reviewers_get_the_chosen_views_with_the_request(review) -> None:
    shared = review.view(review.reviewer, "Weld", scope="SHARED", description="Too thin here")
    own = review.view(review.owner, "crack")
    review.view(review.owner, "Not chosen")
    approval = review.submitted(shared, own)
    # Once each and in the order of their names, for everyone who sees the request.
    assert _names(approval) == ["crack", "Weld"]
    assert review.inbox(review.reviewer)["views"] == approval["views"]
    listed = client.get(review.requests, headers=review.reader).json()
    assert listed[0]["views"] == approval["views"]
    assert approval["views"][1]["description"] == "Too thin here"
    # A personal view that was chosen is opened by the reviewer, through the copy only.
    copied = _view(approval["views"][0]["id"], review.reviewer)
    assert copied.status_code == 200, copied.text
    assert copied.json()["state"] == STATE
    assert copied.json()["scope"] == "REVIEW"
    assert copied.json()["version_number"] == 2
    assert _view(own, review.reviewer).status_code == 404
    with SessionLocal() as db:
        details = db.scalar(
            select(AuditLog.details_json).where(AuditLog.entity_id == uuid.UUID(approval["id"]))
        )
    assert details["views"] == ["Weld", "crack"]


def test_the_copy_stays_as_it_was_submitted(review) -> None:
    own = review.view(review.owner, "Crack", scope="SHARED")
    other = review.view(review.owner, "Hole", scope="SHARED")
    approval = review.submitted(own, other)
    changed = {**STATE, "explosion": 1}
    assert (
        _patch(
            own, review.owner, name="Else", state=changed, snapshot_id=str(review.version_2)
        ).status_code
        == 200
    )
    assert _delete(other, review.owner).status_code == 204
    assert _names(review.inbox(review.reviewer)) == ["Crack", "Hole"]
    for view in approval["views"]:
        assert _view(view["id"], review.reviewer).json()["state"] == STATE
        for headers in (review.owner, review.admin):
            shown = _view(view["id"], headers).json()
            assert (shown["can_edit"], shown["can_delete"]) == (False, False)
            for response in (
                _patch(view["id"], headers, name="x"),
                _patch(view["id"], headers, scope="PERSONAL"),
                _delete(view["id"], headers),
            ):
                assert response.status_code == 409
                assert "cannot be changed" in response.json()["detail"]


def test_the_copy_remembers_the_view_of_the_cad_file(review) -> None:
    state = {**STATE, "pmi": "shown", "cadView": "MBD_B"}
    approval = review.submitted(review.view(review.owner, state=state))
    copied = _view(approval["views"][0]["id"], review.reviewer).json()
    assert copied["state"] == state


def test_views_stay_after_the_decision_and_can_be_sent_again(review) -> None:
    own = review.view(review.owner)
    approval = review.submitted(own)
    decided = client.post(
        f"/api/v1/approval-requests/{approval['id']}/decision",
        headers=review.reviewer,
        json={"decision": "REJECTED", "comment": "Too thin"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["views"] == approval["views"]
    again = review.submitted(own)
    withdrawn = client.post(
        f"/api/v1/approval-requests/{again['id']}/withdraw", headers=review.owner
    )
    assert _names(withdrawn.json()) == ["Crack"]
    # Both copies are in the list, next to the view itself, and names may repeat.
    views = client.get(review.url, headers=review.owner).json()["views"]
    assert sorted(view["scope"] for view in views) == ["PERSONAL", "REVIEW", "REVIEW"]
    views = client.get(review.url, headers=review.reader).json()["views"]
    assert [view["scope"] for view in views] == ["REVIEW", "REVIEW"]


def test_only_available_views_of_the_submitted_version_are_taken(review) -> None:
    good = review.view(review.owner, "Good")
    outdated = review.saved(review.owner, "Old version")["id"]
    private = review.view(review.reviewer, "Private")
    other = Review()
    elsewhere = other.view(other.owner, "Other revision", scope="SHARED")
    for bad in (outdated, private, elsewhere, str(uuid.uuid4())):
        refused = review.submit(good, bad)
        assert refused.status_code == 409, refused.text
        assert "Choose the views again" in refused.json()["detail"]
    # Nothing was submitted by the refused attempts.
    assert client.get(review.requests, headers=review.owner).json() == []
    approval = review.submitted(good, good)
    assert _names(approval) == ["Good"]
    copied = approval["views"][0]["id"]
    client.post(f"/api/v1/approval-requests/{approval['id']}/withdraw", headers=review.owner)
    assert review.submit(copied).status_code == 409


def _write_note(review, text="Too thin", headers=None):
    response = client.post(
        f"/api/v1/revisions/{review.revision_id}/model-notes",
        headers=headers or review.reviewer,
        json={
            "body": text,
            "snapshot_id": str(review.version_2),
            "occurrence_id": "model/Bracket:2",
            "part_name": "Bracket",
            "place": {"position": [0.5, 0, 1], "size": [0.08, 0.04, 0.01]},
            "state": STATE,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _open_notes(review, headers):
    rows = client.get("/api/v1/approval-requests/inbox", headers=headers).json()
    return next(
        row["open_notes"]
        for row in rows
        if row["approval"]["revision_id"] == str(review.revision_id)
    )


def test_an_approval_names_the_notes_that_are_still_open(review) -> None:
    first = _write_note(review)
    closed = _write_note(review)
    client.post(f"/api/v1/model-notes/{closed['id']}/close", headers=review.reviewer)
    approval = review.submitted()
    assert _open_notes(review, review.reviewer) == [
        {"id": first["id"], "number": 1, "part_name": "Bracket", "text": "Too thin"}
    ]
    third = _write_note(review, "x" * 500)
    shown = _open_notes(review, review.reviewer)
    assert [note["number"] for note in shown] == [1, 3]
    assert shown[1]["text"] == "x" * 200 + "…"

    def approve(*note_ids, decision="APPROVED"):
        return client.post(
            f"/api/v1/approval-requests/{approval['id']}/decision",
            headers=review.reviewer,
            json={"decision": decision, "comment": "Fine", "open_note_ids": list(note_ids)},
        )

    for known, missing in (([], "1, 3"), ([first["id"], closed["id"]], "3")):
        refused = approve(*known)
        assert refused.status_code == 409, refused.text
        assert f"3D model: {missing}. Confirm" in refused.json()["detail"]
    # Nothing was decided, and a client that does not know the field is refused too.
    old_client = client.post(
        f"/api/v1/approval-requests/{approval['id']}/decision",
        headers=review.reviewer,
        json={"decision": "APPROVED", "comment": "Fine"},
    )
    assert old_client.status_code == 409
    approved = approve(first["id"], third["id"], str(uuid.uuid4()))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "APPROVED"
    with SessionLocal() as db:
        details = db.scalar(
            select(AuditLog.details_json).where(
                AuditLog.entity_id == uuid.UUID(approval["id"]),
                AuditLog.action == "revision.approval_approved",
            )
        )
    assert details["open_notes"] == [1, 3]


def test_open_notes_do_not_stand_in_the_way_otherwise(review) -> None:
    note = _write_note(review)
    rejected = client.post(
        f"/api/v1/approval-requests/{review.submitted()['id']}/decision",
        headers=review.reviewer,
        json={"decision": "REJECTED", "comment": "See note 1"},
    )
    assert rejected.status_code == 200, rejected.text
    client.post(f"/api/v1/model-notes/{note['id']}/close", headers=review.owner)
    approval = review.submitted()
    assert _open_notes(review, review.reviewer) == []
    approved = client.post(
        f"/api/v1/approval-requests/{approval['id']}/decision",
        headers=review.reviewer,
        json={"decision": "APPROVED", "comment": "Fine"},
    )
    assert approved.status_code == 200, approved.text


def test_the_number_of_views_is_limited(review) -> None:
    ids = [review.view(review.owner, f"View {n}") for n in range(11)]
    assert review.submit(*ids).status_code == 422
    assert len(review.submitted(*ids[:10])["views"]) == 10


def test_a_request_without_views_works_as_before(review) -> None:
    response = client.post(review.requests, headers=review.owner, json={"comment": "Check"})
    assert response.status_code == 201, response.text
    assert response.json()["views"] == []
    assert review.inbox(review.reviewer)["views"] == []


def test_views_are_not_disclosed_without_read_access(review) -> None:
    approval = review.submitted(review.view(review.owner, "Secret"))
    outsider = identity("reviewer")[2]
    assert _names(review.inbox(outsider)) == ["Secret"]
    with SessionLocal() as db:
        project = Project(
            key=f"A-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=review.owner_id
        )
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=review.reviewer_id))
        db.add(ItemProject(item_id=review.item_id, project_id=project.id))
        db.commit()
    assert _names(review.inbox(review.reviewer)) == ["Secret"]
    assert _view(approval["views"][0]["id"], outsider).status_code == 404
    assert "Secret" not in client.get(
        "/api/v1/approval-requests/inbox", headers=outsider
    ).text
    assert "Secret" not in client.get(review.requests, headers=outsider).text


@pytest.mark.parametrize("whole_item", [True, False])
def test_permanent_deletion_removes_the_copies(review, whole_item) -> None:
    approval = review.submitted(review.view(review.owner))
    with SessionLocal() as db:
        item = db.get(Item, review.item_id)
        if whole_item:
            purge_item_records(db, item)
        else:
            purge_revision_records(db, item, db.get(Revision, review.revision_id))
        db.commit()
        assert db.get(ModelView, uuid.UUID(approval["views"][0]["id"])) is None
