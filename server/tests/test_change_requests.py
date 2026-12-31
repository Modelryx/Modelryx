"""Change requests: drafts, approval stages, access, notifications, change orders and impact."""

import uuid

import pytest
from auth_helpers import AUTH
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import (
    ApplicationSetting,
    ChangeRequest,
    ChangeRequestStage,
    GroupMember,
    GroupRole,
    Item,
    ItemProject,
    NotificationDelivery,
    NotificationWebhook,
    Project,
    ProjectMember,
    Revision,
    User,
    UserGroup,
    UserNotification,
)
from modelryx.services.change_request_impact import write_summary
from modelryx.services.change_requests import STAGES_KEY
from modelryx.services.notification_delivery import _may_still_get, notification_link
from sqlalchemy import delete, select
from test_change_impact import _rich_impact
from test_engineering_changes import ready_copy
from test_revision_approval_workflow import client, ready_item, role_identity

BASE = "/api/v1/change-requests"
STAGES = "/api/v1/admin/change-request-stages"


@pytest.fixture(autouse=True)
def default_stages():
    yield
    with SessionLocal() as db:
        db.execute(delete(ApplicationSetting).where(ApplicationSetting.key == STAGES_KEY))
        db.commit()


@pytest.fixture
def reviewer():
    return role_identity("reviewer")


@pytest.fixture
def reader():
    return role_identity("reader")


def group_with(*user_ids) -> str:
    with SessionLocal() as db:
        owner = db.scalar(select(User.id).where(User.external_subject == "local-development-user"))
        group = UserGroup(name=f"CR group {uuid.uuid4().hex[:10]}", created_by=owner)
        db.add(group)
        db.flush()
        db.add(GroupRole(group_id=group.id, role="reviewer"))
        db.flush()
        for user_id in user_ids:
            db.add(GroupMember(group_id=group.id, user_id=user_id, role="reviewer"))
        db.commit()
        return str(group.id)


def set_stages(*stages):
    response = client.put(
        STAGES,
        headers=AUTH,
        json={
            "stages": [
                {"name": name, "group_id": group, "required_approvals": count}
                for name, group, count in stages
            ]
        },
    )
    assert response.status_code == 200, response.text


def draft(headers, *items, **values):
    body = {
        "title": "Thicker bracket",
        "reason": "It bends under load",
        "proposed_change": "Make it 6 mm thick",
        "priority": "HIGH",
        "items": [{"item_id": item["item_id"], "note": "Main part"} for item in items],
        **values,
    }
    response = client.post(BASE, headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def act(record, action, headers, body=None, status=200):
    response = client.post(f"{BASE}/{record['id']}/{action}", headers=headers, json=body)
    assert response.status_code == status, response.text
    return response.json()


def decide(record, headers, decision="APPROVED", status=200):
    return act(
        record,
        "decision",
        headers,
        {
            "stage_id": next(
                (stage["id"] for stage in record["stages"] if stage["status"] == "PENDING"),
                str(uuid.uuid4()),
            ),
            "decision": decision,
            "note": "Looked at the impact",
        },
        status,
    )


def notices(user_id):
    with SessionLocal() as db:
        return [
            row.kind
            for row in db.scalars(
                select(UserNotification)
                .where(
                    UserNotification.user_id == user_id,
                    UserNotification.entity_type == "change_request",
                )
                .order_by(UserNotification.created_at)
            )
        ]


def ids(headers, **params):
    response = client.get(BASE, headers=headers, params={"limit": 100, **params})
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()["requests"]}


