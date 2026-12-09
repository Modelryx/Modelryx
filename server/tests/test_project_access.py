"""Project-scoped read access (architecture review M1).

Items in an open project (the default General project) are readable by everyone, exactly as
before projects existed. Items in a closed project are readable only by its members and by
administrators, on every read path: item and part reads, lists, search, AI search, BOMs,
history and downloads.
"""

import uuid

import pytest
from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.access import (
    can_access_item,
    can_read_revision,
    item_scope_condition,
    readable_revision_condition,
)
from modelryx.core.db import SessionLocal
from modelryx.models import (
    GENERAL_PROJECT_ID,
    Item,
    Project,
    ProjectMember,
    Revision,
)
from sqlalchemy import select
from test_ai_feedback import identity

client = TestClient(app)


def _item(db, owner_id, project_id, *, state="READY", part_type="PART"):
    token = uuid.uuid4().hex[:10]
    item = Item(
        part_number=f"ACL-{token}",
        name=f"Scoped bracket {token}",
        part_type=part_type,
        project_id=project_id,
        created_by=owner_id,
    )
    db.add(item)
    db.flush()
    revision = Revision(
        part_id=item.id,
        revision_code="A",
        cad_system="STEP",
        native_format="STEP",
        metadata_json={},
        search_text=f"scoped bracket {token}",
        state=state,
        created_by=owner_id,
    )
    db.add(revision)
    db.flush()
    item.current_revision_id = revision.id
    db.flush()
    return item, revision


@pytest.fixture
def scoped():
    admin_id, admin, admin_headers = identity("administrator")
    owner_id, owner, owner_headers = identity("engineer")
    member_id, member, member_headers = identity("reader")
    outsider_id, outsider, outsider_headers = identity("reader")
    with SessionLocal() as db:
        project = Project(
            key=f"SECRET-{uuid.uuid4().hex[:8]}".upper(),
            name="Secret program",
            is_open=False,
            created_by=admin_id,
        )
        db.add(project)
        db.flush()
        db.add_all(
            [
                ProjectMember(project_id=project.id, user_id=owner_id),
                ProjectMember(project_id=project.id, user_id=member_id),
            ]
        )
        open_item, open_revision = _item(db, owner_id, GENERAL_PROJECT_ID)
        secret_item, secret_revision = _item(db, owner_id, project.id)
        draft_item, draft_revision = _item(db, owner_id, project.id, state="DRAFT")
        db.commit()
        values = {
            "project_id": project.id,
            "project_key": project.key,
            "open_item": open_item.id,
            "open_revision": open_revision.id,
            "open_number": open_item.part_number,
            "secret_item": secret_item.id,
            "secret_revision": secret_revision.id,
            "secret_number": secret_item.part_number,
            "draft_item": draft_item.id,
            "draft_revision": draft_revision.id,
        }
    principals = {
        "admin": (admin_id, admin, admin_headers),
        "owner": (owner_id, owner, owner_headers),
        "member": (member_id, member, member_headers),
        "outsider": (outsider_id, outsider, outsider_headers),
    }
    yield type("Scoped", (), {**values, "who": principals})
    # Archive rather than delete: reads record recently-viewed rows that reference the items.
    with SessionLocal() as db:
        for item in db.scalars(select(Item).where(Item.project_id == values["project_id"])):
            item.project_id = GENERAL_PROJECT_ID
        for item_id in (open_item.id, secret_item.id, draft_item.id):
            db.get(Item, item_id).status = "ARCHIVED"
        db.flush()
        db.delete(db.get(Project, values["project_id"]))
        db.commit()


def _headers(scoped, who):
    return scoped.who[who][2]


