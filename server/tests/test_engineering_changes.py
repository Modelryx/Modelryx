import hashlib
import io
import json
import uuid
import zipfile

from artifact_helpers import commit_item
from auth_helpers import AUTH
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    BomLine,
    BomViewRevision,
    DownloadBundle,
    EngineeringChangeSubmission,
    Item,
    ProcessingJob,
    Revision,
    RevisionContentSnapshot,
)
from modelryx.services.artifact_content import (
    artifact_files_for_snapshot,
    latest_content_snapshot_id,
)
from modelryx.services.processing import process_job, publish_worker_outputs
from sqlalchemy import update
from test_revision_approval_workflow import client, ready_item, role_auth, submit
from test_worker_publication import _output


def revision_url(record):
    return f"/api/v1/items/{record['item_id']}/revisions/{record['revision_id']}"


def search_approval(state, headers=AUTH, **filters):
    response = client.post("/api/v1/search", headers=headers, json={
        "filters": {"approval_state": state, **filters}, "include_facets": True,
    })
    assert response.status_code == 200, response.text
    return {row["revision_id"] for row in response.json()["results"]}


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


def decide_package(url, submitted, decision="APPROVED", headers=None):
    return client.post(
        url + "/package-review",
        headers=headers or role_auth("reviewer"),
        json={
            "submission_id": submitted["package_review"]["submission_id"],
            "decision": decision,
            "note": "Reviewed the impact and rollout plan",
        },
    )


def ready_copy(record, revision_code="B"):
    copy = client.post(
        f"/api/v1/items/{record['item_id']}/revisions/copy",
        headers=AUTH,
        json={"source_revision_id": record["revision_id"], "revision_code": revision_code},
    )
    assert copy.status_code == 201, copy.text
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(copy.json()["id"]))
        revision.state = "READY"
        db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.revision_id == revision.id)
            .values(state="SUCCEEDED", stage="COMPLETED")
        )
        db.commit()
    return {"item_id": record["item_id"], "revision_id": copy.json()["id"]}


