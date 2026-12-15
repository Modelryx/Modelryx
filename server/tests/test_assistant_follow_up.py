"""AI-06: follow-up questions build on the previous turn of the same conversation.

Measured on the ``follow_up`` cases of the assistant evaluation set, before (follow-ups off with
``ai_assistant_follow_up_turns=0``, which is how main behaves) and after, with the deterministic
assistant and with the scripted oracle model from ``test_ai_tool_coverage``.
"""

import io
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant import follow_up
from modelryx.assistant.evaluation import (
    EVAL_SUBJECT,
    load_eval_set,
    run_assistant_evaluation,
    seed_dataset,
)
from modelryx.assistant.follow_up import STATE_KEY, looks_like_follow_up
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AiMessage
from modelryx.services.ai_evaluation import ProviderSpec, provider_settings
from test_ai_tool_coverage import oracle_for

EVAL_SET = Path(__file__).parent / "ai_eval" / "assistant_eval_v1.json"
USAGE = {"input_tokens": 100, "output_tokens": 20}


@pytest.fixture(scope="module")
def eval_set():
    data = load_eval_set(EVAL_SET)
    with SessionLocal() as db:
        seed_dataset(db, data["dataset"])
    return data


@pytest.fixture(scope="module")
def ids(eval_set):
    with SessionLocal() as db:
        return seed_dataset(db, eval_set["dataset"])


def follow_up_cases(eval_set):
    return [case for case in eval_set["cases"] if case["category"] == "follow_up"]


def deterministic_settings(turns: int):
    return get_settings().model_copy(
        update={
            "ai_tool_calling_enabled": False,
            "ai_provider_limits_enabled": False,
            "ai_assistant_follow_up_turns": turns,
        }
    )


def oracle_settings(turns: int):
    settings = provider_settings(
        get_settings().model_copy(update={"ai_chat_allowed_origins": None}),
        ProviderSpec("anthropic", "scripted-oracle"),
        api_key="test-key",
    )
    return settings.model_copy(update={"ai_assistant_follow_up_turns": turns})


def evaluate(eval_set, settings, mode):
    return run_assistant_evaluation(
        {**eval_set, "cases": follow_up_cases(eval_set)},
        settings,
        mode=mode,
        label=mode,
        session_factory=SessionLocal,
        include_search=False,
    )


def failures(report):
    return [(case["id"], case["failures"]) for case in report["cases"] if not case["passed"]]


def test_eval_set_has_follow_up_cases_with_setup(eval_set):
    cases = follow_up_cases(eval_set)
    assert len(cases) == 8
    assert all(case["setup"] for case in cases)
    revisions = {
        item["part_number"]: item.get("previous_revisions", [])
        for item in eval_set["dataset"]["items"]
    }
    assert [row["revision_code"] for row in revisions["WRN-1001"]] == ["A"]


def test_deterministic_follow_ups_before_and_after(eval_set):
    before = evaluate(eval_set, deterministic_settings(0), "deterministic")
    after = evaluate(eval_set, deterministic_settings(5), "deterministic")
    assert before["metrics"]["pass_rate"] == 0.0
    assert after["metrics"]["pass_rate"] == 1.0, failures(after)
    assert after["metrics"]["forbidden_fact_count"] == 0


def test_oracle_model_follow_ups_before_and_after(monkeypatch, eval_set):
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        oracle_for(follow_up_cases(eval_set)),
    )
    before = evaluate(eval_set, oracle_settings(0), "provider")
    after = evaluate(eval_set, oracle_settings(5), "provider")
    assert before["metrics"]["pass_rate"] == 0.0
    assert after["metrics"]["pass_rate"] == 1.0, failures(after)
    assert after["metrics"]["tool_selection_accuracy"] == 1.0


# --------------------------------------------------------------------------- API behaviour