def test_stages_run_one_after_another_and_tell_their_people(reader):
    first, first_id = role_identity("reviewer")
    second, second_id = role_identity("reviewer")
    third, third_id = role_identity("reviewer")
    set_stages(
        ("Engineering", group_with(first_id), 1),
        ("Manufacturing", group_with(second_id, third_id), 2),
    )
    reader_auth, reader_id = reader
    record = draft(reader_auth, ready_item())
    assert record["number"].startswith("CR-")
    assert [stage["reviewers"] for stage in record["planned_stages"]] == [
        ["Approval Reviewer"],
        ["Approval Reviewer", "Approval Reviewer"],
    ]
    # Nobody else sees a draft that was never submitted.
    assert client.get(f"{BASE}/{record['id']}", headers=first).status_code == 404
    assert record["id"] not in ids(first)

    record = act(record, "submit", reader_auth)
    assert [stage["status"] for stage in record["stages"]] == ["PENDING", "WAITING"]
    assert record["id"] in ids(first, view="to_decide")
    assert record["id"] not in ids(second, view="to_decide")
    assert notices(first_id) == ["CHANGE_REQUEST_TO_DECIDE"]
    assert notices(second_id) == []
    decide(record, reader_auth, status=403)
    decide(record, second, status=403)

    waiting = record
    record = decide(record, first)
    assert [stage["status"] for stage in record["stages"]] == ["APPROVED", "PENDING"]
    assert notices(reader_id) == ["CHANGE_REQUEST_STAGE_APPROVED"]
    assert notices(second_id) == ["CHANGE_REQUEST_TO_DECIDE"]
    # A page that was opened before cannot decide on the stage that is open now.
    decide(waiting, second, status=409)

    record = decide(record, second)
    assert record["status"] == "IN_REVIEW"
    assert record["stages"][1]["waiting_for"] == ["Approval Reviewer"]
    decide(record, second, status=403)
    record = decide(record, third)
    assert record["status"] == "APPROVED"
    assert notices(reader_id)[-1] == "CHANGE_REQUEST_APPROVED"
    # A reader can ask for a change, but does not do the work.
    assert record["can_make_order"] is True
    act(record, "change-order", reader_auth, status=403)


def test_a_rejected_request_is_changed_and_goes_through_every_stage_again(reader, reviewer):
    reviewer_auth, reviewer_id = reviewer
    group = group_with(reviewer_id)
    set_stages(("One", group, 1), ("Two", group, 1))
    item = ready_item()
    record = act(draft(reader[0], item), "submit", reader[0])
    record = decide(decide(record, reviewer_auth), reviewer_auth, "REJECTED")
    assert record["status"] == "REJECTED"
    assert [stage["status"] for stage in record["stages"]] == ["APPROVED", "REJECTED"]
    assert notices(reader[1])[-1] == "CHANGE_REQUEST_REJECTED"
    act(record, "return-to-draft", reviewer_auth, status=403)

    record = act(record, "return-to-draft", reader[0])
    update = client.put(
        f"{BASE}/{record['id']}",
        headers=reader[0],
        json={
            "title": "Bracket with a rib",
            "reason": "It bends",
            "proposed_change": "Add a rib",
            "items": [{"item_id": item["item_id"]}],
        },
    )
    assert update.status_code == 200, update.text
    # It was submitted once, so it is kept.
    assert client.delete(f"{BASE}/{record['id']}", headers=reader[0]).status_code == 409
    record = act(record, "submit", reader[0])
    assert record["round"] == 2
    assert [stage["status"] for stage in record["stages"]] == ["PENDING", "WAITING"]
    assert [stage["status"] for stage in record["earlier_stages"]] == ["APPROVED", "REJECTED"]
    record = act(record, "cancel", reader[0])
    assert record["status"] == "CANCELLED"
    assert {stage["status"] for stage in record["stages"]} == {"WITHDRAWN"}


def test_only_the_author_changes_or_deletes_a_draft(reader, reviewer):
    record = draft(reader[0], ready_item())
    for headers, status in ((reviewer[0], 404), (reader[0], 204)):
        response = client.delete(f"{BASE}/{record['id']}", headers=headers)
        assert response.status_code == status


