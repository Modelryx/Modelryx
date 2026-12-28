"""L4: Ask Modelryx prepares controlled actions that the user confirms or cancels."""

import uuid

import pytest
from auth_helpers import AUTH
from modelryx.api.main import app
from modelryx.assistant.suggestions import is_action_request
from modelryx.assistant.tools import PROPOSAL_TOOLS, EngineeringToolRegistry
from modelryx.core.auth import Principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AIActionProposal, Item, RevisionApprovalRequest
from modelryx.services.ai import AiGateway
from modelryx.services.ai_tool_protocol import ToolCall, ToolTurn
from sqlalchemy import select
from test_revision_approval_workflow import client, ready_item, role_auth


class FakeAdapter:
    """Plays a scripted model: each turn is a list of tool calls or a final text."""

    enabled = True
    availability = "available"

    def __init__(self, turns):
        self.turns = list(turns)
        self.systems = []
        self.tools = []

    def initial_tool_messages(self, user):
        return [{"role": "user", "content": user}]

    def tool_turn(self, *, system, messages, tools, require_tool, timeout, on_text=None):
        self.systems.append(system)
        self.tools.append({tool.name for tool in tools})
        step = self.turns.pop(0)
        if isinstance(step, str):
            return ToolTurn(step)
        return ToolTurn(
            "", [ToolCall(id=f"c{len(self.turns)}", name=n, arguments=a) for n, a in step]
        )

    def tool_result_messages(self, turn, outputs):
        return [{"role": "tool", "content": "result"}]

    def complete(self, **kwargs):  # claim verifier
        return '{"claims": []}'


@pytest.fixture
def model(monkeypatch):
    holder = {}

    def install(*turns, **overrides):
        adapter = FakeAdapter(turns)
        holder["adapter"] = adapter
        monkeypatch.setattr("modelryx.services.ai.create_chat_adapter", lambda settings: adapter)
        monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: True))
        base = get_settings().model_copy(update={"ai_claim_verifier_enabled": False, **overrides})
        app.dependency_overrides[get_settings] = lambda: base
        return adapter

    yield install
    app.dependency_overrides.pop(get_settings, None)


def ask(message, headers=AUTH, context=None):
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=headers,
        json={"message": message, "context": context or {}},
    )
    assert response.status_code == 201, response.text
    return response.json()


def category(item_id):
    with SessionLocal() as db:
        return db.get(Item, uuid.UUID(item_id)).category


def test_assistant_prepares_an_item_update_and_the_user_confirms_it(model):
    committed = ready_item()
    item_id = committed["item_id"]
    adapter = model(
        [("propose_item_update", {"item_id": item_id, "category": "Brackets"})],
        "The category change to Brackets is prepared; press Confirm to apply it [T1].",
    )
    body = ask(
        "Set the category of this part to Brackets",
        context={"item": {"item_id": item_id, "revision_id": committed["revision_id"]}},
    )
    assert body["intent"] == "TOOL_ASSISTED"
    assert "propose_item_update" in adapter.tools[0]
    assert "never say the change was made" in adapter.systems[0]
    [proposal] = body["proposals"]
    assert proposal["tool_name"] == "update_item_properties"
    assert proposal["status"] == "PENDING"
    assert proposal["evidence_id"] == "T1"
    assert proposal["preview"]["changes"]["category"]["after"] == "Brackets"
    # Preparing the proposal changed nothing.
    assert category(item_id) != "Brackets"
    confirmed = client.post(
        f"/api/v1/ai/actions/proposals/{proposal['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"chat-{proposal['id']}"},
    )
    assert confirmed.json()["status"] == "SUCCEEDED", confirmed.text
    assert category(item_id) == "Brackets"


def test_assistant_prepares_a_draft_change_request(model):
    committed = ready_item()
    model(
        [
            (
                "propose_change_request",
                {
                    "title": "Thicken web",
                    "reason": "Cracks reported",
                    "revisions": [
                        {
                            "item_id": committed["item_id"],
                            "revision_id": committed["revision_id"],
                            "impact": "Web 3 mm to 4 mm",
                        }
                    ],
                },
            )
        ],
        "A draft change request is prepared for your confirmation [T1].",
    )
    body = ask("Open a change request to thicken the web of this bracket")
    [proposal] = body["proposals"]
    assert proposal["tool_name"] == "create_change_request"
    assert proposal["preview"]["affected"][0]["impact"] == "Web 3 mm to 4 mm"
    with SessionLocal() as db:
        stored = db.get(AIActionProposal, uuid.UUID(proposal["id"]))
        assert stored.status == "PENDING"


