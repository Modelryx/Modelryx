"""Attachments, processing jobs, checkouts and duplicates of items restricted to projects."""

import hashlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ArtifactFile,
    Item,
    ProcessingJob,
    ProjectMember,
    Revision,
)
from sqlalchemy import select
from test_ai_feedback import identity
from test_approval_access import Restricted
from test_model_views import Setup

client = TestClient(app)
API = "/api/v1"


def _plan(content: bytes, **changes):
    return {
        "name": "Secret drawing",
        "attachment_type": "OTHER",
        "filename": "secret.txt",
        "mime_type": "text/plain",
        "byte_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "client_version_id": str(uuid.uuid4()),
        **changes,
    }


class Files:
    """A restricted item with an attachment, a revision attachment and a failed job."""

    def __init__(self):
        self.item = Restricted()
        self.outsider = identity("designer")[2]
        self.content = uuid.uuid4().hex.encode()
        self.attachment, self.version = self.attach(self.content)
        with SessionLocal() as db:
            job = ProcessingJob(
                type="CONVERT",
                idempotency_key=uuid.uuid4().hex,
                revision_id=self.item.revision_id,
                snapshot_id=self.item.version_2,
                state="FAILED",
                stage="COMPLETED",
            )
            db.add(job)
            db.commit()
            self.job = str(job.id)
            self.number = db.get(Item, self.item.item_id).part_number

    def create(self, content, headers=None, item_id=None, **changes):
        return client.post(
            f"{API}/items/{item_id or self.item.item_id}/attachments",
            headers=headers or self.item.owner,
            json=_plan(content, **changes),
        )

    def attach(self, content, headers=None, **changes):
        created = self.create(content, headers, **changes)
        assert created.status_code == 201, created.text
        version = created.json()["versions"][0]
        uploaded = client.put(
            version["upload_url"],
            headers={**(headers or self.item.owner), "Content-Type": "text/plain"},
            content=content,
        )
        assert uploaded.status_code == 200, uploaded.text
        return created.json()["id"], version["id"]


@pytest.fixture
def files():
    return Files()


def test_outsiders_cannot_read_attachments_or_jobs(files) -> None:
    item, revision = files.item.item_id, files.item.revision_id
    paths = [
        f"/items/{item}/attachments",
        f"/items/{item}/attachment-edit",
        f"/items/{item}/additional-files/staging",
        f"/items/{item}/revisions/{revision}/attachments",
        f"/items/{item}/revisions/{revision}/checkout",
        f"/attachments/{files.attachment}",
        f"/additional-files/{files.attachment}/versions",
        f"/attachment-versions/{files.version}/download",
        f"/attachment-versions/{files.version}/preview",
        f"/processing-jobs/{files.job}",
        f"/revisions/{revision}/processing-jobs",
    ]
    for path in paths:
        for headers in (files.outsider, files.item.stranger):
            response = client.get(API + path, headers=headers)
            assert response.status_code == 404, (path, response.text)
            assert "not checked out" not in response.text, path
    download = f"{API}/attachment-versions/{files.version}/download"
    for headers in (files.item.owner, files.item.reviewer, files.item.admin):
        assert client.get(download, headers=headers).content == files.content
        assert client.get(f"{API}/processing-jobs/{files.job}", headers=headers).status_code == 200


def test_outsiders_cannot_change_anything(files) -> None:
    item, revision = files.item.item_id, files.item.revision_id
    plan = _plan(b"new")
    version_plan = {
        key: value
        for key, value in plan.items()
        if key not in {"name", "attachment_type"}
    }
    stage = {
        **{key: value for key, value in plan.items() if key != "client_version_id"},
        "client_staging_id": str(uuid.uuid4()),
        "scope": "ITEM",
    }
    preflight = {**stage}
    preflight.pop("client_staging_id")
    preflight.pop("attachment_type")
    calls = [
        ("POST", f"/items/{item}/attachments", plan),
        ("POST", f"/items/{item}/attachment-checkout", None),
        ("DELETE", f"/items/{item}/attachment-checkout", None),
        ("POST", f"/items/{item}/attachment-edit", None),
        ("DELETE", f"/items/{item}/attachment-edit", None),
        ("DELETE", f"/items/{item}/attachment-edit?cancel=true", None),
        ("POST", f"/items/{item}/additional-files/preflight", preflight),
        ("POST", f"/items/{item}/additional-files/staging", stage),
        ("POST", f"/attachments/{files.attachment}/checkout", None),
        ("DELETE", f"/attachments/{files.attachment}/checkout", None),
        ("POST", f"/attachments/{files.attachment}/versions", version_plan),
        ("POST", f"/attachments/{files.attachment}/archive", None),
        ("POST", f"/attachments/{files.attachment}/restore", None),
        ("PATCH", f"/attachments/{files.attachment}", {"name": "Mine"}),
        ("POST", f"/attachments/{files.attachment}/staging-remove", {"scope": "ITEM"}),
        ("POST", f"/processing-jobs/{files.job}/retry", None),
        ("POST", f"/processing-jobs/{files.job}/cancel", None),
        ("POST", f"/revisions/{revision}/preview/reprocess", {}),
        ("DELETE", f"/items/{item}/revisions/{revision}/checkout", None),
    ]
    for method, path, body in calls:
        response = client.request(method, API + path, headers=files.outsider, json=body)
        assert response.status_code == 404, (method, path, response.status_code, response.text)
    # The same requests reach the item for its owner.
    for method, path, body in calls[:1] + calls[6:7]:
        response = client.request(method, API + path, headers=files.item.owner, json=body)
        assert response.status_code in {200, 201}, (path, response.text)


