"""AI-02: the revision assistant answers every question instead of returning an error."""

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.models import AssistantContext, AssistantMessageRequest
from modelryx.assistant.service import UnsupportedQuestion, classify_intent
from modelryx.assistant.suggestions import CATALOG, guidance_answer, suggest_phrasings
from modelryx.core.auth import Principal
from modelryx.core.db import SessionLocal
from modelryx.models import AiMessage, AiToolExecution
from modelryx.services.ai_tool_protocol import ToolTurn
from sqlalchemy import select
from test_ai_tools import adapter, call, config, registry
from test_assistant_phase31a import _assembly_item, _assistant_item

client = TestClient(app)

ITEM = {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}
PART_CONTEXT = AssistantContext.model_validate({"item": ITEM})
ASSEMBLY_CONTEXT = AssistantContext.model_validate({"item": ITEM, "assembly": ITEM})
SELECTED_CONTEXT = AssistantContext.model_validate(
    {"item": ITEM, "assembly": {**ITEM, "selected_occurrence_id": str(uuid.uuid4())}}
)
WORKSPACE_CONTEXT = AssistantContext.model_validate({"workspace": {"page": "ai"}})


def _context_for(needs: str) -> AssistantContext:
    return {
        "none": WORKSPACE_CONTEXT,
        "any": WORKSPACE_CONTEXT,
        "item": PART_CONTEXT,
        "part": PART_CONTEXT,
        "assembly": ASSEMBLY_CONTEXT,
        "selection": SELECTED_CONTEXT,
    }[needs]


@pytest.mark.parametrize("phrasing", CATALOG, ids=lambda row: row.text)
def test_every_suggested_phrasing_is_routed_by_the_deterministic_assistant(phrasing):
    # A clicked suggestion must never land back on guidance.
    classify_intent(phrasing.text, _context_for(phrasing.needs))


@pytest.mark.parametrize(
    "context, allowed",
    [
        (WORKSPACE_CONTEXT, {"none", "any"}),
        (PART_CONTEXT, {"any", "item", "part"}),
        (ASSEMBLY_CONTEXT, {"any", "item", "assembly"}),
        (SELECTED_CONTEXT, {"any", "item", "assembly", "selection"}),
    ],
)
def test_suggestions_only_offer_phrasings_that_fit_the_context(context, allowed):
    needs = {row.text: row.needs for row in CATALOG}
    for question in ("", "Delete this part", "parent assemblies", "weight of the bolts"):
        suggestions = suggest_phrasings(question, context)
        assert 1 <= len(suggestions) <= 4
        assert len(set(suggestions)) == len(suggestions)
        assert {needs[text] for text in suggestions} <= allowed


@pytest.mark.parametrize(
    "question, context, expected",
    [
        ("What are the parent assemblies of this?", PART_CONTEXT, "assemblies use this revision"),
        ("Give me the parts list", ASSEMBLY_CONTEXT, "What components are in this assembly?"),
        ("Any errors when processing?", PART_CONTEXT, "Check the latest validation result"),
        ("Is there a substitute for it?", PART_CONTEXT, "Find similar parts"),
        ("Older versions please", PART_CONTEXT, "Show revision history"),
        ("Anything tapped?", WORKSPACE_CONTEXT, "Find parts with threads"),
    ],
)
def test_suggestions_rank_phrasings_close_to_the_question(question, context, expected):
    with pytest.raises(UnsupportedQuestion):
        classify_intent(question, context)
    first = suggest_phrasings(question, context)[0]
    assert expected in first


def test_guidance_answer_explains_read_only_and_context_limits():
    assert guidance_answer("Please delete this part").startswith("I can't make changes.")
    assert guidance_answer("Rename it to bracket").startswith("I can't make changes.")
    assert guidance_answer("How hot does it get?").startswith("I can't answer that question")
    assert guidance_answer("x", "Current item is not an assembly").startswith(
        "Current item is not an assembly. Try"
    )


