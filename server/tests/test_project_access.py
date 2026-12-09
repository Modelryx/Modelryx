"""Project-restricted read access (architecture review M1).

Items with no restricting projects are General and readable by everyone, exactly as before
projects existed. Items restricted to projects are readable only by members of one of them and
by administrators, on every read path: item and part reads, lists, search, AI search, BOMs,
history and downloads. Reusing a restricted item from another project needs a choice.
"""

import uuid

import pytest
from auth_helpers import AUTH  # noqa: F401 -- provisions the integration-test identity
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.access import (
    apply_reuse_access,
    can_access_item,
    can_read_revision,
    item_project_ids,
    item_scope_condition,
    readable_revision_condition,
)
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Item,
    ItemProject,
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
        created_by=owner_id,
    )
    db.add(item)
    db.flush()
    if project_id is not None:
        db.add(ItemProject(item_id=item.id, project_id=project_id))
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
        open_item, open_revision = _item(db, owner_id, None)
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
        for row in db.scalars(
            select(ItemProject).where(ItemProject.project_id == values["project_id"])
        ):
            db.get(Item, row.item_id).status = "ARCHIVED"
            db.delete(row)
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


def test_making_an_item_general_needs_owner_rights(scoped) -> None:
    outsider = _headers(scoped, "outsider")
    path = f"/api/v1/items/{scoped.secret_item}"
    projects_path = f"{path}/projects"
    # A member who did not create the item and is in all its projects may; here the
    # member is in the only project, so they may. The outsider cannot even see it.
    assert client.put(projects_path, headers=outsider, json={"project_ids": []}).status_code == 404
    current = client.get(projects_path, headers=_headers(scoped, "member"))
    assert current.status_code == 200
    assert current.json()["is_general"] is False
    assert [row["key"] for row in current.json()["projects"]] == [scoped.project_key]

    made_general = client.put(
        projects_path, headers=_headers(scoped, "owner"), json={"project_ids": []}
    )
    assert made_general.status_code == 200, made_general.text
    assert made_general.json()["is_general"] is True
    assert client.get(path, headers=outsider).status_code == 200

    # Restricting a General item is for its creator or an administrator.
    refused = client.put(
        projects_path,
        headers=_headers(scoped, "member"),
        json={"project_ids": [str(scoped.project_id)]},
    )
    assert refused.status_code == 403
    restricted = client.put(
        projects_path,
        headers=_headers(scoped, "owner"),
        json={"project_ids": [str(scoped.project_id)]},
    )
    assert restricted.status_code == 200, restricted.text
    assert client.get(path, headers=outsider).status_code == 404


def test_reusing_a_restricted_item_follows_the_uploaders_choice(scoped) -> None:
    outsider_id, outsider, _ = identity("engineer")
    with SessionLocal() as db:
        other = Project(key=f"OTHER-{uuid.uuid4().hex[:8]}".upper(), name="Other program")
        db.add(other)
        db.flush()
        db.add(ProjectMember(project_id=other.id, user_id=outsider_id))
        db.flush()
        secret = db.get(Item, scoped.secret_item)
        general = db.get(Item, scoped.open_item)

        # General stays General, and the same project needs no change.
        assert apply_reuse_access(db, general, other.id, "NONE", outsider, outsider_id) is None
        assert (
            apply_reuse_access(db, secret, scoped.project_id, "NONE", outsider, outsider_id) is None
        )
        # Different projects need a choice.
        with pytest.raises(HTTPException) as missing:
            apply_reuse_access(db, secret, other.id, "NONE", outsider, outsider_id)
        assert missing.value.status_code == 409
        # Someone outside the item's projects cannot make it General.
        with pytest.raises(HTTPException) as refused:
            apply_reuse_access(db, secret, other.id, "MAKE_GENERAL", outsider, outsider_id)
        assert refused.value.status_code == 409
        # A General upload cannot add a project.
        with pytest.raises(HTTPException):
            apply_reuse_access(db, secret, None, "ADD_PROJECT", outsider, outsider_id)
        # Adding the upload's project gives the uploader's team access.
        assert (
            apply_reuse_access(db, secret, other.id, "ADD_PROJECT", outsider, outsider_id)
            == "ADD_PROJECT"
        )
        assert set(item_project_ids(db, secret.id)) == {scoped.project_id, other.id}
        assert can_access_item(db, secret, outsider)
        # The item's creator can make it General.
        owner_id, owner, _ = scoped.who["owner"]
        assert (
            apply_reuse_access(db, secret, None, "MAKE_GENERAL", owner, owner_id) == "MAKE_GENERAL"
        )
        assert item_project_ids(db, secret.id) == []
        db.rollback()


def test_project_listing_and_admin_only_management(scoped) -> None:
    outsider = _headers(scoped, "outsider")
    member = _headers(scoped, "member")
    outsider_keys = {row["key"] for row in client.get("/api/v1/projects", headers=outsider).json()}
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
    # A project that still restricts items cannot be deleted.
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
    assert created.json()["project_ids"] == [str(scoped.project_id)]

    default = client.post(
        "/api/v1/items",
        headers=owner,
        json={"item_number": f"{number}-G", "name": "Default project"},
    )
    assert default.status_code == 201, default.text
    assert default.json()["project_ids"] == []

    # Only the creator or an administrator can restrict a General item.
    refused = client.put(
        f"/api/v1/items/{scoped.open_item}/projects",
        headers=member,
        json={"project_ids": [str(scoped.project_id)]},
    )
    assert refused.status_code == 403
    moved = client.put(
        f"/api/v1/items/{scoped.open_item}/projects",
        headers=owner,
        json={"project_ids": [str(scoped.project_id)]},
    )
    assert moved.status_code == 200, moved.text
    assert [row["id"] for row in moved.json()["projects"]] == [str(scoped.project_id)]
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
