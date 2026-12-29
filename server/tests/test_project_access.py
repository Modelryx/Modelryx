"""Project-restricted read access (architecture review M1).

Items with no restricting projects are General and readable by everyone, exactly as before
projects existed. Items restricted to projects are readable only by members of one of them and
by administrators, on every read path: item and part reads, lists, search, AI search, BOMs,
history and downloads. Reusing a restricted item from another project needs a choice.
"""

import hashlib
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
from modelryx.core.audit import record_audit
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ArtifactFile,
    Item,
    ItemDuplicateLink,
    ItemProject,
    Project,
    ProjectMember,
    Revision,
)
from modelryx.services.item_purge import item_storage_keys
from sqlalchemy import delete, func, select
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
    member_id, member, _ = scoped.who["member"]
    with SessionLocal() as db:
        other = Project(key=f"OTHER-{uuid.uuid4().hex[:8]}".upper(), name="Other program")
        db.add(other)
        db.flush()
        db.add(ProjectMember(project_id=other.id, user_id=outsider_id))
        db.add(ProjectMember(project_id=other.id, user_id=member_id))
        db.flush()
        secret = db.get(Item, scoped.secret_item)
        general = db.get(Item, scoped.open_item)

        # General stays General, and the same project needs no change.
        assert apply_reuse_access(db, general, other.id, "NONE", outsider, outsider_id) is None
        assert apply_reuse_access(db, secret, scoped.project_id, "NONE", member, member_id) is None
        # Someone who cannot read the item cannot reuse it at all, whatever they choose:
        # their identical file becomes an independent item instead.
        for choice in ("NONE", "ADD_PROJECT", "MAKE_GENERAL"):
            with pytest.raises(HTTPException) as hidden:
                apply_reuse_access(db, secret, other.id, choice, outsider, outsider_id)
            assert hidden.value.status_code == 404
        # A reader uploading into a different project must choose.
        with pytest.raises(HTTPException) as missing:
            apply_reuse_access(db, secret, other.id, "NONE", member, member_id)
        assert missing.value.status_code == 409
        # A member of only some of its projects cannot make it General.
        db.add(ItemProject(item_id=secret.id, project_id=other.id))
        db.flush()
        third = Project(key=f"THIRD-{uuid.uuid4().hex[:8]}".upper(), name="Third program")
        db.add(third)
        db.flush()
        db.add(ProjectMember(project_id=third.id, user_id=outsider_id))
        db.flush()
        with pytest.raises(HTTPException) as refused:
            apply_reuse_access(db, secret, third.id, "MAKE_GENERAL", outsider, outsider_id)
        assert refused.value.status_code == 409
        db.execute(
            delete(ItemProject).where(
                ItemProject.item_id == secret.id, ItemProject.project_id == other.id
            )
        )
        db.flush()
        # A General upload cannot add a project.
        with pytest.raises(HTTPException):
            apply_reuse_access(db, secret, None, "ADD_PROJECT", member, member_id)
        # Adding the upload's project gives that project's members access.
        assert (
            apply_reuse_access(db, secret, other.id, "ADD_PROJECT", member, member_id)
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


def _check_in(headers, content: bytes, item_number: str, project_id) -> dict:
    digest = hashlib.sha256(content).hexdigest()
    created = client.post(
        "/api/v1/staging",
        headers=headers,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "operation": "CREATE_ITEM",
            "files": [
                {
                    "logical_path": "Shared.FCStd",
                    "filename": "Shared.FCStd",
                    "byte_size": len(content),
                    "sha256": digest,
                    "mime_type": "application/octet-stream",
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    staging = created.json()
    staged_file = staging["files"][0]
    uploaded = client.put(
        staged_file["upload_url"],
        headers={**headers, "Content-Type": "application/octet-stream"},
        content=content,
    )
    assert uploaded.status_code == 200, uploaded.text
    proposal = client.put(
        f"/api/v1/staging/{staging['id']}/proposal",
        headers=headers,
        json={
            "expected_snapshot_version": staging["snapshot_version"],
            "operation": "CREATE_ITEM",
            "project_id": str(project_id) if project_id else None,
            "item": {"item_number": item_number, "name": "Shared bracket", "item_type": "PART"},
            "revision": {"revision_code": "A", "cad_system": "FreeCAD", "native_format": "FCStd"},
            "artifacts": [
                {
                    "client_artifact_id": str(uuid.uuid4()),
                    "artifact_type": "CAD_MODEL",
                    "name": "Shared bracket",
                    "classification": "AUTHORITATIVE",
                    "relation_type": "SPECIFICATION",
                    "is_primary": True,
                    "files": [
                        {
                            "staged_file_id": staged_file["id"],
                            "reference_name": "MODEL",
                            "role": "PRIMARY",
                        }
                    ],
                }
            ],
            "identity_decisions": [{"staged_file_id": staged_file["id"], "decision": "CREATE_NEW"}],
            "bom": [],
        },
    )
    assert proposal.status_code == 200, proposal.text
    version = proposal.json()["snapshot_version"]
    validation = client.post(f"/api/v1/staging/{staging['id']}/validate", headers=headers)
    assert validation.status_code == 200, validation.text
    ready = client.post(
        f"/api/v1/staging/{staging['id']}/ready",
        headers=headers,
        json={"expected_snapshot_version": version},
    )
    assert ready.status_code == 200, ready.text
    committed = client.post(
        f"/api/v1/uploads/{staging['id']}/commit",
        headers=headers,
        json={"snapshot_version": version, "commit_id": str(uuid.uuid4())},
    )
    assert committed.status_code == 200, committed.text
    return committed.json()


def test_identical_file_from_another_project_becomes_an_independent_item(scoped) -> None:
    """A non-member's identical upload is its own item; the bytes are stored once."""
    owner_id, _, owner_headers = scoped.who["owner"]
    outsider_id, outsider, outsider_headers = identity("engineer")
    _, _, admin_headers = scoped.who["admin"]
    with SessionLocal() as db:
        other = Project(key=f"OTHER-{uuid.uuid4().hex[:8]}".upper(), name="Other program")
        db.add(other)
        db.flush()
        db.add(ProjectMember(project_id=other.id, user_id=outsider_id))
        db.commit()
        other_id = other.id
    content = f"shared-cad-{uuid.uuid4()}".encode()
    original = _check_in(
        owner_headers, content, f"ACL-ORIG-{uuid.uuid4().hex[:8]}", scoped.project_id
    )
    copy = _check_in(outsider_headers, content, f"ACL-COPY-{uuid.uuid4().hex[:8]}", other_id)
    try:
        assert copy["item_id"] != original["item_id"]
        with SessionLocal() as db:
            original_item = db.get(Item, uuid.UUID(original["item_id"]))
            copy_item = db.get(Item, uuid.UUID(copy["item_id"]))
            assert not can_access_item(db, original_item, outsider)
            assert item_project_ids(db, copy_item.id) == [other_id]
            files = {
                revision_id: db.scalar(
                    select(ArtifactFile).where(
                        ArtifactFile.revision_id == uuid.UUID(revision_id),
                        ArtifactFile.role == "PRIMARY",
                    )
                )
                for revision_id in (original["revision_id"], copy["revision_id"])
            }
            first, second = files.values()
            # One stored object, referenced by both independent items.
            assert first.content_blob_id is not None
            assert first.content_blob_id == second.content_blob_id
            assert first.storage_key == second.storage_key
            # Purging either item must leave the shared bytes to the reconciler.
            artifact_keys, _ = item_storage_keys(db, copy_item.id)
            assert first.storage_key not in artifact_keys
            link = db.get(ItemDuplicateLink, (copy_item.id, original_item.id))
            assert link is not None
        # The outsider gets their own file back but cannot see the original or the link.
        download = client.get(
            f"/api/v1/artifacts/{copy['artifact_ids'][0]}/files/{second.id}/download",
            headers=outsider_headers,
        )
        assert download.status_code == 200, download.text
        assert download.content == content
        assert (
            client.get(f"/api/v1/items/{original['item_id']}", headers=outsider_headers).status_code
            == 404
        )
        assert (
            client.get("/api/v1/admin/duplicate-links", headers=outsider_headers).status_code == 403
        )
        links = client.get("/api/v1/admin/duplicate-links", headers=admin_headers)
        assert links.status_code == 200, links.text
        pair = next(row for row in links.json() if row["item"]["id"] == copy["item_id"])
        assert pair["duplicate_of"]["id"] == original["item_id"]
        assert [p["id"] for p in pair["duplicate_of"]["projects"]] == [str(scoped.project_id)]
        dismissed = client.delete(
            f"/api/v1/admin/duplicate-links/{copy['item_id']}/{original['item_id']}",
            headers=admin_headers,
        )
        assert dismissed.status_code == 204
        # A member who can read the original is offered reuse instead, so no link is made.
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(ItemDuplicateLink)
                    .where(ItemDuplicateLink.duplicate_of_item_id == original_item.id)
                )
                == 0
            )
    finally:
        with SessionLocal() as db:
            for item_id in (original["item_id"], copy["item_id"]):
                db.get(Item, uuid.UUID(item_id)).status = "ARCHIVED"
            db.execute(delete(ItemProject).where(ItemProject.project_id == other_id))
            db.execute(delete(ProjectMember).where(ProjectMember.project_id == other_id))
            db.delete(db.get(Project, other_id))
            db.commit()


def test_item_history_hides_drafts_of_other_people(scoped) -> None:
    author_id, _, author_headers = identity("engineer")
    owner_id = scoped.who["owner"][0]
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=scoped.project_id, user_id=author_id))
        draft = Revision(
            part_id=scoped.secret_item,
            revision_code="B",
            cad_system="STEP",
            native_format="STEP",
            metadata_json={},
            search_text="",
            state="DRAFT",
            created_by=author_id,
        )
        db.add(draft)
        db.flush()
        for revision_id, code in ((scoped.secret_revision, "A"), (draft.id, "B")):
            record_audit(
                db,
                actor_id=owner_id,
                action="revision.created",
                entity_type="revision",
                entity_id=revision_id,
                request_id="test",
                details={"revision_code": code},
            )
        db.commit()

    def codes(headers):
        response = client.get(f"/api/v1/items/{scoped.secret_item}/history", headers=headers)
        assert response.status_code == 200, response.text
        return {row["details"].get("revision_code") for row in response.json()} - {None}

    assert codes(_headers(scoped, "member")) == {"A"}
    for headers in (author_headers, _headers(scoped, "owner"), _headers(scoped, "admin")):
        assert codes(headers) == {"A", "B"}