@pytest.mark.parametrize(
    ("who", "secret_visible"),
    [("admin", True), ("owner", True), ("member", True), ("outsider", False)],
)
def test_item_reads_follow_project_membership(scoped, who, secret_visible) -> None:
    headers = _headers(scoped, who)
    expected = 200 if secret_visible else 404
    paths = [
        f"/api/v1/revisions/{scoped.secret_revision}/metadata/extractions",
        f"/api/v1/revisions/{scoped.secret_revision}/preview/representations",
        f"/api/v1/item-revisions/{scoped.secret_revision}/artifacts",
        f"/api/v1/items/{scoped.secret_item}",
        f"/api/v1/items/{scoped.secret_item}/revisions",
        f"/api/v1/items/{scoped.secret_item}/revisions/{scoped.secret_revision}",
        f"/api/v1/items/{scoped.secret_item}/history",
        f"/api/v1/items/{scoped.secret_item}/revisions/{scoped.secret_revision}/history",
        f"/api/v1/parts/{scoped.secret_item}",
        f"/api/v1/parts/{scoped.secret_item}/revisions",
        f"/api/v1/revisions/{scoped.secret_revision}",
    ]
    for path in paths:
        response = client.get(path, headers=headers)
        assert response.status_code == expected, (path, response.text)
    # The open item stays readable by everyone.
    assert client.get(f"/api/v1/items/{scoped.open_item}", headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("who", "secret_visible"),
    [("admin", True), ("member", True), ("outsider", False)],
)
def test_lists_and_search_hide_items_outside_scope(scoped, who, secret_visible) -> None:
    headers = _headers(scoped, who)

    listed = client.get(
        "/api/v1/items",
        headers=headers,
        params={"item_number_regex": "^ACL-", "limit": 100},
    )
    assert listed.status_code == 200, listed.text
    listed_ids = {row["id"] for row in listed.json()["items"]}
    assert str(scoped.open_item) in listed_ids
    assert (str(scoped.secret_item) in listed_ids) is secret_visible

    parts = client.get("/api/v1/parts", headers=headers, params={"limit": 100})
    assert parts.status_code == 200
    # /parts pages by number; check scope by fetching the secret part directly instead.
    for path, body in (
        ("/api/v1/items/search", {"query": scoped.secret_number}),
        ("/api/v1/parts/search", {"query": scoped.secret_number}),
    ):
        found = client.post(path, headers=headers, json=body)
        assert found.status_code == 200, found.text
        text = found.text
        assert (str(scoped.secret_item) in text) is secret_visible, path

    for path, body in (
        ("/api/v1/search", {"filters": {"item_number_regex": f"^{scoped.secret_number}$"}}),
        ("/api/v1/ai/search", {"query": f"Find {scoped.secret_number}", "limit": 50}),
    ):
        found = client.post(path, headers=headers, json=body)
        assert found.status_code == 200, (path, found.text)
        assert (str(scoped.secret_item) in found.text) is secret_visible, path


def test_drafts_in_a_project_stay_private_to_creator_and_admin(scoped) -> None:
    path = f"/api/v1/items/{scoped.draft_item}/revisions/{scoped.draft_revision}"
    assert client.get(path, headers=_headers(scoped, "owner")).status_code == 200
    assert client.get(path, headers=_headers(scoped, "admin")).status_code == 200
    # Membership grants the project, not other people's drafts.
    assert client.get(path, headers=_headers(scoped, "member")).status_code == 404
    assert client.get(path, headers=_headers(scoped, "outsider")).status_code == 404


def test_python_check_and_sql_predicate_agree(scoped) -> None:
    item_ids = [scoped.open_item, scoped.secret_item, scoped.draft_item]
    with SessionLocal() as db:
        for _, principal, _ in scoped.who.values():
            sql_items = set(
                db.scalars(
                    select(Item.id).where(
                        Item.id.in_(item_ids), item_scope_condition(db, principal)
                    )
                )
            )
            sql_revisions = set(
                db.scalars(
                    select(Revision.id)
                    .join(Item, Item.id == Revision.part_id)
                    .where(
                        Item.id.in_(item_ids),
                        readable_revision_condition(db, principal),
                    )
                )
            )
            for item_id in item_ids:
                item = db.get(Item, item_id)
                revision = db.get(Revision, item.current_revision_id)
                assert can_access_item(db, item, principal) is (item_id in sql_items)
                assert can_read_revision(db, revision, principal) is (revision.id in sql_revisions)