def test_latest_rejection_blocks_release(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", True)
    item = ready_item()
    initial = review(item)
    rejected = review(item, "REJECTED")
    assert initial["snapshot_id"] == rejected["snapshot_id"]
    response = client.post(revision_url(item) + "/release", headers=AUTH)
    assert response.status_code == 409
    assert client.get(revision_url(item), headers=AUTH).json()["approval_status"] == "REJECTED"
    assert item["revision_id"] not in search_approval("APPROVED")
    assert item["revision_id"] in search_approval("REJECTED")


def test_my_approval_search_uses_the_pending_review_policy():
    item = ready_item()
    assert submit(item).status_code == 201
    reader = role_auth("reader")
    reviewer = role_auth("reviewer")
    assert item["revision_id"] not in search_approval(
        "PENDING", reader, approval_assigned_to_me=True
    )
    assert item["revision_id"] in search_approval("PENDING", reviewer, approval_assigned_to_me=True)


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
    assert item["revision_id"] not in search_approval("APPROVED")
    assert item["revision_id"] in search_approval("STALE")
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
    return view


def test_attachment_versions_keep_the_effective_bom_for_history_download_and_copy():
    main, child = uuid.uuid4().bytes, uuid.uuid4().bytes
    root = commit_item(
        client,
        item_number=f"BOM-{uuid.uuid4().hex}",
        name="Assembly with attachments",
        item_type="ASSEMBLY",
        files=[("assembly.FCStd", main), ("child.FCStd", child)],
        bom=[("assembly.FCStd", "child.FCStd", "child-1")],
    )
    root_id = uuid.UUID(root["revision_id"])
    with SessionLocal() as db:
        db.get(Revision, root_id).state = "READY"
        db.commit()
    original = client.get(revision_url(root) + "/bom", headers=AUTH).json()["occurrences"]
    child_id = original[0]["child_revision"]["id"]

    # Two attachment changes make the first attachment-only version historical.
    for index in range(2):
        content = uuid.uuid4().bytes
        created = client.post(
            f"/api/v1/items/{root['item_id']}/attachments",
            headers=AUTH,
            json={
                "client_version_id": str(uuid.uuid4()),
                "name": f"Specification {index}",
                "attachment_type": "OTHER",
                "filename": f"spec-{index}.bin",
                "mime_type": "application/octet-stream",
                "byte_size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "scope": "REVISION",
                "revision_id": str(root_id),
            },
        )
        assert created.status_code == 201, created.text
        uploaded = client.put(
            created.json()["versions"][0]["upload_url"],
            headers={**AUTH, "Content-Type": "application/octet-stream"},
            content=content,
        )
        assert uploaded.status_code == 200, uploaded.text

    snapshots = client.get(
        f"/api/v1/item-revisions/{root_id}/content-snapshots", headers=AUTH
    ).json()
    assert [s["sequence"] for s in snapshots] == [3, 2, 1]
    for version in snapshots[:2]:
        response = client.get(
            revision_url(root) + "/bom", params={"snapshot_id": version["id"]}, headers=AUTH
        )
        assert response.status_code == 200, response.text
        assert response.json()["occurrences"] == original
    bundle = client.post(f"/api/v1/revisions/{root_id}/download-bundles", headers=AUTH)
    assert bundle.status_code == 202, bundle.text
    with SessionLocal() as db:
        task = db.get(DownloadBundle, uuid.UUID(bundle.json()["id"]))
        job = db.get(ProcessingJob, task.processing_job_id)
        job.state = "RUNNING"
        job.attempt_count = 1
        db.commit()
        process_job(db, job, get_settings())
    downloaded = client.get(
        f"/api/v1/download-bundles/{bundle.json()['id']}/download", headers=AUTH
    )
    assert downloaded.status_code == 200, downloaded.text
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["snapshotId"] == snapshots[0]["id"]
        assert {f["revisionId"]: archive.read(f["path"]) for f in manifest["files"]} == {
            str(root_id): main,
            child_id: child,
        }
    copied = ready_copy(root)
    rows = client.get(revision_url(copied) + "/bom", headers=AUTH).json()["occurrences"]
    assert [(row["child_revision"]["id"], row["quantity"]) for row in rows] == [
        (child_id, 1)
    ]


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
    first_level = client.get(revision_url(root) + "/bom?depth=1", headers=AUTH).json()
    assert first_level["release_root_id"] == str(root_id)
    assert first_level["occurrences"][0]["children"] == []
    child_url = revision_url(child) + "/bom?depth=1"
    current = client.get(child_url, headers=AUTH).json()
    assert current["release_root_id"] is None
    assert current["occurrences"][0]["quantity"] == 3
    pinned = client.get(child_url + f"&release_root_id={root_id}", headers=AUTH).json()
    assert pinned["release_root_id"] == str(root_id)
    assert pinned["occurrences"][0]["quantity"] == 1
    # A working revision cannot supply a release baseline.
    assert client.get(
        revision_url(root) + f"/bom?release_root_id={child_id}", headers=AUTH
    ).status_code == 404
    assert client.get(
        child_url + f"&release_root_id={root_id}&snapshot_id={new.id}", headers=AUTH
    ).status_code == 422
    copied = ready_copy(root)
    assert client.get(
        revision_url(copied) + f"/bom?release_root_id={root_id}", headers=AUTH
    ).status_code == 404
    path = revision_url(leaf) + "/where-used"
    current = client.get(path, headers=AUTH).json()["items"]
    assert str(root_id) not in {entry["parent_revision"]["id"] for entry in current}
    released = client.get(path + "?scope=released", headers=AUTH)
    assert released.status_code == 200, released.text
    assert [(row["parent_revision"]["id"], row["total_quantity"]) for row in
            released.json()["items"]] == [(str(root_id), 1)]


def test_search_and_assistant_use_the_released_relationship_graph(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    monkeypatch.setattr(get_settings(), "ai_tool_calling_enabled", False)
    root, subassembly, leaf, replacement = [ready_item() for _ in range(4)]
    root_id, sub_id, leaf_id, replacement_id = (
        uuid.UUID(row["revision_id"]) for row in (root, subassembly, leaf, replacement)
    )
    with SessionLocal() as db:
        root_rev, sub = (db.get(Revision, value) for value in (root_id, sub_id))
        for revision in (root_rev, sub):
            db.get(Item, revision.part_id).part_type = "ASSEMBLY"
        add_bom(db, root_rev, sub_id, 1, 1, latest_content_snapshot_id(db, root_id))
        add_bom(db, sub, leaf_id, 1, 1, latest_content_snapshot_id(db, sub_id))
        db.commit()
    assert client.post(revision_url(root) + "/release", headers=AUTH).status_code == 200
    ready_copy(root)
    with SessionLocal() as db:
        sub = db.get(Revision, sub_id)
        version = RevisionContentSnapshot(
            revision_id=sub_id, sequence=2, commit_id=uuid.uuid4(), created_by=sub.created_by,
        )
        db.add(version)
        db.flush()
        add_bom(db, sub, replacement_id, 2, 1, version.id)
        db.commit()

    relationship = {"type": "where_used", "depth": "recursive", "target_item_id": leaf["item_id"]}
    for filters, scope in (({"lifecycle": "RELEASED"}, None), ({}, "released")):
        search = client.post("/api/v1/search", headers=AUTH, json={
            "entity_type": "assembly", "filters": filters,
            "relationships": [{**relationship, "scope": scope}],
        })
        assert search.status_code == 200, search.text
        assert [row["revision_id"] for row in search.json()["results"]] == [str(root_id)]
    relationship["target_item_id"] = replacement["item_id"]
    none = client.post("/api/v1/search", headers=AUTH, json={
        "relationships": [{**relationship, "scope": "released"}],
    })
    assert none.status_code == 200 and none.json()["results"] == []

    result = client.post("/api/v1/ai/assistant/messages", headers=AUTH, json={
        "message": "Where is this used in released assemblies?",
        "context": {"item": {"item_id": leaf["item_id"], "revision_id": str(leaf_id)}},
    })
    assert result.status_code == 201, result.text
    assert result.json()["intent"] == "WHERE_USED"
    assert "1 released assembly" in result.json()["answer"]
    assert [row["revision_id"] for row in result.json()["references"]] == [str(root_id)]


def test_conflicting_baselines_block_release_in_either_occurrence_order(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    child, parent, root_a, root_b = [ready_item() for _ in range(4)]
    child_id, parent_id = (uuid.UUID(row["revision_id"]) for row in (child, parent))
    with SessionLocal() as db:
        revision = db.get(Revision, parent_id)
        db.get(Item, revision.part_id).part_type = "ASSEMBLY"
        add_bom(db, revision, child_id, 1, 1, latest_content_snapshot_id(db, revision.id))
        db.commit()
    assert client.post(revision_url(parent) + "/release", headers=AUTH).status_code == 200
    with SessionLocal() as db:
        child_revision = db.get(Revision, child_id)
        db.add(RevisionContentSnapshot(
            revision_id=child_id, sequence=2, commit_id=uuid.uuid4(),
            created_by=child_revision.created_by,
        ))
        for root, first, second in ((root_a, parent_id, child_id), (root_b, child_id, parent_id)):
            revision = db.get(Revision, uuid.UUID(root["revision_id"]))
            db.get(Item, revision.part_id).part_type = "ASSEMBLY"
            view = add_bom(db, revision, first, 1, 1, latest_content_snapshot_id(db, revision.id))
            db.add(BomLine(
                bom_view_revision_id=view.id, parent_revision_id=revision.id,
                child_revision_id=second, occurrence_key="second", quantity=1, sequence=1,
            ))
        db.commit()
    for root in (root_a, root_b):
        response = client.post(revision_url(root) + "/release", headers=AUTH)
        assert response.status_code == 409, response.text
        assert "incompatible content versions" in response.json()["detail"]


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
    assert "independent approval" in submitted.json()["release_blocker"]
    assert submitted.json()["release_blocker_source"] == {"section": "package", "revision_id": None}
    availability = client.get(revision_url(records[0]) + "/action-availability", headers=AUTH)
    assert availability.json()["release_blocker"]["change_id"] == change["id"]
    assert client.post(revision_url(records[0]) + "/release", headers=AUTH).status_code == 409
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    assert decide_package(url, submitted.json(), headers=AUTH).status_code == 403
    package = decide_package(url, submitted.json())
    assert package.status_code == 200, package.text
    assert package.json()["package_review"]["status"] == "APPROVED"
    assert "implementation tasks" in package.json()["release_blocker"]
    assert package.json()["release_blocker_source"] == {"section": "tasks", "revision_id": None}
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    task = change["tasks"][0]
    completed = client.post(url + f"/tasks/{task['id']}/complete", headers=AUTH)
    assert completed.status_code == 200, completed.text
    assert "requires approval" in completed.json()["release_blocker"]
    blocker_source = completed.json()["release_blocker_source"]
    assert blocker_source["section"] == "revisions"
    assert blocker_source["revision_id"] in {row["revision_id"] for row in records}
    review(records[0])
    denied = client.post(url + "/release", headers=AUTH)
    assert denied.status_code == 409, denied.text
    for row in records:
        assert client.get(revision_url(row), headers=AUTH).json()["lifecycle_state"] == "WORKING"
    review(records[1])
    ready = client.get(url, headers=AUTH).json()
    assert ready["release_blocker"] is None
    assert ready["release_blocker_source"] is None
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


def test_submitted_change_defaults_to_the_release_and_requires_the_same_evidence(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    before = ready_item()
    assert client.post(revision_url(before) + "/release", headers=AUTH).status_code == 200
    after = ready_copy(before)
    parent = ready_item()
    after_id = uuid.UUID(after["revision_id"])
    with SessionLocal() as db:
        db.get(Revision, after_id).metadata_json = {"material": "Aluminum"}
        assembly = db.get(Revision, uuid.UUID(parent["revision_id"]))
        db.get(Item, assembly.part_id).part_type = "ASSEMBLY"
        add_bom(
            db, assembly, uuid.UUID(before["revision_id"]), 1, 1,
            latest_content_snapshot_id(db, assembly.id),
        )
        db.commit()
    assert client.post(revision_url(parent) + "/release", headers=AUTH).status_code == 200
    parent_baseline = client.get(revision_url(parent) + "/release-baseline", headers=AUTH).json()
    created = client.post(
        "/api/v1/engineering-changes",
        headers=AUTH,
        json={
            "title": "Specify bracket material",
            "reason": "Capture material selection",
            "revisions": [
                {
                    "item_id": after["item_id"],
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
    assert saved["before_revision_id"] == before["revision_id"]
    assert saved["production_baseline"]["snapshot_id"] == saved["before_snapshot_id"]
    assert saved["released_parents"][0]["revision_id"] == parent["revision_id"]
    assert saved["released_parents"][0]["snapshot_id"] == parent_baseline["snapshot_id"]
    assert decide_package(url, submitted.json()).status_code == 200
    comparison_url = f"/api/v1/revision-comparisons/{saved['comparison_id']}"
    comparison = client.get(comparison_url, headers=AUTH)
    assert comparison.status_code == 200, comparison.text
    assert comparison.json()["to_revision_id"] == after["revision_id"]
    with SessionLocal() as db:
        db.get(Revision, after_id).derived_metadata_json = {"new_extraction": True}
        db.commit()
    review(after)
    assert "evidence changed" in client.get(url, headers=AUTH).json()["release_blocker"].lower()
    release = client.post(url + "/release", headers=AUTH)
    assert release.status_code == 409
    assert "Review evidence changed" in release.json()["detail"]
    assert client.get(comparison_url, headers=AUTH).json() == comparison.json()


def test_ask_modelryx_pilot_keeps_release_and_comparison_evidence_linked(monkeypatch):
    settings = get_settings()
    for key, value in {
        "require_release_approval": False,
        "ai_chat_provider": "openai_compatible",
        "ai_chat_base_url": "https://pilot.invalid/v1",
        "ai_chat_model": "pilot-chat",
        "ai_chat_allowed_origins": [],
        "ai_gateway_base_url": "https://pilot.invalid/v1",
        "ai_embedding_model": "pilot-embedding",
        "ai_embedding_allowed_origins": [],
    }.items():
        monkeypatch.setattr(settings, key, value)

    def unexpected_provider_call(*_args, **_kwargs):
        raise AssertionError("The pilot must be usable with both provider workloads blocked")

    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open", unexpected_provider_call
    )

    def result(response, status=200):
        assert response.status_code == status, response.text
        return response.json()

    before, parent = ready_item(), ready_item()
    item_id = uuid.UUID(before["item_id"])
    before_id = uuid.UUID(before["revision_id"])
    parent_id = uuid.UUID(parent["revision_id"])
    keyword = f"pilot{uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.get(Item, item_id).name = f"Bracket {keyword}"
        db.get(Revision, before_id).metadata_json = {"inspection": {"clearance_mm": 2.0}}
        assembly = db.get(Revision, parent_id)
        db.get(Item, assembly.part_id).part_type = "ASSEMBLY"
        add_bom(db, assembly, before_id, 1, 3, latest_content_snapshot_id(db, parent_id))
        db.commit()
    result(client.post(revision_url(before) + "/release", headers=AUTH))
    result(client.post(revision_url(parent) + "/release", headers=AUTH))
    parent_baseline = result(client.get(revision_url(parent) + "/release-baseline", headers=AUTH))
    after = ready_copy(before)
    after_id = uuid.UUID(after["revision_id"])
    with SessionLocal() as db:
        db.get(Revision, after_id).metadata_json = {"inspection": {"clearance_mm": 3.5}}
        db.commit()

    current = result(
        client.post(
            "/api/v1/ai/search",
            headers=AUTH,
            json={"query": f"Find part {keyword}"},
        )
    )
    assert current["trace"]["revision_scope"] == "current"
    assert current["trace"]["parser"] == "deterministic"
    assert {row["revision_id"] for row in current["results"]} == {after["revision_id"]}
    released = result(
        client.post(
            "/api/v1/ai/search",
            headers=AUTH,
            json={"query": "Only released", "refine_from": current["interpretation"]},
        )
    )
    assert released["trace"]["revision_scope"] == "released"
    assert released["interpretation"]["text"]["terms"] == [keyword]
    assert {row["revision_id"] for row in released["results"]} == {before["revision_id"]}

    change = result(
        client.post(
            "/api/v1/engineering-changes",
            headers=AUTH,
            json={
                "title": "Adjust bracket clearance",
                "reason": "Allow assembly tolerance",
                "revisions": [
                    {
                        "item_id": after["item_id"],
                        "after_revision_id": after["revision_id"],
                        "impact": "Fit",
                    }
                ],
            },
        ),
        201,
    )
    change_path = f"/api/v1/engineering-changes/{change['id']}"
    submitted = result(client.post(change_path + "/submit", headers=AUTH))
    target = submitted["revisions"][0]
    assert submitted["release_blocker_source"] == {"section": "package", "revision_id": None}
    assert target["production_baseline"]["revision_id"] == before["revision_id"]
    assert [
        (row["revision_id"], row["snapshot_id"], row["total_quantity"])
        for row in target["released_parents"]
    ] == [(parent["revision_id"], parent_baseline["snapshot_id"], 3)]
    assert client.get(change_path, headers=role_auth("reader")).status_code == 403

    comparison_path = f"/api/v1/revision-comparisons/{target['comparison_id']}"
    comparison = result(client.get(comparison_path, headers=AUTH))
    assert (comparison["from_revision_id"], comparison["to_revision_id"]) == (
        before["revision_id"],
        after["revision_id"],
    )
    assert (comparison["from_snapshot_id"], comparison["to_snapshot_id"]) == (
        target["before_snapshot_id"],
        target["after_snapshot_id"],
    )
    result(decide_package(change_path, submitted))
    assert result(client.get(change_path, headers=AUTH))["release_blocker_source"] == {
        "section": "revisions",
        "revision_id": after["revision_id"],
    }

    with SessionLocal() as db:
        db.get(Revision, after_id).metadata_json = {"inspection": {"clearance_mm": 7.0}}
        db.commit()
    answer = result(
        client.post(
            comparison_path + "/explanations",
            headers=AUTH,
            json={"level": "DETAILED", "comparison_only": True},
        ),
        201,
    )
    assert answer["mode"] == "DETERMINISTIC"
    saved_values = {
        row["change_key"]: row for domain in comparison["domains"] for row in domain["changes"]
    }
    cited = answer["verified_change_keys"]
    assert cited and set(cited) <= saved_values.keys()
    clearance = next(
        row for row in saved_values.values() if row["property_path"] == "inspection.clearance_mm"
    )
    assert clearance["change_key"] in cited
    assert (clearance["old_value"], clearance["new_value"], clearance["unit"]) == (2.0, 3.5, "mm")
    assert result(client.get(comparison_path, headers=AUTH)) == comparison
    blocker = result(client.get(change_path, headers=AUTH))["release_blocker"]
    assert "Review evidence changed" in blocker


def test_override_requires_reason_and_resubmission_requires_a_new_package_decision(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    older = ready_item()
    assert client.post(revision_url(older) + "/release", headers=AUTH).status_code == 200
    production = ready_copy(older)
    assert client.post(revision_url(production) + "/release", headers=AUTH).status_code == 200
    after = ready_copy(production, "C")
    review(after)
    target = {
        "item_id": after["item_id"], "before_revision_id": older["revision_id"],
        "after_revision_id": after["revision_id"], "impact": "Requalify both designs",
    }
    payload = {"title": "Requalify bracket", "reason": "Update tooling", "revisions": [target]}
    created = client.post("/api/v1/engineering-changes", json=payload, headers=AUTH)
    assert created.status_code == 201, created.text
    url = f"/api/v1/engineering-changes/{created.json()['id']}"
    assert client.post(url + "/submit", headers=AUTH).status_code == 422
    target["baseline_override_reason"] = "Requalification starts from the original design"
    assert client.put(url, json=payload, headers=AUTH).status_code == 200
    submitted = client.post(url + "/submit", headers=AUTH)
    assert submitted.status_code == 200, submitted.text
    row = submitted.json()["revisions"][0]
    assert row["production_baseline"]["revision_id"] == production["revision_id"]
    assert row["before_revision_id"] == older["revision_id"]
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    assert decide_package(url, submitted.json(), "REJECTED").status_code == 200
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    assert client.post(url + "/return-to-draft", headers=AUTH).status_code == 200
    payload["reason"] = "Update tooling and inspection criteria"
    assert client.put(url, json=payload, headers=AUTH).status_code == 200
    next_submission = client.post(url + "/submit", headers=AUTH)
    assert next_submission.status_code == 200, next_submission.text
    assert decide_package(url, submitted.json()).status_code == 409
    assert client.post(url + "/release", headers=AUTH).status_code == 409
    assert decide_package(url, next_submission.json()).status_code == 200
    released = client.post(url + "/release", headers=AUTH)
    assert released.status_code == 200, released.text
    with SessionLocal() as db:
        first = db.get(EngineeringChangeSubmission, uuid.UUID(
            submitted.json()["package_review"]["submission_id"]
        ))
        assert first.decision == "REJECTED"
        assert first.package_json["reason"] == "Update tooling"