def test_hidden_engineering_changes_do_not_leave_gaps_in_pages(scoped) -> None:
    """RV-09: the page is cut after the changes that the reader cannot see are left out."""

    def change(item_id, revision_id):
        created = client.post(
            "/api/v1/engineering-changes",
            headers=_headers(scoped, "admin"),
            json={
                "title": f"Change {uuid.uuid4().hex}",
                "reason": "Paging",
                "revisions": [
                    {
                        "item_id": str(item_id),
                        "after_revision_id": str(revision_id),
                        "impact": "None",
                    }
                ],
                "tasks": [],
            },
        )
        assert created.status_code == 201, created.text
        return created.json()["id"]

    visible = change(scoped.open_item, scoped.open_revision)
    hidden = change(scoped.secret_item, scoped.secret_revision)
    route = "/api/v1/engineering-changes?limit=1"
    page = client.get(route, headers=identity("designer")[2])
    assert page.status_code == 200, page.text
    assert [row["id"] for row in page.json()] == [visible]
    page = client.get(route, headers=_headers(scoped, "owner"))
    assert [row["id"] for row in page.json()] == [hidden]
    with SessionLocal() as db:
        from modelryx.models import EngineeringChange, EngineeringChangeRevision

        ids = [uuid.UUID(visible), uuid.UUID(hidden)]
        db.execute(
            delete(EngineeringChangeRevision).where(EngineeringChangeRevision.change_id.in_(ids))
        )
        db.execute(delete(EngineeringChange).where(EngineeringChange.id.in_(ids)))
        db.commit()
