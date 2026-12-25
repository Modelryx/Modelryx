"""Change impact analysis in Ask Modelryx (L2)."""

import uuid
from datetime import UTC, datetime, timedelta

from auth_helpers import AUTH
from modelryx.assistant.change_impact import analyze_change_impact
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.suggestions import CATALOG
from modelryx.assistant.tools import EngineeringToolRegistry, RevisionArguments
from modelryx.core.auth import Principal, principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AiToolExecution,
    BomLine,
    BomViewRevision,
    Checkout,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
    Revision,
    RevisionApprovalRequest,
    RevisionContentSnapshot,
    RevisionRelease,
    User,
)
from sqlalchemy import select
from test_assistant_phase31a import _assembly_item, client

QUESTION = "What is affected if I change this revision?"


def _context(item_id: str, revision_id: str) -> dict:
    return {"item": {"item_id": item_id, "revision_id": revision_id}}


def _released_assembly(db, user: User, component_revision_id: uuid.UUID) -> Revision:
    assembly = Item(
        part_number=f"PF-REL-{uuid.uuid4().hex[:8]}",
        name="Released Pump",
        part_type="ASSEMBLY",
        created_by=user.id,
    )
    db.add(assembly)
    db.flush()
    revision = Revision(
        part_id=assembly.id,
        revision_code="A",
        cad_system="FreeCAD",
        native_format="FCStd",
        metadata_json={},
        state="READY",
        metadata_status="READY",
        lifecycle_state="RELEASED",
        released_at=datetime.now(UTC),
        created_by=user.id,
    )
    db.add(revision)
    db.flush()
    assembly.current_revision_id = revision.id
    snapshot = RevisionContentSnapshot(
        revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=user.id
    )
    db.add(snapshot)
    db.flush()
    view = BomViewRevision(
        revision_id=revision.id, snapshot_id=snapshot.id, sequence=1, created_by=user.id
    )
    db.add(view)
    db.flush()
    db.add(
        BomLine(
            bom_view_revision_id=view.id,
            parent_revision_id=revision.id,
            child_revision_id=component_revision_id,
            occurrence_key=f"pump-{uuid.uuid4().hex}",
            quantity=4,
            sequence=0,
        )
    )
    # A pinned production baseline, so this fixture never becomes a legacy release that
    # other where-used tests would see.
    db.add(
        RevisionRelease(
            revision_id=revision.id,
            snapshot_id=snapshot.id,
            evidence_json={
                "revisions": {
                    str(revision.id): {"bom_view_id": str(view.id)},
                    str(component_revision_id): {"bom_view_id": None},
                }
            },
        )
    )
    return revision


def _rich_impact() -> dict:
    """A released component used in a working and a released assembly, with open work."""
    assembly_id, assembly_revision_id, component_id, component_revision_id, _ = _assembly_item()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        component_revision = db.get(Revision, uuid.UUID(component_revision_id))
        component_revision.lifecycle_state = "RELEASED"
        component_revision.released_at = datetime.now(UTC)
        released = _released_assembly(db, user, component_revision.id)
        newer = Revision(
            part_id=uuid.UUID(component_id),
            revision_code="B",
            cad_system="FreeCAD",
            native_format="FCStd",
            metadata_json={},
            state="READY",
            metadata_status="READY",
            created_by=user.id,
            created_at=datetime.now(UTC) + timedelta(seconds=1),
        )
        db.add(newer)
        db.flush()
        change = EngineeringChange(
            number=f"ECO-{uuid.uuid4().hex[:12].upper()}",
            title="Thicker bearing housing",
            reason="Field failures",
            priority="HIGH",
            owner_id=user.id,
            created_by=user.id,
            tasks_json=[],
        )
        db.add(change)
        db.flush()
        db.add(
            EngineeringChangeRevision(
                change_id=change.id,
                item_id=uuid.UUID(component_id),
                before_revision_id=component_revision.id,
                after_revision_id=newer.id,
                impact="Housing wall 2 mm thicker",
            )
        )
        snapshot = db.scalar(
            select(RevisionContentSnapshot.id).where(
                RevisionContentSnapshot.revision_id == uuid.UUID(assembly_revision_id)
            )
        )
        db.add(
            RevisionApprovalRequest(
                revision_id=uuid.UUID(assembly_revision_id),
                snapshot_id=snapshot,
                reviewer_group_name="Mechanical review",
                requested_by=user.id,
                due_at=datetime.now(UTC) + timedelta(days=3),
            )
        )
        db.add(
            Checkout(
                part_id=uuid.UUID(assembly_id),
                revision_id=uuid.UUID(assembly_revision_id),
                owner_id=user.id,
                root_revision_id=uuid.UUID(assembly_revision_id),
                expires_at=datetime.now(UTC) + timedelta(hours=2),
            )
        )
        db.commit()
        return {
            "assembly_id": assembly_id,
            "assembly_revision_id": assembly_revision_id,
            "component_id": component_id,
            "component_revision_id": component_revision_id,
            "released_revision_id": str(released.id),
            "released_item_id": str(released.part_id),
            "change_number": change.number,
            "user_name": user.display_name,
        }


