"""Restricted and obsolete standard parts in use (C4): release warning and insights."""

import uuid

import pytest
from modelryx.assistant.insights import revision_insights
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AuditLog,
    BomLine,
    BomViewRevision,
    Item,
    ItemProject,
    Project,
    Revision,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from sqlalchemy import select
from test_ai_feedback import identity
from test_classification import _attribute, _class, _put, people, token  # noqa: F401
from test_release_warning import ready_part, release, warning


@pytest.fixture
def parts(people, token):  # noqa: F811
    admin, governor = people["administrator-only"], people["administrator"]
    screw = _class(admin, f"{token}.SCREW", f"Screw {token}")
    _attribute(admin, screw["id"], "thread", "ENUM", allowed_values=["M5", "M6"], required=True)
    _attribute(admin, screw["id"], "length", "NUMBER", unit="mm", required=True)
    top, old, good, odd = (
        ready_part(f"Frame-{token}"),
        ready_part(f"Old-screw-{token}"),
        ready_part(f"Good-screw-{token}"),
        ready_part(f"Odd-screw-{token}"),
    )
    for record, values, status in (
        (old, {"thread": "M6", "length": 20}, "OBSOLETE"),
        (good, {"thread": "M6", "length": 20}, "PREFERRED"),
        (odd, {"thread": "M5", "length": 8}, "RESTRICTED"),
    ):
        body = {"class_id": screw["id"], "attribute_values": values, "standard_status": status}
        assert _put(governor, record["item_id"], body).status_code == 200
    with SessionLocal() as db:
        db.get(Item, uuid.UUID(top["item_id"])).part_type = "ASSEMBLY"
        db.commit()
    _bom(top, [old, odd])
    return top, old, good, odd


def _bom(parent: dict, children: list[dict]) -> None:
    with SessionLocal() as db:
        revision = db.get(Revision, uuid.UUID(parent["revision_id"]))
        view = BomViewRevision(
            revision_id=revision.id,
            snapshot_id=latest_content_snapshot_id(db, revision.id),
            sequence=1,
            created_by=revision.created_by,
        )
        db.add(view)
        db.flush()
        for index, child in enumerate(children):
            db.add(
                BomLine(
                    bom_view_revision_id=view.id,
                    parent_revision_id=revision.id,
                    child_revision_id=uuid.UUID(child["revision_id"]),
                    occurrence_key=f"component-{index}",
                    quantity=1,
                    sequence=index,
                )
            )
        db.commit()


def _insights(record):
    _, subject, _ = identity("administrator")
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(record["item_id"]))
        revision = db.get(Revision, uuid.UUID(record["revision_id"]))
        return revision_insights(db, subject, item, revision).data()


def test_release_warning_names_avoided_parts_with_a_preferred_alternative(monkeypatch, parts):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    top, old, good, odd = parts
    found = warning(top)
    rows = {row["item_id"]: row for row in found["standard_parts"]}
    assert list(rows) == [old["item_id"], odd["item_id"]]  # obsolete first
    assert rows[old["item_id"]]["standard_status"] == "OBSOLETE"
    assert rows[old["item_id"]]["alternative"]["item_id"] == good["item_id"]
    assert rows[old["item_id"]]["alternative"]["standard_status"] == "PREFERRED"
    assert rows[odd["item_id"]]["alternative"] is None  # no M5 x 8 recommended part
    assert found["standard_parts_hidden_count"] == 0

    # Released components are not in work, but the warning about them stays.
    release(old)
    release(odd)
    found = warning(top)
    assert found["components"] == [] and len(found["standard_parts"]) == 2
    release(top)
    with SessionLocal() as db:
        details = db.scalar(
            select(AuditLog.details_json).where(
                AuditLog.entity_id == uuid.UUID(top["revision_id"]),
                AuditLog.action == "revision.released",
            )
        )
    assert details["restricted_or_obsolete_components"] == 2


def test_avoided_parts_the_reader_cannot_open_are_only_counted(monkeypatch, parts):
    monkeypatch.setattr(get_settings(), "require_release_approval", False)
    top, old, _, odd = parts
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(old["item_id"]))
        project = Project(
            key=uuid.uuid4().hex[:10].upper(), name="Secret", created_by=item.created_by
        )
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=item.id, project_id=project.id))
        db.commit()
    _, _, headers = identity("reviewer")
    found = warning(top, headers)
    assert [row["item_id"] for row in found["standard_parts"]] == [odd["item_id"]]
    assert found["standard_parts_hidden_count"] == 1


def test_assembly_insight_lists_avoided_components(parts):
    top, old, good, odd = parts
    data = _insights(top)
    assert data["checks"]["avoided_components"] == "checked"
    insight = next(i for i in data["insights"] if i["code"] == "AVOIDED_STANDARD_COMPONENTS")
    assert insight["severity"] == "warning"
    assert insight["title"] == "2 components are restricted or obsolete standard parts"
    assert "is obsolete; use" in insight["message"] and "is restricted." in insight["message"]
    related = {row["item_id"] for row in insight["related"]}
    assert related == {old["item_id"], odd["item_id"], good["item_id"]}


def test_an_obsolete_part_points_to_its_replacement(parts):
    _, old, good, odd = parts
    insight = next(i for i in _insights(old)["insights"] if i["code"] == "STANDARD_PART_AVOIDED")
    assert insight["title"] == "This is an obsolete standard part"
    assert insight["message"].startswith("Do not use it in new designs. Instead:")
    assert [row["item_id"] for row in insight["related"]] == [good["item_id"]]
    restricted = next(i for i in _insights(odd)["insights"] if i["code"] == "STANDARD_PART_AVOIDED")
    assert restricted["message"] == "Use it only with a reviewer's agreement."
    assert not any(i["code"] == "STANDARD_PART_AVOIDED" for i in _insights(good)["insights"])