def test_people_who_left_can_only_end_their_own_work(files) -> None:
    item = files.item
    base = f"{API}/attachments/{files.attachment}/checkout"
    assert client.post(base, headers=item.owner).status_code == 201
    pending = files.create(b"unfinished")
    assert pending.status_code == 201, pending.text
    upload = pending.json()["versions"][0]
    revision_checkout = f"{API}/items/{item.item_id}/revisions/{item.revision_id}/checkout"
    assert client.post(revision_checkout, headers=item.owner).status_code == 201
    item.leave(item.owner_id)
    sent = client.put(
        upload["upload_url"],
        headers={**item.owner, "Content-Type": "text/plain"},
        content=b"unfinished",
    )
    assert sent.status_code == 404
    assert client.post(base, headers=item.owner).status_code == 404
    assert (
        client.get(
            f"{API}/attachment-versions/{files.version}/download", headers=item.owner
        ).status_code
        == 404
    )
    listed = client.get(f"{API}/processing-jobs?state=all&limit=200", headers=item.owner)
    assert files.number not in listed.text
    assert client.delete(base, headers=item.owner).status_code == 204
    assert client.delete(revision_checkout, headers=item.owner).status_code == 204
    cancelled = client.delete(
        f"{API}/attachment-versions/{upload['id']}/upload", headers=item.owner
    )
    assert cancelled.status_code == 204
    # Nothing of their own is left, so the item is hidden again.
    assert client.delete(base, headers=item.owner).status_code == 404
    assert client.delete(revision_checkout, headers=item.owner).status_code == 404


def test_a_checksum_does_not_give_the_file(files) -> None:
    other = Setup()
    reuse = {"item_id": other.item_id, "duplicate_action": "REUSE_EXISTING"}
    check = {
        key: value
        for key, value in _plan(files.content, scope="ITEM").items()
        if key not in {"client_version_id", "attachment_type"}
    }
    preflight = f"{API}/items/{other.item_id}/additional-files/preflight"
    hidden = client.post(preflight, headers=other.owner, json=check).json()
    assert (hidden["classification"], hidden["upload_required"]) == ("NEW_CONTENT", True)
    refused = files.create(files.content, other.owner, **reuse)
    assert refused.status_code == 409, refused.text
    staged = client.post(
        f"{API}/items/{other.item_id}/additional-files/staging",
        headers=other.owner,
        json={
            **check,
            "attachment_type": "OTHER",
            "client_staging_id": str(uuid.uuid4()),
            "duplicate_action": "REUSE_EXISTING",
        },
    )
    assert staged.status_code == 409, staged.text
    # Uploading the same bytes works, and members of the project can still reuse them.
    created = files.create(files.content, other.owner, item_id=other.item_id)
    assert created.status_code == 201, created.text
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=files.item.project_id, user_id=other.owner_id))
        db.commit()
    known = client.post(preflight, headers=other.owner, json=check).json()
    assert known["classification"] == "EXACT_GLOBAL_MATCH"
    assert files.create(files.content, other.owner, **reuse).status_code == 201


def test_files_of_a_draft_stay_with_its_author(files) -> None:
    item = files.item
    content = uuid.uuid4().hex.encode()
    attachment, version = files.attach(
        content, name="Draft note", scope="REVISION", revision_id=str(item.revision_id)
    )
    member = identity("designer")
    with SessionLocal() as db:
        db.add(ProjectMember(project_id=item.project_id, user_id=member[0]))
        db.commit()
    download = f"{API}/attachment-versions/{version}/download"
    one = f"{API}/attachments/{attachment}"
    listed = f"{API}/items/{item.item_id}/revisions/{item.revision_id}/attachments"
    jobs = f"{API}/revisions/{item.revision_id}/processing-jobs"
    for url in (download, one, listed, jobs):
        assert client.get(url, headers=member[2]).status_code == 200, url
    assert len(client.get(one, headers=member[2]).json()["versions"]) == 1
    with SessionLocal() as db:
        db.get(Revision, item.revision_id).state = "PROCESSING"
        db.commit()
    for url in (download, listed):
        assert client.get(url, headers=member[2]).status_code == 404, url
        assert client.get(url, headers=item.owner).status_code == 200, url
    # Colleagues may watch the processing of the item.
    assert client.get(jobs, headers=member[2]).status_code == 200
    assert client.get(one, headers=member[2]).json()["versions"] == []
    # The author of the revision follows it, even when someone else created the item.
    with SessionLocal() as db:
        db.get(Revision, item.revision_id).created_by = member[0]
        db.commit()
    for url in (download, listed):
        assert client.get(url, headers=member[2]).status_code == 200, url