def test_a_stage_without_enough_reviewers_blocks_the_submission(reader, reviewer):
    set_stages(("Quality", group_with(reviewer[1]), 2))
    record = draft(reader[0], ready_item())
    answer = act(record, "submit", reader[0], status=409)
    assert "Quality needs 2 reviewers" in answer["detail"]
    # The requester does not count for their own request.
    own = draft(reviewer[0], ready_item())
    set_stages(("Quality", group_with(reviewer[1]), 1))
    act(own, "submit", reviewer[0], status=409)


def test_requests_about_items_of_a_project_are_hidden_from_others(reviewer):
    member, member_id = role_identity("reviewer")
    item = ready_item()
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.external_subject == "local-development-user"))
        project = Project(key=f"C{uuid.uuid4().hex[:8].upper()}", name="CR", created_by=owner.id)
        db.add(project)
        db.flush()
        db.add(ItemProject(item_id=uuid.UUID(item["item_id"]), project_id=project.id))
        db.add(ProjectMember(project_id=project.id, user_id=member_id))
        db.commit()
    record = act(draft(AUTH, item), "submit", AUTH)
    assert "Approval Reviewer" in record["stages"][0]["waiting_for"]
    assert record["id"] in ids(member, view="to_decide")
    assert record["id"] not in ids(reviewer[0])
    for path in ("", "/impact"):
        assert client.get(f"{BASE}/{record['id']}{path}", headers=reviewer[0]).status_code == 404
    assert notices(reviewer[1]) == []
    refused = client.post(
        BASE,
        headers=reviewer[0],
        json={
            "title": "x",
            "reason": "x",
            "proposed_change": "x",
            "items": [{"item_id": item["item_id"]}],
        },
    )
    assert refused.status_code == 404


def test_an_approved_request_becomes_a_change_order(reader, reviewer):
    engineer, _ = role_identity("engineer")
    working, released = ready_item(), ready_item()
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(released["revision_id"])).lifecycle_state = "RELEASED"
        db.commit()
    record = act(draft(reader[0], working, released), "submit", reader[0])
    act(record, "change-order", engineer, status=409)
    record = decide(record, reviewer[0])
    made = act(record, "change-order", engineer, status=201)
    act(record, "change-order", engineer, status=409)

    order_url = f"/api/v1/engineering-changes/{made['id']}"
    order = client.get(order_url, headers=engineer).json()
    assert order["status"] == "DRAFT"
    assert order["priority"] == "HIGH"
    assert "Proposed change: Make it 6 mm thick" in order["reason"]
    assert [row["item_id"] for row in order["revisions"]] == [working["item_id"]]
    assert order["revisions"][0]["impact"] == "Main part"
    assert order["change_request"]["number"] == record["number"]
    assert [row["item_id"] for row in order["change_request"]["items_left_out"]] == [
        released["item_id"]
    ]
    shown = client.get(f"{BASE}/{record['id']}", headers=reader[0]).json()
    assert shown["change_order"] is None  # Readers do not see change orders.
    assert shown["can_cancel"] is False
    # After the order is cancelled, another one can be made.
    assert client.post(order_url + "/cancel", headers=engineer).status_code == 200
    again = act(record, "change-order", engineer, status=201)
    assert again["id"] != made["id"]


def test_an_item_in_a_request_cannot_be_purged(reader):
    item = ready_item()
    draft(reader[0], item)
    with SessionLocal() as db:
        number = db.get(Item, uuid.UUID(item["item_id"])).part_number
    response = client.post(
        f"/api/v1/admin/items/{item['item_id']}/purge",
        headers=AUTH,
        json={"item_number": number, "cascade_item_numbers": []},
    )
    assert response.status_code == 409
    assert "change request" in response.json()["detail"]


def test_a_group_of_a_stage_cannot_be_deleted():
    group = group_with()
    set_stages(("One", group, 1))
    response = client.delete(f"/api/v1/admin/groups/{group}", headers=AUTH)
    assert response.status_code == 409
    assert "change requests" in response.json()["detail"]