@pytest.fixture
def ask(monkeypatch, ids):
    settings = deterministic_settings(5)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    client = TestClient(app)
    principal = Principal(subject=EVAL_SUBJECT, display_name="Evaluation", roles=("administrator",))
    headers = {"Authorization": "Bearer " + create_access_token(principal, settings)}

    def send(message, conversation_id=None, item=None):
        context = {"workspace": {"page": "library"}}
        if item:
            item_id, revision_id = ids[item]
            context["item"] = {"item_id": str(item_id), "revision_id": str(revision_id)}
        response = client.post(
            "/api/v1/ai/assistant/messages",
            headers=headers,
            json={
                "message": message,
                "context": context,
                **({"conversation_id": conversation_id} if conversation_id else {}),
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    return send


def test_revision_follow_up_is_disclosed_and_chains(ask):
    first = ask("What material is this part made of?", item="WRN-1001")
    assert "stainless steel" in first["answer"] and first["follow_up"] is None
    second = ask("What about rev A?", first["conversation_id"], item="WRN-1001")
    assert "carbon steel" in second["answer"]
    assert "revision A" in second["follow_up"]
    # The re-run question is remembered, so the next follow-up builds on it too.
    third = ask("and rev B?", first["conversation_id"], item="WRN-1001")
    assert "stainless steel" in third["answer"]


def test_unknown_revision_lists_only_readable_revisions(ask):
    first = ask("What material is this part made of?", item="WRN-1002")
    answer = ask("What about rev C?", first["conversation_id"], item="WRN-1002")
    assert answer["intent"] == "GUIDANCE"
    assert "WRN-1002 has no revision C that you can read. Readable revisions: A." in (
        answer["answer"]
    )
    # A guidance answer leaves the earlier turn in place to build on.
    retry = ask("What about rev A?", first["conversation_id"], item="WRN-1002")
    assert "brass" in retry["answer"]


def test_changed_workspace_drops_the_inherited_subject(ask):
    first = ask("What material is this part made of?", item="WRN-1001")
    answer = ask("What about rev A?", first["conversation_id"], item="WRN-1002")
    assert answer["follow_up"] is None
    assert "carbon steel" not in answer["answer"]


def test_new_conversation_and_change_requests_are_not_follow_ups(ask):
    assert ask("Now only the released ones")["follow_up"] is None
    first = ask("What material is WRN-1002 made of?")
    answer = ask("and delete it", first["conversation_id"])
    assert answer["follow_up"] is None
    assert answer["intent"] == "GUIDANCE"


def test_withheld_turns_are_not_built_on(ask, monkeypatch):
    first = ask("Find Wren valve parts")
    monkeypatch.setattr(follow_up, "visible_message", lambda db, principal, message: False)
    answer = ask("Now only the released ones", first["conversation_id"])
    assert answer["follow_up"] is None
    assert "WRN-1001" not in answer["answer"]


def test_turn_state_holds_requests_and_ids_not_answer_text(ask):
    first = ask("Find Wren valve parts")
    second = ask("Now only the released ones", first["conversation_id"])
    with SessionLocal() as db:
        stored = db.get(AiMessage, uuid.UUID(second["message_id"])).response_json
    state = stored[STATE_KEY]
    assert set(state) <= {
        "intent", "question", "context", "search_request", "subject", "tools", "evidence"
    }
    assert state["search_request"]["filters"]["lifecycle"] == "RELEASED"
    assert state["search_request"]["text"]["terms"] == ["wren", "valve"]
    assert {row["item_number"] for row in state["evidence"]} == {"WRN-1001", "WRN-1002"}
    assert second["answer"] not in json.dumps(state)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Now only the released ones", True),
        ("What about rev B?", True),
        ("Where is it used?", True),
        ("Only steel", True),
        ("Which assemblies use KST-1001?", False),
        ("Find Wren valve parts", False),
        (
            "Now show me every released bracket in the Kestrel family that is heavier "
            "than two kilograms",
            False,
        ),
    ],
)
def test_follow_up_detection(message, expected):
    assert looks_like_follow_up(message) is expected


def test_model_gets_previous_turns_as_validated_requests_only(monkeypatch, ids):
    """A follow-up the server cannot resolve itself goes to the model with previous_turns."""
    prompts = []

    def model(request, timeout):
        payload = json.loads(request.data)
        prompt = json.loads(payload["messages"][0]["content"])
        if "claims" in prompt:
            # The claim verifier (L1) checks the answer; it gets no previous turns.
            assert "previous_turns" not in prompt
            verdicts = [
                {"claim": c["id"], "verdict": "supported", "reason": ""} for c in prompt["claims"]
            ]
            call = {
                "type": "tool_use",
                "id": "v",
                "name": payload["tools"][0]["name"],
                "input": {"verdicts": verdicts},
            }
            body = {"stop_reason": "tool_use", "content": [call]}
            return io.BytesIO(json.dumps({"usage": USAGE, **body}).encode())
        prompts.append(prompt)
        if len(payload["messages"]) == 1:
            call = {
                "type": "tool_use",
                "id": f"c{len(prompts)}",
                "name": "search_items",
                "input": {"request": {"text": {"terms": ["wren"]}, "limit": 20}},
            }
            body = {"stop_reason": "tool_use", "content": [call]}
        else:
            body = {
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Wren parts are listed [T1]."}],
            }
        return io.BytesIO(json.dumps({"usage": USAGE, **body}).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", model)
    settings = oracle_settings(5)
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    client = TestClient(app)
    principal = Principal(subject=EVAL_SUBJECT, display_name="Evaluation", roles=("administrator",))
    headers = {"Authorization": "Bearer " + create_access_token(principal, settings)}

    def send(message, conversation=None):
        response = client.post(
            "/api/v1/ai/assistant/messages",
            headers=headers,
            json={"message": message, "context": {}, **(conversation or {})},
        )
        assert response.status_code == 201, response.text
        return response.json()

    first = send("Find Wren valve parts")
    assert "previous_turns" not in prompts[0]
    second = send(
        "Which of those is the lightest?", {"conversation_id": first["conversation_id"]}
    )
    assert second["intent"] == "TOOL_ASSISTED" and second["follow_up"] is None
    [turn] = prompts[-1]["previous_turns"]
    assert turn["search_request"]["text"]["terms"] == ["wren"]
    assert turn["tools"][0]["name"] == "search_items"
    assert {row["item_number"] for row in turn["evidence"]} >= {"WRN-1001", "WRN-1002"}
    assert all("item_id" in row for row in turn["evidence"])
    # Neither earlier question nor answer text is sent back to the provider.
    assert "question" not in turn
    assert "Find Wren valve parts" not in json.dumps(turn)
    assert first["answer"] not in json.dumps(turn)
