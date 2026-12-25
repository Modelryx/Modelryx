"""Approval requests of items that are restricted to projects."""

import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.access import can_access_item, item_reader_condition
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.core.roles import holds_permission_condition
from modelryx.models import (
    GroupMember,
    GroupRole,
    Item,
    ItemProject,
    Project,
    ProjectGroup,
    ProjectMember,
    Revision,
    User,
    UserGroup,
    UserNotification,
)
from sqlalchemy import func, select
from test_ai_feedback import identity
from test_model_views import Setup

client = TestClient(app)
INBOX = "/api/v1/approval-requests/inbox"


class Restricted(Setup):
    """An item in one project, with the owner and one reviewer as members."""

    def __init__(self):
        super().__init__()
        self.outsider_id, self.outsider_principal, self.outsider = identity("reviewer")
        self.stranger_id, _, self.stranger = identity("reader")
        self.requests = (
            f"/api/v1/items/{self.item_id}/revisions/{self.revision_id}/approval-requests"
        )
        with SessionLocal() as db:
            project = Project(
                key=f"R-{uuid.uuid4().hex[:8]}".upper(), name="Secret", created_by=self.owner_id
            )
            db.add(project)
            db.flush()
            self.project_id = project.id
            db.add(ItemProject(item_id=self.item_id, project_id=project.id))
            db.add_all(
                ProjectMember(project_id=project.id, user_id=user_id)
                for user_id in (self.owner_id, self.reviewer_id)
            )
            db.commit()

    def submit(self, headers=None, **body):
        return client.post(
            self.requests, headers=headers or self.owner, json={"comment": "Secret fix", **body}
        )

    def submitted(self, **body):
        response = self.submit(**body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def decide(self, approval_id, headers):
        return client.post(
            f"/api/v1/approval-requests/{approval_id}/decision",
            headers=headers,
            json={"decision": "APPROVED", "comment": "Fine"},
        )

    def in_inbox(self, headers):
        rows = client.get(INBOX, headers=headers).json()
        return [row["approval"]["id"] for row in rows if row["item_id"] == str(self.item_id)]

    def leave(self, user_id):
        with SessionLocal() as db:
            db.delete(db.get(ProjectMember, (self.project_id, user_id)))
            db.commit()

    def told(self):
        with SessionLocal() as db:
            return set(
                db.scalars(
                    select(UserNotification.user_id).where(
                        UserNotification.kind == "APPROVAL_REQUESTED",
                        UserNotification.details_json["revision_id"].astext
                        == str(self.revision_id),
                    )
                )
            )


@pytest.fixture
def restricted():
    return Restricted()


def _group(db, created_by, *user_ids, parent_id=None, active=True):
    group = UserGroup(
        name=f"G-{uuid.uuid4().hex}", created_by=created_by, parent_id=parent_id, is_active=active
    )
    db.add(group)
    db.flush()
    db.add_all([GroupRole(group_id=group.id, role=role) for role in ("reader", "reviewer")])
    db.flush()
    db.add_all(
        GroupMember(group_id=group.id, user_id=user_id, role="reviewer") for user_id in user_ids
    )
    db.flush()
    return group.id


def test_people_outside_the_project_neither_see_nor_decide_a_request(restricted) -> None:
    approval_id = restricted.submitted()
    assert restricted.in_inbox(restricted.reviewer) == [approval_id]
    assert restricted.in_inbox(restricted.outsider) == []
    for headers in (restricted.outsider, restricted.stranger):
        listed = client.get(restricted.requests, headers=headers)
        assert (listed.status_code, listed.json()["detail"]) == (404, "Item not found")
    refused = restricted.decide(approval_id, restricted.outsider)
    unknown = restricted.decide(uuid.uuid4(), restricted.outsider)
    assert refused.status_code == unknown.status_code == 404
    assert refused.json()["detail"] == unknown.json()["detail"]
    decided = restricted.decide(approval_id, restricted.reviewer)
    assert decided.status_code == 200, decided.text
    # A decided request is not disclosed either.
    assert restricted.decide(approval_id, restricted.outsider).status_code == 404
    listed = client.get(restricted.requests, headers=restricted.reviewer).json()
    assert [entry["status"] for entry in listed] == ["APPROVED"]


def test_only_reviewers_in_the_project_are_notified(restricted) -> None:
    restricted.submitted()
    told = restricted.told()
    assert restricted.reviewer_id in told
    assert not told & {restricted.outsider_id, restricted.stranger_id, restricted.owner_id}


def test_access_is_checked_when_someone_acts_not_only_at_submission(restricted) -> None:
    approval_id = restricted.submitted()
    restricted.leave(restricted.reviewer_id)
    assert restricted.in_inbox(restricted.reviewer) == []
    assert restricted.decide(approval_id, restricted.reviewer).status_code == 404


def test_the_requester_can_withdraw_after_leaving_the_project(restricted) -> None:
    approval_id = restricted.submitted()
    url = f"/api/v1/approval-requests/{approval_id}/withdraw"
    designer = identity("designer")[2]
    assert client.post(url, headers=designer).status_code == 404
    restricted.leave(restricted.owner_id)
    assert restricted.submit().status_code == 404
    withdrawn = client.post(url, headers=restricted.owner)
    assert withdrawn.status_code == 200, withdrawn.text
    assert client.post(url, headers=designer).status_code == 404


def test_a_request_needs_enough_reviewers_who_can_see_it(restricted, monkeypatch) -> None:
    # Reviewers who are administrators can open every item. Other tests may have left some.
    with SessionLocal() as db:
        administrators = db.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.is_active.is_(True),
                holds_permission_condition("revision.review"),
                holds_permission_condition("system.administer"),
            )
        )
    settings = get_settings()
    monkeypatch.setattr(settings, "approval_required_count", administrators + 2)
    refused = restricted.submit()
    assert refused.status_code == 409
    assert (
        f"they have {administrators + 1} other reviewers; {administrators + 2} needed"
        in refused.json()["detail"]
    )
    restricted.leave(restricted.reviewer_id)
    assert f"they have {administrators} other" in restricted.submit().json()["detail"]
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=restricted.project_id, user_id=restricted.reviewer_id))
        db.commit()
    monkeypatch.setattr(settings, "approval_required_count", 1)
    restricted.submitted()