def test_assistant_prepares_a_review_request(model):
    committed = ready_item()
    adapter = model(
        [
            (
                "propose_review_request",
                {
                    "item_id": committed["item_id"],
                    "revision_id": committed["revision_id"],
                    "comment": "Ready for release",
                },
            )
        ],
        "The review request is prepared; press Confirm to submit it [T1].",
    )
    pointer = {"item_id": committed["item_id"], "revision_id": committed["revision_id"]}
    body = ask("Submit this revision for review", context={"item": pointer})
    assert body["intent"] == "TOOL_ASSISTED"
    assert "propose_review_request" in adapter.tools[0]
    [proposal] = body["proposals"]
    assert proposal["tool_name"] == "request_review"
    assert proposal["preview"]["review"]["comment"] == "Ready for release"
    assert any(ref["revision_id"] == committed["revision_id"] for ref in body["references"])
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(RevisionApprovalRequest).where(
                    RevisionApprovalRequest.revision_id == uuid.UUID(committed["revision_id"])
                )
            )
            is None
        )
    confirmed = client.post(
        f"/api/v1/ai/actions/proposals/{proposal['id']}/confirm",
        headers=AUTH,
        json={"confirmed": True, "idempotency_key": f"chat-{proposal['id']}"},
    )
    assert confirmed.json()["status"] == "SUCCEEDED", confirmed.text


def test_an_unconfirmed_proposal_from_chat_is_never_applied(model):
    committed = ready_item()
    model(
        [("propose_item_update", {"item_id": committed["item_id"], "category": "Ignored"})],
        "Prepared [T1].",
    )
    proposal = ask("Change the category of this item to Ignored")["proposals"][0]
    cancelled = client.post(f"/api/v1/ai/actions/proposals/{proposal['id']}/cancel", headers=AUTH)
    assert cancelled.json()["status"] == "CANCELLED"
    assert category(committed["item_id"]) != "Ignored"


def test_readers_get_no_proposal_tools(model):
    committed = ready_item()
    adapter = model("I cannot change records; ask a designer.")
    ask("Set the category of KST-1 to Brackets", headers=role_auth("reader"))
    assert not PROPOSAL_TOOLS & adapter.tools[0]
    assert "propose_item_update" not in adapter.systems[0]
    assert committed  # the part exists; the reader still could not change it


def test_actions_can_be_turned_off(model):
    adapter = model("Ask Modelryx is read-only here.", ai_assistant_actions_enabled=False)
    ask("Rename this item to Bracket B")
    assert not PROPOSAL_TOOLS & adapter.tools[0]


def test_a_rejected_proposal_is_a_tool_error_not_evidence(model):
    adapter = model(
        [("propose_item_update", {"item_id": str(uuid.uuid4()), "category": "Nope"})],
        "I could not prepare that change.",
    )
    body = ask("Set the category of item 123 to Nope")
    assert body["proposals"] == []
    assert len(adapter.tools) == 2


def test_mcp_and_plain_registries_never_offer_proposal_tools():
    principal = Principal("s", "s", ("designer",))
    with SessionLocal() as db:
        plain = EngineeringToolRegistry(db, principal, get_settings())
        assert not PROPOSAL_TOOLS & set(plain.tools)
        offered = EngineeringToolRegistry(db, principal, get_settings())
        offered.enable_proposals("r")
        # The CAD tools also need controlled CAD editing (test_ai_cad_edit_action.py).
        assert PROPOSAL_TOOLS - {"propose_cad_edit", "propose_drawing"} <= set(offered.tools)
        reader = EngineeringToolRegistry(db, Principal("r", "r", ("reader",)), get_settings())
        reader.enable_proposals("r")
        assert not PROPOSAL_TOOLS & set(reader.tools)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Set the category of PRB-100 to Brackets", True),
        ("please fix the description of this part", True),
        ("Rename this item to Bracket B", True),
        ("Open a change request for the cracked web", True),
        ("Create an ECO to replace the bolt", True),
        ("What is the category of PRB-100?", False),
        ("Show the change history", False),
        ("Which change requests are open?", False),
        ("Submit this revision for review", True),
        ("Change the pad length to 12 mm", True),
        ("please make the hole diameter 12", True),
        ("Set the material to Steel", True),
        ("What is the pad length?", False),
        ("please send PRB-100 for approval", True),
        ("Request a review of this part", True),
        ("Who reviewed this revision?", False),
        ("Why was it sent for review?", False),
        ("Show the approval history", False),
    ],
)
def test_action_requests_are_recognized(message, expected):
    assert is_action_request(message) is expected
