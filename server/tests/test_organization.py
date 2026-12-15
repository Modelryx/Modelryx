"""Organization groups: roles come from memberships, and groups grant project access.

A user holds a role in a group. Their roles are the union of their memberships in active
groups; administrator does not imply designer or reviewer. A project can have groups as
members, which admits every member of the group and of its subgroups.
"""

import uuid

from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.access import can_access_item, item_scope_condition
from modelryx.core.auth import create_access_token, principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.core.roles import ensure_group, grant_roles
from modelryx.models import Item, ItemProject, Project, User
from sqlalchemy import select

client = TestClient(app)


def _user(db, *, group=None, roles=()) -> User:
    user = User(external_subject=f"org-{uuid.uuid4()}", display_name="Org user", is_active=True)
    db.add(user)
    db.flush()
    if group is not None:
        grant_roles(db, user, group, roles)
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": "Bearer " + create_access_token(principal_for_user(user))}


def test_administrator_alone_cannot_author_or_review() -> None:
    with SessionLocal() as db:
        group = ensure_group(db, f"Admins {uuid.uuid4()}", ["administrator"], _user(db).id)
        admin = _user(db, group=group, roles=["administrator"])
        db.commit()
        headers = _headers(admin)
    session = client.get("/api/v1/session", headers=headers).json()
    assert session["permissions"] == ["system.administer"]
    created = client.post(
        "/api/v1/items",
        headers=headers,
        json={"item_number": f"ORG-{uuid.uuid4().hex[:8]}", "name": "Not allowed"},
    )
    assert created.status_code == 403
    assert client.get("/api/v1/approval-requests/inbox", headers=headers).status_code == 403
    # Administration itself still works.
    assert client.get("/api/v1/admin/groups", headers=headers).status_code == 200


def test_project_group_admits_members_of_the_group_and_its_subgroups() -> None:
    with SessionLocal() as db:
        creator = _user(db)
        parent = ensure_group(db, f"Engineering {uuid.uuid4()}", ["designer"], creator.id)
        child = ensure_group(db, f"Chassis {uuid.uuid4()}", ["designer"], creator.id)
        child.parent_id = parent.id
        sibling = ensure_group(db, f"Marketing {uuid.uuid4()}", ["reader"], creator.id)
        insider = _user(db, group=child, roles=["designer"])
        outsider = _user(db, group=sibling, roles=["reader"])
        project = Project(key=f"ORG{uuid.uuid4().hex[:6]}", name="Org project")
        db.add(project)
        item = Item(part_number=f"ORG-{uuid.uuid4().hex[:8]}", name="Scoped", created_by=creator.id)
        db.add(item)
        db.flush()
        db.add(ItemProject(item_id=item.id, project_id=project.id))
        db.commit()
        ids = {"project": project.id, "item": item.id, "parent": parent.id}
        insider_principal = principal_for_user(insider)
        outsider_principal = principal_for_user(outsider)
        assert not can_access_item(db, item, insider_principal)

    added = client.post(
        f"/api/v1/projects/{ids['project']}/groups",
        headers=AUTH,
        json={"group_id": str(ids["parent"])},
    )
    assert added.status_code == 201, added.text
    listed = client.get(f"/api/v1/projects/{ids['project']}/groups", headers=AUTH).json()
    assert [row["group_id"] for row in listed] == [str(ids["parent"])]

    with SessionLocal() as db:
        item = db.get(Item, ids["item"])
        assert can_access_item(db, item, insider_principal)
        assert not can_access_item(db, item, outsider_principal)
        # The SQL predicate used by lists and search agrees with the Python check.
        visible = set(
            db.scalars(
                select(Item.id).where(
                    Item.id == item.id, item_scope_condition(db, insider_principal)
                )
            )
        )
        assert visible == {item.id}

    removed = client.delete(
        f"/api/v1/projects/{ids['project']}/groups/{ids['parent']}", headers=AUTH
    )
    assert removed.status_code == 204
    with SessionLocal() as db:
        assert not can_access_item(db, db.get(Item, ids["item"]), insider_principal)


def test_group_administrator_manages_members_of_their_group_only() -> None:
    with SessionLocal() as db:
        creator = _user(db)
        team = ensure_group(db, f"Team {uuid.uuid4()}", ["designer", "reviewer"], creator.id)
        other = ensure_group(db, f"Other {uuid.uuid4()}", ["designer"], creator.id)
        lead = _user(db, group=team, roles=["designer"])
        for membership in lead.memberships:
            membership.is_group_admin = True
        newcomer = _user(db)
        db.commit()
        headers = _headers(lead)
        ids = {"team": team.id, "other": other.id, "newcomer": newcomer.id}

    added = client.post(
        f"/api/v1/admin/groups/{ids['team']}/members",
        headers=headers,
        json={"user_id": str(ids["newcomer"]), "role": "reviewer"},
    )
    assert added.status_code == 201, added.text
    assert added.json()["is_default"] is True
    elsewhere = client.post(
        f"/api/v1/admin/groups/{ids['other']}/members",
        headers=headers,
        json={"user_id": str(ids["newcomer"]), "role": "designer"},
    )
    assert elsewhere.status_code == 403
    # Group administrators manage members, not the groups themselves.
    renamed = client.patch(
        f"/api/v1/admin/groups/{ids['team']}", headers=headers, json={"name": "Renamed"}
    )
    assert renamed.status_code == 403
    visible = {group["id"] for group in client.get("/api/v1/admin/groups", headers=headers).json()}
    assert str(ids["team"]) in visible and str(ids["other"]) not in visible