def test_stage_settings_are_checked(reader):
    stage = {"name": "One"}
    assert client.get(STAGES, headers=reader[0]).status_code == 403
    assert client.get(STAGES, headers=AUTH).json()["is_default"] is True
    for stages in ([], [stage] * 2, [stage | {"group_id": str(uuid.uuid4())}]):
        response = client.put(STAGES, headers=AUTH, json={"stages": stages})
        assert response.status_code == 422, stages


def test_list_filters(reader):
    item = ready_item()
    record = draft(reader[0], item, title="100% special_case")
    assert ids(reader[0], view="mine") == {record["id"]}
    assert ids(reader[0], q=record["number"].lower()) == {record["id"]}
    assert ids(reader[0], q="0% special_") == {record["id"]}
    assert ids(reader[0], item_id=item["item_id"], status="DRAFT") == {record["id"]}
    assert ids(reader[0], view="mine", status="APPROVED") == set()
    assert ids(reader[0], q="99999999999999") == set()


def test_webhooks_and_the_email_link(reader, reviewer, monkeypatch):
    monkeypatch.setattr(get_settings(), "web_url", "https://cad.example.com")
    with SessionLocal() as db:
        owner = db.scalar(select(User.id).where(User.external_subject == "local-development-user"))
        webhook = NotificationWebhook(
            name="ERP",
            url="https://erp.example.com",
            secret="s",
            events_json=["change_request.submitted", "change_request.decided"],
            created_by=owner,
        )
        db.add(webhook)
        db.commit()
        webhook_id = webhook.id
    try:
        record = act(draft(reader[0], ready_item()), "submit", reader[0])
        with SessionLocal() as db:
            notice = db.scalar(
                select(UserNotification).where(UserNotification.user_id == reviewer[1])
            )
            assert notification_link(notice) == (
                f"https://cad.example.com/change-requests/{record['id']}"
            )
            person = db.get(User, reviewer[1])
            person.email = "reviewer@example.com"
            assert _may_still_get(db, person, notice) is True
            stage = db.scalar(
                select(ChangeRequestStage).where(
                    ChangeRequestStage.request_id == uuid.UUID(record["id"])
                )
            )
            stage.status = "APPROVED"
            db.flush()
            assert _may_still_get(db, person, notice) is False
            db.rollback()
        decide(record, reviewer[0])
        with SessionLocal() as db:
            calls = [
                row.payload_json
                for row in db.scalars(
                    select(NotificationDelivery)
                    .where(NotificationDelivery.webhook_id == webhook_id)
                    .order_by(NotificationDelivery.created_at)
                )
            ]
        assert [call["event"] for call in calls] == [
            "change_request.submitted",
            "change_request.decided",
        ]
        assert calls[1]["title"].startswith("Change request approved: CR-")
        assert calls[1]["url"].endswith(f"/change-requests/{record['id']}")
        assert calls[1]["data"]["decision"] == "APPROVED"
    finally:
        with SessionLocal() as db:
            db.delete(db.get(NotificationWebhook, webhook_id))
            db.commit()


# --- impact ---------------------------------------------------------------------------


class Model:
    """Stands in for the AI provider, and sees that no transaction waits for it."""

    chat_enabled = True

    def __init__(self, answer):
        self.answer = answer
        self.payload = None

    def structured_chat(self, *, payload, **_):
        self.payload = payload
        return self.answer(payload["facts"])