@pytest.mark.parametrize("question", ["How hot does it get in use?", "Delete this part"])
def test_unsupported_question_uses_the_tool_loop_when_ai_tools_are_on(monkeypatch, question):
    import modelryx.api.assistant as api

    db = Mock()
    db.scalars.return_value = []
    saved = []

    def add(row):
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        saved.append(row)

    db.add.side_effect = add
    model = adapter(ToolTurn("", [call()]), ToolTurn("Done. [T1]"))
    monkeypatch.setattr(
        api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True, chat_adapter=model)
    )
    monkeypatch.setattr(api, "EngineeringToolRegistry", lambda *args: registry())
    monkeypatch.setattr(api, "user_for_principal", lambda *args: SimpleNamespace(id=uuid.uuid4()))
    monkeypatch.setattr(api, "record_audit", Mock())
    response = api.create_assistant_message(
        AssistantMessageRequest(message=question, context=AssistantContext()),
        SimpleNamespace(state=SimpleNamespace(request_id="trace")),
        db,
        Principal("reader", "Reader", ("reader",)),
        config(ai_tool_calling_enabled=True),
    )
    assert response.intent == "TOOL_ASSISTED"
    assert response.suggestions == []


def _ask(message: str, context: dict):
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": message, "context": context},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_unsupported_question_is_answered_with_suggestions_and_stored():
    item_id, revision_id = _assistant_item()
    context = {"item": {"item_id": item_id, "revision_id": revision_id}}
    body = _ask("What are the parent assemblies of this?", context)
    assert body["intent"] == "GUIDANCE"
    assert body["answer"].startswith("I can't answer that question yet")
    assert "assemblies use this revision" in body["suggestions"][0]
    with SessionLocal() as db:
        message = db.get(AiMessage, uuid.UUID(body["message_id"]))
        assert message.response_json["suggestions"] == body["suggestions"]
        execution = db.scalar(
            select(AiToolExecution).where(AiToolExecution.message_id == message.id)
        )
        assert execution.tool_name == "suggest_questions"
        assert execution.result_summary_json["suggestions"] == body["suggestions"]

    # The first suggestion is answered by the deterministic assistant.
    follow_up = _ask(body["suggestions"][0], context)
    assert follow_up["intent"] == "WHERE_USED" and follow_up["suggestions"] == []


@pytest.mark.parametrize(
    "message, part_context, reason",
    [
        ("Highlight all bearings", True, "This revision has no 3D preview."),
        ("Highlight modified components", True, "Current item is not an assembly."),
        ("What is selected?", True, "Current item is not an assembly."),
        ("Which assemblies use bolts?", False, "Name the exact part number"),
        ("Summarize this item", False, "Open a part or assembly revision"),
    ],
)
def test_questions_that_do_not_fit_the_context_get_guidance(message, part_context, reason):
    item_id, revision_id = _assistant_item()
    context = (
        {"item": {"item_id": item_id, "revision_id": revision_id}}
        if part_context
        else {"workspace": {"page": "ai"}}
    )
    body = _ask(message, context)
    assert body["intent"] == "GUIDANCE"
    assert body["answer"].startswith(reason)
    assert body["suggestions"]


def test_isolate_without_component_names_gets_guidance():
    assembly_id, assembly_revision_id, *_ = _assembly_item()
    pointer = {"item_id": assembly_id, "revision_id": assembly_revision_id}
    body = _ask("Isolate", {"item": pointer, "assembly": pointer})
    assert body["intent"] == "GUIDANCE"
    assert body["answer"].startswith("Name the components to show")
    assert "Isolate all bearings" in body["suggestions"]


def test_unknown_item_is_still_not_found():
    body = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": "Summarize this item",
            "context": {"item": {"item_id": str(uuid.uuid4())}},
        },
    )
    assert body.status_code == 404
