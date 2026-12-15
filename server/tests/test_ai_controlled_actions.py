"""L4 controlled actions: typed proposals that change nothing until the user confirms."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from auth_helpers import AUTH
from modelryx.actions.audit_check import unconfirmed_writes
from modelryx.actions.models import (
    CreateChangeRequestArguments,
    UpdateItemPropertiesArguments,
)
from modelryx.core.db import SessionLocal
from modelryx.models import (
    AIActionProposal,
    AuditLog,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
)
from pydantic import ValidationError
from sqlalchemy import select
from test_revision_approval_workflow import client, ready_item, role_auth

BASE = "/api/v1/ai/actions"


def propose(tool, arguments, headers=AUTH):
    return client.post(
        f"{BASE}/proposals", headers=headers, json={"tool_name": tool, "arguments": arguments}
    )


def confirm(proposal_id, headers=AUTH, key=None):
    return client.post(
        f"{BASE}/proposals/{proposal_id}/confirm",
        headers=headers,
        json={"confirmed": True, "idempotency_key": key or f"key-{uuid.uuid4()}"},
    )


def audit_for(entity_id):
    with SessionLocal() as db:
        return [
            (row.action, row.details_json)
            for row in db.scalars(
                select(AuditLog)
                .where(AuditLog.entity_id == entity_id)
                .order_by(AuditLog.occurred_at)
            )
        ]


def item_values(item_id):
    with SessionLocal() as db:
        item = db.get(Item, uuid.UUID(item_id))
        return item.name, item.description, item.category


def test_tools_are_listed_with_their_risk_and_schema():
    tools = {tool["name"]: tool for tool in client.get(f"{BASE}/tools", headers=AUTH).json()}
    assert {"request_validation", "update_item_properties", "create_change_request"} <= set(tools)
    assert tools["update_item_properties"]["risk"] == "MEDIUM"
    assert tools["create_change_request"]["requires_confirmation"] is True
    assert "item_id" in tools["update_item_properties"]["input_schema"]["properties"]
    assert client.get(f"{BASE}/tools", headers=role_auth("reader")).json() == []


def test_item_properties_change_only_after_confirmation():
    committed = ready_item()
    item_id = committed["item_id"]
    before = item_values(item_id)
    response = propose(
        "update_item_properties",
        {"item_id": item_id, "description": "Laser-cut bracket, 3 mm", "category": "Brackets"},
    )
    assert response.status_code == 201, response.text
    proposal = response.json()
    assert proposal["status"] == "PENDING"
    assert proposal["target_type"] == "item"
    assert proposal["preview"]["changes"]["category"]["after"] == "Brackets"
    assert proposal["arguments"] == {
        "item_id": item_id,
        "description": "Laser-cut bracket, 3 mm",
        "category": "Brackets",
    }
    # Proposing wrote nothing to the item and no item audit row.
    assert item_values(item_id) == before
    assert [action for action, _ in audit_for(uuid.UUID(item_id))].count("item.updated") == 0

    executed = confirm(proposal["id"])
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "SUCCEEDED"
    assert executed.json()["result"]["fields"] == ["category", "description"]
    assert item_values(item_id) == (before[0], "Laser-cut bracket, 3 mm", "Brackets")
    updates = [d for action, d in audit_for(uuid.UUID(item_id)) if action == "item.updated"]
    assert updates[-1]["ai_action_proposal_id"] == proposal["id"]
    assert client.get(f"{BASE}/proposals/{proposal['id']}", headers=AUTH).json()["status"] == (
        "EXECUTED"
    )
    # A second confirmation is refused; the same idempotency key returns the same execution.
    assert confirm(proposal["id"]).status_code == 409


def test_same_idempotency_key_returns_the_first_execution():
    committed = ready_item()
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Plates"}
    ).json()
    first = confirm(proposal["id"], key="idem-key-1-" + proposal["id"])
    again = confirm(proposal["id"], key="idem-key-1-" + proposal["id"])
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]


def test_a_changed_item_makes_the_proposal_stale():
    committed = ready_item()
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Shafts"}
    ).json()
    patched = client.patch(
        f"/api/v1/items/{committed['item_id']}", headers=AUTH, json={"description": "edited"}
    )
    assert patched.status_code == 200, patched.text
    stale = confirm(proposal["id"])
    assert stale.status_code == 409
    assert "Target state changed" in stale.json()["detail"]
    assert client.get(f"{BASE}/proposals/{proposal['id']}", headers=AUTH).json()["status"] == (
        "STALE"
    )
    assert item_values(committed["item_id"])[2] != "Shafts"


def test_expired_and_cancelled_proposals_never_run():
    committed = ready_item()
    expired = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Late"}
    ).json()
    with SessionLocal() as db:
        db.get(AIActionProposal, uuid.UUID(expired["id"])).expires_at = datetime.now(
            UTC
        ) - timedelta(seconds=1)
        db.commit()
    assert confirm(expired["id"]).json()["detail"] == "Proposal has expired"
    cancelled = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Never"}
    ).json()
    assert (
        client.post(f"{BASE}/proposals/{cancelled['id']}/cancel", headers=AUTH).json()["status"]
        == "CANCELLED"
    )
    assert confirm(cancelled["id"]).status_code == 409
    assert item_values(committed["item_id"])[2] not in {"Late", "Never"}


def test_proposals_follow_roles_and_ownership():
    committed = ready_item()
    reader = role_auth("reader")
    denied = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "X"}, reader
    )
    assert denied.status_code == 403
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Mine"}
    ).json()
    # Another designer cannot see or confirm someone else's proposal.
    other = role_auth("designer")
    assert client.get(f"{BASE}/proposals/{proposal['id']}", headers=other).status_code == 404
    assert confirm(proposal["id"], headers=other).status_code == 404


def test_invalid_arguments_and_no_op_changes_are_rejected():
    committed = ready_item()
    assert propose("update_item_properties", {"item_id": committed["item_id"]}).status_code == 422
    assert (
        propose(
            "update_item_properties",
            {"item_id": committed["item_id"], "status": "ARCHIVED"},
        ).status_code
        == 422
    )
    name = item_values(committed["item_id"])[0]
    same = propose("update_item_properties", {"item_id": committed["item_id"], "name": name})
    assert same.status_code == 422
    assert "match the item" in same.json()["detail"]
    missing = propose("update_item_properties", {"item_id": str(uuid.uuid4()), "name": "x"})
    assert missing.status_code == 404
    assert propose("delete_everything", {}).status_code == 422


def test_draft_change_request_is_created_only_after_confirmation():
    committed = ready_item()
    arguments = {
        "title": "Thicken bracket web",
        "reason": "Field reports of cracking at the web",
        "priority": "HIGH",
        "revisions": [
            {
                "item_id": committed["item_id"],
                "revision_id": committed["revision_id"],
                "impact": "Web thickness 3 mm to 4 mm",
            }
        ],
    }
    response = propose("create_change_request", arguments)
    assert response.status_code == 201, response.text
    proposal = response.json()
    assert proposal["target_type"] == "engineering_change"
    assert proposal["target_id"] == proposal["id"]
    assert proposal["preview"]["affected"][0]["impact"] == "Web thickness 3 mm to 4 mm"
    with SessionLocal() as db:
        assert db.get(EngineeringChange, uuid.UUID(proposal["id"])) is None

    executed = confirm(proposal["id"])
    assert executed.json()["status"] == "SUCCEEDED", executed.text
    change_id = uuid.UUID(executed.json()["result"]["change_id"])
    assert change_id == uuid.UUID(proposal["id"])
    with SessionLocal() as db:
        change = db.get(EngineeringChange, change_id)
        assert (change.status, change.priority, change.title) == (
            "DRAFT",
            "HIGH",
            "Thicken bracket web",
        )
        targets = db.scalars(
            select(EngineeringChangeRevision).where(
                EngineeringChangeRevision.change_id == change_id
            )
        ).all()
        assert [str(target.after_revision_id) for target in targets] == [committed["revision_id"]]
    created = [d for action, d in audit_for(change_id) if action == "engineering_change.created"]
    assert created[0]["ai_action_proposal_id"] == proposal["id"]
    detail = client.get(f"/api/v1/engineering-changes/{change_id}", headers=AUTH)
    assert detail.status_code == 200, detail.text


def test_change_request_without_revisions_and_with_bad_targets():
    plain = propose(
        "create_change_request", {"title": "Review fastener standard", "reason": "Audit finding"}
    )
    assert plain.status_code == 201, plain.text
    assert confirm(plain.json()["id"]).json()["result"]["number"].startswith("ECO-")
    committed = ready_item()
    twice = {
        "item_id": committed["item_id"],
        "revision_id": committed["revision_id"],
        "impact": "x",
    }
    duplicate = propose(
        "create_change_request", {"title": "t", "reason": "r", "revisions": [twice, twice]}
    )
    assert duplicate.status_code == 422
    hidden = propose(
        "create_change_request",
        {
            "title": "t",
            "reason": "r",
            "revisions": [{**twice, "revision_id": str(uuid.uuid4())}],
        },
    )
    assert hidden.status_code == 404


def test_failed_execution_leaves_no_partial_change(monkeypatch):
    committed = ready_item()
    proposal = propose(
        "update_item_properties",
        {"item_id": committed["item_id"], "category": "Partial", "description": "Partial"},
    ).json()
    from modelryx.actions import handlers

    original = handlers._audit

    def failing_audit(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("disk full")

    monkeypatch.setattr(handlers, "_audit", failing_audit)
    executed = confirm(proposal["id"])
    assert executed.json()["status"] == "FAILED"
    assert executed.json()["error"]["message"] == "disk full"
    assert item_values(committed["item_id"])[1:] != ("Partial", "Partial")
    assert client.get(f"{BASE}/proposals/{proposal['id']}", headers=AUTH).json()["status"] == (
        "FAILED"
    )


def test_staging_validation_still_uses_the_engine():
    response = propose("request_validation", {"staging_id": str(uuid.uuid4())})
    assert response.status_code == 404


def test_audit_check_finds_no_unconfirmed_action_writes():
    committed = ready_item()
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Audited"}
    ).json()
    confirm(proposal["id"])
    with SessionLocal() as db:
        report = unconfirmed_writes(db)
    assert report["action_writes"] >= 1
    # The database is shared with other tests: judge this test's own action writes.
    mine = [row for row in report["unconfirmed"] if row["proposal_id"] == proposal["id"]]
    assert mine == []


def test_audit_check_reports_a_write_without_confirmation():
    committed = ready_item()
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Forged"}
    ).json()
    with SessionLocal() as db:
        actor = db.scalar(
            select(AIActionProposal.requested_by).where(
                AIActionProposal.id == uuid.UUID(proposal["id"])
            )
        )
        db.add(
            AuditLog(
                actor_id=actor,
                action="item.updated",
                entity_type="item",
                entity_id=uuid.UUID(committed["item_id"]),
                request_id="forged",
                details_json={"ai_action_proposal_id": proposal["id"]},
            )
        )
        db.commit()
        report = unconfirmed_writes(db)
        forged = [row for row in report["unconfirmed"] if row["proposal_id"] == proposal["id"]]
        assert forged[0]["problem"] == "proposal is pending"
        # Clean up so the shared database's gate stays green for other tests.
        for row in db.scalars(select(AuditLog).where(AuditLog.request_id == "forged")):
            db.delete(row)
        db.commit()


@pytest.mark.parametrize(
    ("model", "value"),
    [
        (UpdateItemPropertiesArguments, {"item_id": str(uuid.uuid4()), "name": "  "}),
        (UpdateItemPropertiesArguments, {"item_id": str(uuid.uuid4()), "sql": "x"}),
        (CreateChangeRequestArguments, {"title": "", "reason": "r"}),
        (CreateChangeRequestArguments, {"title": "t", "reason": "r", "priority": "NOW"}),
    ],
)
def test_argument_models_are_strict(model, value):
    with pytest.raises(ValidationError):
        model.model_validate(value)


def test_only_the_requester_can_confirm_even_an_administrator_cannot():
    committed = ready_item()
    designer = role_auth("designer")
    proposal = propose(
        "update_item_properties", {"item_id": committed["item_id"], "category": "Admin"}
    ).json()
    admin = role_auth("administrator")
    assert client.get(f"{BASE}/proposals/{proposal['id']}", headers=admin).status_code == 200
    assert confirm(proposal["id"], headers=admin).status_code == 403
    assert confirm(proposal["id"], headers=designer).status_code == 404