def test_change_impact_question_is_classified_only_with_an_open_item() -> None:
    context = AssistantContext.model_validate(_context(str(uuid.uuid4()), str(uuid.uuid4())))
    for question in (
        QUESTION,
        "What would break if we change this part?",
        "Show the change impact",
        "Which assemblies are impacted if I modify this?",
    ):
        assert classify_intent(question, context) == "CHANGE_IMPACT", question
    assert classify_intent("What changed from the previous revision?", context) == (
        "COMPARE_REVISIONS"
    )
    assert classify_intent("Which current assemblies use this revision?", context) == "WHERE_USED"
    assert classify_intent("Find parts affected by corrosion", context) == "ENGINEERING_SEARCH"
    assert any(phrasing.text == QUESTION for phrasing in CATALOG)


def test_assistant_reports_working_assembly_impact_for_unreleased_part() -> None:
    assembly_id, assembly_revision_id, component_id, component_revision_id, _ = _assembly_item()
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": QUESTION, "context": _context(component_id, component_revision_id)},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["intent"] == "CHANGE_IMPACT"
    assert "Current assemblies that use this revision: 1" in body["answer"]
    assert "Motor Assembly" in body["answer"]
    assert "no released revision" in body["answer"]
    assert "Open engineering changes: 0" in body["answer"]
    action = {"type": "OPEN_REVISION", "item_id": assembly_id, "revision_id": assembly_revision_id}
    assert action in body["actions"]
    with SessionLocal() as db:
        execution = db.scalar(
            select(AiToolExecution)
            .where(AiToolExecution.tool_name == "analyze_change_impact")
            .order_by(AiToolExecution.created_at.desc())
        )
        assert execution is not None


def test_assistant_reports_released_assemblies_changes_approvals_and_checkouts() -> None:
    facts = _rich_impact()
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": QUESTION,
            "context": _context(facts["component_id"], facts["component_revision_id"]),
        },
    )
    assert response.status_code == 201, response.text
    answer = response.json()["answer"]
    # The released assembly is also its item's latest revision, so it counts in both lists.
    assert "Current assemblies that use this revision: 2" in answer
    assert "Released assemblies that use production revision A: 1" in answer
    assert "Released Pump" in answer and "quantity 4" in answer
    assert "Open engineering changes: 1" in answer
    assert facts["change_number"] in answer and "Thicker bearing housing" in answer
    assert "Pending approvals: 1" in answer and "Mechanical review" in answer
    assert "Active checkouts: 1" in answer and facts["user_name"] in answer
    assert "newer revisions already exist (B)" in answer
    references = {ref["revision_id"] for ref in response.json()["references"]}
    assert {facts["assembly_revision_id"], facts["released_revision_id"]} <= references


def test_change_impact_tool_returns_bounded_structured_evidence() -> None:
    facts = _rich_impact()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        registry = EngineeringToolRegistry(db, principal_for_user(user))
        assert "analyze_change_impact" in {tool.name for tool in registry.definitions}
        result = registry.analyze_change_impact(
            RevisionArguments(
                item_id=facts["component_id"], revision_id=facts["component_revision_id"]
            )
        )
    data = result.data
    assert data["current_assembly_total"] == 2
    assert data["released_assembly_total"] == 1
    assert data["production_baseline"]["revision_code"] == "A"
    assert [change["number"] for change in data["open_changes"]] == [facts["change_number"]]
    assert data["open_changes"][0]["items"][0]["after_revision_code"] == "B"
    assert len(data["pending_approvals"]) == 1
    assert data["active_checkouts"][0]["checked_out_by"] == facts["user_name"]
    assert [row["revision_code"] for row in data["newer_revisions"]] == ["B"]
    assert data["open_changes_checked"] is True
    assert "Changing" in result.summary
    # Every referenced revision carries a snapshot binding for later re-verification.
    assert len(result.versions) == len(result.references) == 3


def test_change_impact_without_change_role_is_partial() -> None:
    _, _, component_id, component_revision_id, _ = _assembly_item()
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(component_id))
        revision = db.get(Revision, uuid.UUID(component_revision_id))
        impact = analyze_change_impact(
            db, Principal("impact-reader", "Reader", ("reader",)), item, revision
        )
    assert impact.changes_checked is False
    assert impact.open_changes == []
    assert impact.coverage == "partial"
    assert any(
        "designer, reviewer or administrator role required" in warning
        for warning in impact.warnings
    )


def test_administrators_see_open_changes_in_change_impact() -> None:
    _, _, component_id, component_revision_id, _ = _assembly_item()
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(component_id))
        revision = db.get(Revision, uuid.UUID(component_revision_id))
        impact = analyze_change_impact(
            db, Principal("impact-admin", "Admin", ("administrator",)), item, revision
        )
    assert impact.changes_checked is True
    assert not any("role required" in warning for warning in impact.warnings)