def test_check_in_does_not_name_restricted_items(files) -> None:
    content = uuid.uuid4().hex.encode()
    with SessionLocal() as db:
        for file in db.scalars(
            select(ArtifactFile).where(ArtifactFile.revision_id == files.item.revision_id)
        ):
            file.kind, file.role, file.byte_size = "NATIVE", "PRIMARY", len(content)
            file.sha256 = hashlib.sha256(content).hexdigest()
        db.commit()
    entry = {
        "logical_path": "part.FCStd",
        "byte_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }

    def preflight(headers):
        response = client.post(
            f"{API}/staging/upload-preflight",
            headers=headers,
            json={"files": [{**entry, "item_number": files.number}]},
        )
        assert response.status_code == 200, response.text
        return response.json()["files"][0]

    def candidates(headers):
        response = client.post(
            f"{API}/staging",
            headers=headers,
            json={
                "client_staging_id": str(uuid.uuid4()),
                "operation": "CREATE_ITEM",
                "files": [
                    {**entry, "filename": "part.FCStd", "mime_type": "application/octet-stream"}
                ],
            },
        )
        assert response.status_code == 201, response.text
        return [
            row["item_number"] for row in response.json()["duplicate_check"]["candidates"]
        ]

    seen = preflight(files.item.owner)
    assert [row["item_number"] for row in seen["duplicates"]] == [files.number]
    assert seen["existing_item_id"] == str(files.item.item_id)
    assert candidates(files.item.owner) == [files.number]
    hidden = preflight(files.outsider)
    # Numbers are unique across projects, so only the conflict itself is reported.
    assert hidden["item_number_exists"] is True
    assert (hidden["existing_item_id"], hidden["duplicates"]) == (None, [])
    assert candidates(files.outsider) == []


def test_outsiders_cannot_add_a_revision(files) -> None:
    item = files.item

    def start(headers, item_id=item.item_id, revision_id=item.revision_id):
        content = uuid.uuid4().hex.encode()
        return client.post(
            f"{API}/staging",
            headers=headers,
            json={
                "client_staging_id": str(uuid.uuid4()),
                "operation": "CREATE_REVISION",
                "item_id": str(item_id),
                "base_revision_id": str(revision_id),
                "files": [
                    {
                        "logical_path": "part.FCStd",
                        "filename": "part.FCStd",
                        "byte_size": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "mime_type": "application/octet-stream",
                    }
                ],
            },
        )

    refused = start(files.outsider)
    unknown = start(files.outsider, uuid.uuid4(), uuid.uuid4())
    assert refused.status_code == unknown.status_code == 409
    assert refused.json()["detail"] == unknown.json()["detail"]
    assert start(item.owner).status_code == 201
    edit = f"{API}/items/{item.item_id}/revisions/{item.revision_id}/edit"
    body = {"client_staging_id": str(uuid.uuid4())}
    assert client.post(edit, headers=files.outsider, json=body).status_code == 404


def test_no_page_discloses_a_restricted_item(files) -> None:
    """Calls every GET page that takes the ID of an item, revision or file as an outsider."""
    item = files.item
    with SessionLocal() as db:
        file = db.scalar(select(ArtifactFile).where(ArtifactFile.revision_id == item.revision_id))
        ids = {
            "item_id": item.item_id,
            "part_id": item.item_id,
            "revision_id": item.revision_id,
            "snapshot_id": item.version_2,
            "artifact_id": file.artifact_id,
            "file_id": file.id,
            "attachment_id": files.attachment,
            "version_id": files.version,
            "job_id": files.job,
        }
    quiet = TestClient(app, raise_server_exceptions=False)
    checked, open_pages = 0, []
    for path, operations in quiet.get("/openapi.json").json()["paths"].items():
        names = re.findall(r"{(\w+)}", path)
        if "get" not in operations or not names or not set(names) <= set(ids):
            continue
        url = re.sub(r"{(\w+)}", lambda match: str(ids[match[1]]), path)
        checked += 1
        for headers in (item.outsider, files.outsider):
            response = quiet.get(url, headers=headers)
            if response.status_code < 400 or response.status_code >= 500:
                open_pages.append((path, response.status_code))
            elif files.number in response.text:
                open_pages.append((path, "names the item"))
    assert open_pages == []
    assert checked > 50
