import uuid

from auth_helpers import AUTH
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    BomLine,
    BomViewRevision,
    Item,
    ProcessingJob,
    Revision,
    RevisionContentSnapshot,
)
from modelryx.services.artifact_content import (
    artifact_files_for_snapshot,
    latest_content_snapshot_id,
)
from modelryx.services.processing import publish_worker_outputs
from sqlalchemy import update
from test_revision_approval_workflow import client, ready_item, role_auth, submit
from test_worker_publication import _output


def revision_url(record):
    return f"/api/v1/items/{record['item_id']}/revisions/{record['revision_id']}"


def review(record, decision="APPROVED"):
    submitted = submit(record)
    assert submitted.status_code == 201, submitted.text
    response = client.post(
        f"/api/v1/approval-requests/{submitted.json()['id']}/decision",
        headers=role_auth("reviewer"),
        json={"decision": decision, "comment": "Compared the release evidence"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == decision
    return response.json()


def test_latest_rejection_blocks_release(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", True)
    item = ready_item()
    initial = review(item)
    rejected = review(item, "REJECTED")
    assert initial["snapshot_id"] == rejected["snapshot_id"]
    response = client.post(revision_url(item) + "/release", headers=AUTH)
    assert response.status_code == 409
    assert client.get(revision_url(item), headers=AUTH).json()["approval_status"] == "REJECTED"


def test_regeneration_invalidates_review_and_release_freezes_the_outputs(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", True)
    item = ready_item()
    revision_id = uuid.UUID(item["revision_id"])
    first = review(item)
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        snapshot = db.get(RevisionContentSnapshot, uuid.UUID(first["snapshot_id"]))
        source = artifact_files_for_snapshot(db, revision.id, snapshot.id)[0]
        output, _ = _output(db, revision, source.artifact_id)
        assert publish_worker_outputs(db, revision, snapshot, [output]) is snapshot
        db.commit()

    version = revision_url(item)
    assert client.get(version, headers=AUTH).json()["approval_status"] == "STALE"
    assert client.post(version + "/release", headers=AUTH).status_code == 409
    final = review(item)
    release = client.post(version + "/release", headers=AUTH)
    assert release.status_code == 200, release.text
    assert release.json()["released_snapshot_id"] == final["snapshot_id"]
    baseline = client.get(version + "/release-baseline", headers=AUTH).json()
    assert baseline["approval_id"] == final["id"]
    assert (
        client.post(f"/api/v1/revisions/{revision_id}/preview/reprocess", headers=AUTH).status_code
        == 409
    )
    with SessionLocal() as db:
        revision = db.get(Revision, revision_id)
        snapshot = db.get(RevisionContentSnapshot, uuid.UUID(final["snapshot_id"]))
        assert publish_worker_outputs(db, revision, snapshot, []) is None
        assert output.id in {
            file.id for file in artifact_files_for_snapshot(db, revision_id, snapshot.id)
        }


def add_bom(db, parent, child_id, sequence, quantity, snapshot_id):
    view = BomViewRevision(
        revision_id=parent.id,
        snapshot_id=snapshot_id,
        sequence=sequence,
        created_by=parent.created_by,
    )
    db.add(view)
    db.flush()
    db.add(
        BomLine(
            bom_view_revision_id=view.id,
            parent_revision_id=parent.id,
            child_revision_id=child_id,
            occurrence_key="component",
            quantity=quantity,
            sequence=0,
        )
    )


def test_released_bom_preserves_the_nested_content_snapshot(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    root, child, leaf = ready_item(), ready_item(), ready_item()
    root_id, child_id, leaf_id = (uuid.UUID(row["revision_id"]) for row in (root, child, leaf))
    with SessionLocal() as db:
        root_rev, child_rev = (db.get(Revision, rev_id) for rev_id in (root_id, child_id))
        db.get(Item, root_rev.part_id).part_type = "ASSEMBLY"
        db.get(Item, child_rev.part_id).part_type = "ASSEMBLY"
        root_snapshot = latest_content_snapshot_id(db, root_id)
        add_bom(db, root_rev, child_id, 1, 1, root_snapshot)
        add_bom(db, child_rev, leaf_id, 1, 1, latest_content_snapshot_id(db, child_id))
        db.commit()
    released = client.post(revision_url(root) + "/release", headers=AUTH)
    assert released.status_code == 200, released.text
    with SessionLocal() as db:
        child_rev = db.get(Revision, child_id)
        new = RevisionContentSnapshot(
            revision_id=child_id,
            sequence=2,
            commit_id=uuid.uuid4(),
            created_by=child_rev.created_by,
        )
        db.add(new)
        db.flush()
        add_bom(db, child_rev, leaf_id, 2, 3, new.id)
        db.commit()
    bom = client.get(f"/api/v1/revisions/{root_id}/bom?snapshot_id={root_snapshot}", headers=AUTH)
    assert bom.status_code == 200, bom.text
    assert bom.json()["occurrences"][0]["children"][0]["quantity"] == 1


def test_change_requires_tasks_and_all_approvals_and_releases_atomically():
    records = sorted((ready_item(), ready_item()), key=lambda row: row["revision_id"])
    actor = client.get("/api/v1/engineering-changes/assignees", headers=AUTH).json()[0]
    payload = {
        "title": "Update bracket tooling",
        "reason": "Prevent interference with the mating assembly",
        "revisions": [
            {
                "item_id": row["item_id"],
                "after_revision_id": row["revision_id"],
                "impact": "Fit check",
            }
            for row in records
        ],
        "tasks": [{"title": "Confirm the fit check", "assignee_id": actor["id"]}],
    }
    created = client.post("/api/v1/engineering-changes", json=payload, headers=AUTH)
    assert created.status_code == 201, created.text
    change = created.json()
    assert change["number"].startswith("ECO-")
    url = f"/api/v1/engineering-changes/{change['id']}"
    submitted = client.post(url + "/submit", headers=AUTH)
    assert submitted.status_code == 200, submitted.text
    assert all(row["after_snapshot_id"] for row in submitted.json()["revisions"])
    assert client.post(revision_url(records[0]) + "/release", headers=AUTH).status_code == 409
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    task = change["tasks"][0]
    completed = client.post(url + f"/tasks/{task['id']}/complete", headers=AUTH)
    assert completed.status_code == 200, completed.text
    review(records[0])
    denied = client.post(url + "/release", headers=AUTH)
    assert denied.status_code == 409, denied.text
    for row in records:
        assert client.get(revision_url(row), headers=AUTH).json()["lifecycle_state"] == "WORKING"
    review(records[1])
    released = client.post(url + "/release", headers=AUTH)
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "RELEASED"
    for row in records:
        assert (
            client.get(revision_url(row), headers=AUTH).json()["engineering_change_id"]
            == change["id"]
        )
    closed = client.post(url + "/close", json={"note": "Verified the fit"}, headers=AUTH)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "CLOSED"


def test_submitted_change_saves_comparison_and_requires_the_same_evidence():
    before = ready_item()
    copy = client.post(
        f"/api/v1/items/{before['item_id']}/revisions/copy",
        headers=AUTH,
        json={"source_revision_id": before["revision_id"], "revision_code": "B"},
    )
    assert copy.status_code == 201, copy.text
    after = {"item_id": before["item_id"], "revision_id": copy.json()["id"]}
    after_id = uuid.UUID(after["revision_id"])
    with SessionLocal() as db:
        revision = db.get(Revision, after_id)
        revision.state = "READY"
        revision.metadata_json = {"material": "Aluminum"}
        db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.revision_id == after_id)
            .values(state="SUCCEEDED", stage="COMPLETED")
        )
        db.commit()
    created = client.post(
        "/api/v1/engineering-changes",
        headers=AUTH,
        json={
            "title": "Specify bracket material",
            "reason": "Capture material selection",
            "revisions": [
                {
                    "item_id": after["item_id"],
                    "before_revision_id": before["revision_id"],
                    "after_revision_id": after["revision_id"],
                    "impact": "Verify material substitution",
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    url = f"/api/v1/engineering-changes/{created.json()['id']}"
    submitted = client.post(url + "/submit", headers=AUTH)
    assert submitted.status_code == 200, submitted.text
    saved = submitted.json()["revisions"][0]
    comparison_url = f"/api/v1/revision-comparisons/{saved['comparison_id']}"
    comparison = client.get(comparison_url, headers=AUTH)
    assert comparison.status_code == 200, comparison.text
    assert comparison.json()["to_revision_id"] == after["revision_id"]
    with SessionLocal() as db:
        db.get(Revision, after_id).derived_metadata_json = {"new_extraction": True}
        db.commit()
    review(after)
    release = client.post(url + "/release", headers=AUTH)
    assert release.status_code == 409
    assert "Review evidence changed" in release.json()["detail"]
    assert client.get(comparison_url, headers=AUTH).json() == comparison.json()
