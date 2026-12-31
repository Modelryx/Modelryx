"""Releasing an assembly names its components that are still in work, and stays possible."""

import uuid

from artifact_helpers import commit_item
from auth_helpers import AUTH
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Item, ItemProject, ProcessingJob, Project, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id
from sqlalchemy import select, update
from test_ai_feedback import identity
from test_engineering_changes import add_bom, decide_package, review, revision_url
from test_revision_approval_workflow import client


def ready_part(name: str) -> dict:
    record = commit_item(
        client,
        item_number=f"{name}-{uuid.uuid4().hex}",
        name=name,
        files=[(f"{name}.FCStd", uuid.uuid4().bytes)],
    )
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(record["revision_id"])).state = "READY"
        db.execute(
            update(ProcessingJob)
            .where(ProcessingJob.revision_id == uuid.UUID(record["revision_id"]))
            .values(state="SUCCEEDED", stage="COMPLETED")
        )
        db.commit()
    return record


def contains(parent: dict, child: dict) -> None:
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(parent["revision_id"]))
        snapshot_id = latest_content_snapshot_id(db, revision.id)
        add_bom(db, revision, uuid.UUID(child["revision_id"]), 1, 1, snapshot_id)
        db.commit()


def warning(record: dict, headers=AUTH):
    response = client.get(revision_url(record) + "/action-availability", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["release_blocker"] is None
    return response.json()["release_warning"]


def names(value: dict) -> list[str]:
    return [row["item_name"] for row in value["components"]]


def release(record: dict) -> None:
    response = client.post(revision_url(record) + "/release", headers=AUTH)
    assert response.status_code == 200, response.text


def recorded(record: dict) -> int:
    with SessionLocal() as db:
        return db.scalar(
            select(AuditLog.details_json).where(
                AuditLog.entity_id == uuid.UUID(record["revision_id"]),
                AuditLog.action == "revision.released",
            )
        )["components_in_work"]


def test_warning_names_working_components_at_any_level(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    top, middle, pin = ready_part("Top"), ready_part("Middle"), ready_part("Pin")
    contains(top, middle)
    contains(middle, pin)
    assert names(warning(top)) == ["Middle", "Pin"]
    assert names(warning(middle)) == ["Pin"]
    assert warning(pin) is None

    release(middle)
    assert recorded(middle) == 1
    # The pin is in work below a released assembly too.
    assert names(warning(top)) == ["Pin"]
    release(pin)
    assert warning(top) is None
    release(top)
    assert recorded(top) == 0


def test_warning_only_counts_components_that_the_reader_cannot_open(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    top, secret = ready_part("Top"), ready_part("Secret")
    contains(top, secret)
    _, _, headers = identity("reviewer")
    assert names(warning(top, headers)) == ["Secret"]
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(secret["item_id"]))
        project = Project(
            key=uuid.uuid4().hex[:10].upper(), name="Secret", created_by=item.created_by
        )
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=item.id, project_id=project.id))
        db.commit()
    assert warning(top, headers) == {
        "components": [],
        "hidden_count": 1,
        "standard_parts": [],
        "standard_parts_hidden_count": 0,
    }


def test_change_order_warns_only_about_components_outside_the_change(monkeypatch):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    top, included, outside = ready_part("Top"), ready_part("Included"), ready_part("Outside")
    contains(top, included)
    contains(included, outside)
    review(top)
    review(included)
    created = client.post(
        "/api/v1/engineering-changes",
        headers=AUTH,
        json={
            "title": "Release together",
            "reason": "New product",
            "revisions": [
                {
                    "item_id": record["item_id"],
                    "after_revision_id": record["revision_id"],
                    "impact": "First release",
                }
                for record in (top, included)
            ],
        },
    )
    assert created.status_code == 201, created.text
    url = f"/api/v1/engineering-changes/{created.json()['id']}"
    submitted = client.post(url + "/submit", headers=AUTH)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["release_warning"] is None  # Something else blocks it.
    approved = decide_package(url, submitted.json())
    assert approved.status_code == 200, approved.text
    ready = client.get(url, headers=AUTH).json()
    assert ready["release_blocker"] is None
    assert names(ready["release_warning"]) == ["Outside"]
    released = client.post(url + "/release", headers=AUTH)
    assert released.status_code == 200, released.text
    assert released.json()["status"] == "RELEASED"
    assert released.json()["release_warning"] is None
    assert recorded(top) == recorded(included) == 1