def test_membership_changes_take_effect_immediately(scoped) -> None:
    outsider_id = scoped.who["outsider"][0]
    outsider = _headers(scoped, "outsider")
    path = f"/api/v1/items/{scoped.secret_item}"
    assert client.get(path, headers=outsider).status_code == 404

    added = client.post(
        f"/api/v1/projects/{scoped.project_id}/members",
        headers=_headers(scoped, "admin"),
        json={"user_id": str(outsider_id)},
    )
    assert added.status_code == 201, added.text
    assert client.get(path, headers=outsider).status_code == 200
    listed = client.get("/api/v1/projects", headers=outsider)
    assert scoped.project_key in {row["key"] for row in listed.json()}

    removed = client.delete(
        f"/api/v1/projects/{scoped.project_id}/members/{outsider_id}",
        headers=_headers(scoped, "admin"),
    )
    assert removed.status_code == 204
    assert client.get(path, headers=outsider).status_code == 404


def test_opening_a_project_makes_it_readable_to_everyone(scoped) -> None:
    outsider = _headers(scoped, "outsider")
    path = f"/api/v1/items/{scoped.secret_item}"
    opened = client.patch(
        f"/api/v1/projects/{scoped.project_id}",
        headers=_headers(scoped, "admin"),
        json={"is_open": True},
    )
    assert opened.status_code == 200, opened.text
    assert client.get(path, headers=outsider).status_code == 200


def test_project_listing_and_admin_only_management(scoped) -> None:
    outsider = _headers(scoped, "outsider")
    member = _headers(scoped, "member")
    outsider_keys = {row["key"] for row in client.get("/api/v1/projects", headers=outsider).json()}
    assert "GENERAL" in outsider_keys
    assert scoped.project_key not in outsider_keys
    member_rows = client.get("/api/v1/projects", headers=member).json()
    assert scoped.project_key in {row["key"] for row in member_rows}
    assert client.get(f"/api/v1/projects/{scoped.project_id}", headers=outsider).status_code == 404

    assert (
        client.post(
            "/api/v1/projects", headers=member, json={"key": "NOPE", "name": "Nope"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/projects/{scoped.project_id}/members",
            headers=member,
            json={"user_id": str(scoped.who["outsider"][0])},
        ).status_code
        == 403
    )
    admin = _headers(scoped, "admin")
    assert client.delete(f"/api/v1/projects/{GENERAL_PROJECT_ID}", headers=admin).status_code == 409
    # A project that still holds items cannot be deleted.
    assert client.delete(f"/api/v1/projects/{scoped.project_id}", headers=admin).status_code == 409


def test_create_and_move_items_between_projects(scoped) -> None:
    owner = _headers(scoped, "owner")
    member = _headers(scoped, "member")
    outsider_engineer_id, _, outsider_engineer = identity("engineer")
    number = f"ACL-NEW-{uuid.uuid4().hex[:8]}"

    hidden = client.post(
        "/api/v1/items",
        headers=outsider_engineer,
        json={"item_number": number, "name": "Not allowed", "project_id": str(scoped.project_id)},
    )
    assert hidden.status_code == 404, hidden.text

    created = client.post(
        "/api/v1/items",
        headers=owner,
        json={"item_number": number, "name": "Scoped new", "project_id": str(scoped.project_id)},
    )
    assert created.status_code == 201, created.text
    new_id = created.json()["id"]
    assert created.json()["project_id"] == str(scoped.project_id)

    default = client.post(
        "/api/v1/items",
        headers=owner,
        json={"item_number": f"{number}-G", "name": "Default project"},
    )
    assert default.status_code == 201, default.text
    assert default.json()["project_id"] == str(GENERAL_PROJECT_ID)

    # Only the creator or an administrator can move an item.
    refused = client.put(
        f"/api/v1/items/{scoped.open_item}/project",
        headers=member,
        json={"project_id": str(scoped.project_id)},
    )
    assert refused.status_code == 403
    moved = client.put(
        f"/api/v1/items/{scoped.open_item}/project",
        headers=owner,
        json={"project_id": str(scoped.project_id)},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["project_id"] == str(scoped.project_id)
    assert (
        client.get(
            f"/api/v1/items/{scoped.open_item}", headers=_headers(scoped, "outsider")
        ).status_code
        == 404
    )

    with SessionLocal() as db:
        for item_id in (new_id, default.json()["id"]):
            db.get(Item, uuid.UUID(item_id)).status = "ARCHIVED"
        db.commit()
