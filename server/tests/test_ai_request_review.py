"""L4 request_review: submit a revision for review only after the user confirms."""

import uuid

from auth_helpers import AUTH
from modelryx.actions.audit_check import unconfirmed_writes
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, Revision, RevisionApprovalRequest, UserGroup
from sqlalchemy import select
from test_ai_controlled_actions import BASE, confirm, propose
from test_revision_approval_workflow import client, ready_item, role_auth, submit


def review_args(committed, **extra):
    return {"item_id": committed["item_id"], "revision_id": committed["revision_id"], **extra}


def approvals_for(revision_id):
    with SessionLocal() as db:
        return list(
            db.scalars(
                select(RevisionApprovalRequest).where(
                    RevisionApprovalRequest.revision_id == uuid.UUID(revision_id)
                )
            )
        )


def test_review_is_requested_only_after_confirmation():
    committed = ready_item()
    response = propose("request_review", review_args(committed, comment="Ready for release"))
    assert response.status_code == 201, response.text
    proposal = response.json()
    assert proposal["target_type"] == "revision"
    assert proposal["target_id"] == committed["revision_id"]
    preview = proposal["preview"]
    assert preview["title"].startswith("Request review of ")
    assert preview["review"]["comment"] == "Ready for release"
    assert preview["review"]["required_approvals"] >= 1
    assert preview["review"]["reviewers"] == "Any eligible reviewer"
    assert "replaces" not in preview
    # Proposing wrote nothing to the revision's reviews.
    assert approvals_for(committed["revision_id"]) == []

    execution = confirm(proposal["id"])
    assert execution.status_code == 200, execution.text
    assert execution.json()["status"] == "SUCCEEDED", execution.text
    [approval] = approvals_for(committed["revision_id"])
    assert approval.status == "PENDING"
    assert approval.request_comment == "Ready for release"
    assert execution.json()["result"]["approval_id"] == str(approval.id)
    with SessionLocal() as db:
        audit = db.scalar(select(AuditLog).where(AuditLog.entity_id == approval.id))
        assert audit.action == "revision.approval_requested"
        assert audit.details_json["ai_action_proposal_id"] == proposal["id"]
        report = unconfirmed_writes(db)
    assert [row for row in report["unconfirmed"] if row["proposal_id"] == proposal["id"]] == []
    # The revision page shows the request as usual.
    listed = client.get(
        f"/api/v1/items/{committed['item_id']}/revisions/{committed['revision_id']}"
        "/approval-requests",
        headers=AUTH,
    )
    assert [row["id"] for row in listed.json()] == [str(approval.id)]


def test_the_same_rules_as_the_revision_page_apply():
    committed = ready_item()
    # Only the revision creator can request review.
    assert propose("request_review", review_args(committed), role_auth("engineer")).status_code == (
        403
    )
    assert propose("request_review", review_args(committed), role_auth("reader")).status_code == 403
    # Processing must have finished.
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(committed["revision_id"])).state = "PROCESSING"
        db.commit()
    unprocessed = propose("request_review", review_args(committed))
    assert unprocessed.status_code == 409
    assert "Revision processing must finish" in unprocessed.json()["detail"]
    # Emergency reviews stay manual: the arguments do not accept them.
    other = ready_item()
    emergency = propose("request_review", review_args(other, emergency=True))
    assert emergency.status_code == 422
    # Unknown revision.
    missing = propose(
        "request_review", {"item_id": other["item_id"], "revision_id": str(uuid.uuid4())}
    )
    assert missing.status_code == 404


def test_an_identical_pending_review_is_refused():
    committed = ready_item()
    assert submit(committed).status_code == 201
    response = propose("request_review", review_args(committed))
    assert response.status_code == 409
    assert "already has a pending review" in response.json()["detail"]


def test_a_review_requested_meanwhile_makes_the_proposal_stale():
    committed = ready_item()
    proposal = propose("request_review", review_args(committed)).json()
    assert submit(committed).status_code == 201
    stale = confirm(proposal["id"])
    assert stale.status_code == 409
    status = client.get(f"{BASE}/proposals/{proposal['id']}", headers=AUTH).json()["status"]
    assert status == "STALE"
    assert len(approvals_for(committed["revision_id"])) == 1


def test_reviewer_group_is_checked_and_shown():
    committed = ready_item()
    with SessionLocal() as db:
        creator = db.get(Revision, uuid.UUID(committed["revision_id"])).created_by
        inactive = UserGroup(
            name=f"Retired {uuid.uuid4().hex[:6]}", is_active=False, created_by=creator
        )
        active = UserGroup(
            name=f"Mechanical {uuid.uuid4().hex[:6]}", is_active=True, created_by=creator
        )
        db.add_all([inactive, active])
        db.commit()
        inactive_id, active_id, active_name = inactive.id, active.id, active.name
    refused = propose("request_review", review_args(committed, reviewer_group_id=str(inactive_id)))
    assert refused.status_code == 422
    shown = propose("request_review", review_args(committed, reviewer_group_id=str(active_id)))
    assert shown.status_code == 201, shown.text
    assert shown.json()["preview"]["review"]["reviewers"] == active_name
    # A group without independent eligible reviewers fails at confirmation and writes nothing.
    failed = confirm(shown.json()["id"])
    assert failed.json()["status"] == "FAILED"
    assert "independent eligible reviewers" in failed.json()["error"]["message"]
    assert approvals_for(committed["revision_id"]) == []