def test_a_reviewer_group_counts_only_members_who_can_see_the_item(restricted) -> None:
    with SessionLocal() as db:
        outside = _group(db, restricted.owner_id, restricted.outsider_id)
        mixed = _group(
            db, restricted.owner_id, restricted.outsider_id, restricted.reviewer_id
        )
        db.commit()

    def counts(**params):
        response = client.get(
            "/api/v1/approval-groups", headers=restricted.owner, params=params
        )
        assert response.status_code == 200, response.text
        found = {row["id"]: row["eligible_member_count"] for row in response.json()}
        return found[str(outside)], found[str(mixed)]

    assert counts() == (1, 2)
    assert counts(item_id=str(restricted.item_id)) == (0, 1)
    for item_id, headers in (
        (restricted.item_id, restricted.stranger),
        (uuid.uuid4(), restricted.owner),
    ):
        hidden = client.get(
            "/api/v1/approval-groups", headers=headers, params={"item_id": str(item_id)}
        )
        assert hidden.status_code == 404
    refused = restricted.submit(reviewer_group_id=str(outside))
    assert refused.status_code == 409
    assert "who can open this item" in refused.json()["detail"]
    approval_id = restricted.submitted(reviewer_group_id=str(mixed))
    listed = client.get(restricted.requests, headers=restricted.owner).json()
    assert listed[0]["policy"]["eligible_user_ids"] == [str(restricted.reviewer_id)]
    assert restricted.decide(approval_id, restricted.reviewer).status_code == 200


def test_general_items_are_reviewed_by_everyone_as_before() -> None:
    general = Setup()
    outsider_id, _, outsider = identity("reviewer")
    requested = client.post(
        f"/api/v1/items/{general.item_id}/revisions/{general.revision_id}/approval-requests",
        headers=general.owner,
        json={},
    )
    assert requested.status_code == 201, requested.text
    decided = client.post(
        f"/api/v1/approval-requests/{requested.json()['id']}/decision",
        headers=outsider,
        json={"decision": "APPROVED", "comment": "Fine"},
    )
    assert decided.status_code == 200, decided.text
    with SessionLocal() as db:
        assert db.scalar(
            select(UserNotification.id).where(
                UserNotification.user_id == outsider_id,
                UserNotification.entity_id == uuid.UUID(requested.json()["id"]),
            )
        )


def test_choosing_people_agrees_with_checking_one_person(restricted) -> None:
    """``item_reader_condition`` must be the exact reverse of ``can_access_item``."""
    people = {name: identity("reader") for name in ("top", "below", "sleeping", "nobody")}
    with SessionLocal() as db:
        parent = _group(db, restricted.owner_id, people["top"][0])
        middle = _group(db, restricted.owner_id, parent_id=parent, active=False)
        _group(db, restricted.owner_id, people["below"][0], parent_id=middle)
        _group(db, restricted.owner_id, people["sleeping"][0], parent_id=parent, active=False)
        _group(db, restricted.owner_id, people["nobody"][0])
        db.add(ProjectGroup(project_id=restricted.project_id, group_id=parent))
        db.commit()
        everyone = {
            **{name: (person[0], person[1]) for name, person in people.items()},
            "outsider": (restricted.outsider_id, restricted.outsider_principal),
            "admin": identity("administrator-only")[:2],
        }
        item = db.get(Item, restricted.item_id)
        chosen = set(db.scalars(select(User.id).where(item_reader_condition(db, item))))
        checked = {
            name: can_access_item(db, item, principal)
            for name, (_, principal) in everyone.items()
        }
        assert checked == {name: user_id in chosen for name, (user_id, _) in everyone.items()}
        assert checked == {
            "top": True,
            "below": True,
            "sleeping": False,
            "nobody": False,
            "outsider": False,
            "admin": True,
        }
        assert {restricted.owner_id, restricted.reviewer_id} <= chosen
        assert db.get(Revision, restricted.revision_id).part_id == item.id