def test_impact_lists_what_is_affected_and_keeps_a_summary(monkeypatch, reader, reviewer):
    rich = _rich_impact()
    item = {"item_id": rich["component_id"]}
    record = act(draft(reader[0], item), "submit", reader[0])
    other = act(draft(AUTH, item, title="Paint it blue"), "submit", AUTH)

    impact = client.get(f"{BASE}/{record['id']}/impact", headers=AUTH).json()
    assert impact["summary"] is None
    states = {row["released"] for row in impact["assemblies"]}
    assert states == {True, False}
    assert impact["changes"] and impact["checkouts"] and impact["approvals"]
    assert [row["number"] for row in impact["requests"]] == [other["number"]]
    # A reader does not see change orders, also not here.
    seen = client.get(f"{BASE}/{record['id']}/impact", headers=reader[0]).json()
    assert seen["changes"] == []
    assert seen["assemblies"] == impact["assemblies"]

    def answer(facts):
        order = next(key for key, text in facts.items() if text.startswith("Open change order"))
        return {
            "overview": [{"text": "The request asks for 6 mm.", "facts": ["T1"]}],
            "effects": [{"text": "An open change order has the same item.", "facts": [order]}],
            "checks": [],
        }

    model = Model(answer)
    monkeypatch.setattr("modelryx.api.change_requests.AiGateway", lambda settings: model)
    summary = act(record, "impact-summary", AUTH)
    assert summary["effects"][0]["facts"][0].startswith("Open change order ECO-")
    assert summary["outdated"] is False
    # It was written from a change order, which the reader cannot open.
    hidden = client.get(f"{BASE}/{record['id']}/impact", headers=reader[0]).json()
    assert hidden["summary"] is None
    assert hidden["summary_hidden"] is True
    # Something else is affected now.
    act(other, "cancel", AUTH)
    later = client.get(f"{BASE}/{record['id']}/impact", headers=AUTH).json()
    assert later["summary"]["outdated"] is True


def test_statements_that_the_facts_do_not_back_are_left_out():
    def answer(_):
        return {
            "overview": [{"text": "PF-1 gets 6 mm thick [T1].", "facts": ["T1"]}],
            "effects": [
                {"text": "PF-9 is affected.", "facts": ["T2"]},
                {"text": "There are 7 assemblies.", "facts": ["T2"]},
                {"text": "Nothing backs this.", "facts": ["T8"]},
                {"text": "Released assembly PF-2 uses 4 of them.", "facts": ["T2"]},
            ],
            "checks": [],
        }

    facts = [
        "The request is about PF-1 Bracket, revision A (released).",
        "Released assembly PF-2 Pump, revision B, uses PF-1 quantity 4, directly.",
    ]
    summary = write_summary(Model(answer), {"proposed_change": "Make it 6 mm thick"}, facts)
    assert [row["text"] for row in summary["overview"]] == ["PF-1 gets 6 mm thick."]
    assert [row["text"] for row in summary["effects"]] == ["Released assembly PF-2 uses 4 of them."]
    assert summary["left_out"] == 3


def test_a_summary_needs_a_model_and_an_unchanged_request(monkeypatch, reader):
    record = draft(reader[0], ready_item())
    act(record, "impact-summary", reader[0], status=503)

    def edit(_):
        with SessionLocal() as db:
            db.get(ChangeRequest, uuid.UUID(record["id"])).title = "Something else"
            db.commit()
        return {"overview": [{"text": "It bends.", "facts": ["T1"]}], "effects": [], "checks": []}

    monkeypatch.setattr("modelryx.api.change_requests.AiGateway", lambda settings: Model(edit))
    act(record, "impact-summary", reader[0], status=409)


def test_the_newest_revision_is_used_only_without_a_released_one(reader):
    item = ready_item()
    with SessionLocal() as db:
        db.get(Revision, uuid.UUID(item["revision_id"])).lifecycle_state = "RELEASED"
        db.commit()
    copy = ready_copy(item)
    record = draft(reader[0], item)
    assert record["items"][0]["revision_id"] == item["revision_id"]
    chosen = draft(
        reader[0], items=[{"item_id": item["item_id"], "revision_id": copy["revision_id"]}]
    )
    assert chosen["items"][0]["revision_id"] == copy["revision_id"]
