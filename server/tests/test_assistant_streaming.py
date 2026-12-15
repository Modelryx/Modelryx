"""S8: Ask Modelryx answers stream as server-sent events while they are worked out."""

import io
import json
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import modelryx.api.assistant as api
import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.models import AssistantContext, AssistantMessageRequest
from modelryx.assistant.progress import CHECKING_SOURCES, READING_QUESTION, WRITING_ANSWER
from modelryx.assistant.tool_loop import run_tool_loop
from modelryx.core.auth import Principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AiMessage
from modelryx.services.ai_adapters import create_chat_adapter
from modelryx.services.ai_capacity import REQUEST_SCOPE, RequestScope
from modelryx.services.ai_tool_protocol import ToolCall, ToolTurn
from test_ai_tools import adapter, call, registry

client = TestClient(app)


def config(provider="openai", **kwargs):
    # These tests script every provider request; the claim verifier's extra request is
    # covered in tests/test_assistant_knowledge.py.
    kwargs.setdefault("ai_claim_verifier_enabled", False)
    return Settings(
        _env_file=None,
        ai_chat_provider=provider,
        ai_chat_model="test-model",
        ai_chat_api_key="key",
        ai_chat_base_url="https://test.invalid/v1",
        **kwargs,
    )


class Recorder:
    def __init__(self):
        self.events: list[tuple[str, str]] = []

    def status(self, message):
        self.events.append(("status", message))

    def text(self, delta):
        self.events.append(("delta", delta))

    def reset(self):
        self.events.append(("reset", ""))

    def of(self, kind):
        return [value for event, value in self.events if event == kind]


def sse(*events):
    """A provider stream body: (event name or "", JSON payload or raw string) pairs."""
    lines = []
    for event, data in events:
        if event:
            lines.append(f"event: {event}")
        lines.append(f"data: {data if isinstance(data, str) else json.dumps(data)}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


TOOL_TURN = {
    "openai": {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "search_items", "arguments": '{"query":"a"}'},
                        }
                    ]
                },
            }
        ]
    },
    "anthropic": {
        "stop_reason": "tool_use",
        "content": [
            {"type": "tool_use", "id": "c1", "name": "search_items", "input": {"query": "a"}}
        ],
    },
    "gemini": {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "role": "model",
                    "parts": [{"functionCall": {"name": "search_items", "args": {"query": "a"}}}],
                },
            }
        ]
    },
}

PIECES = ["One matching ", "revision. ", "[T1]"]


def streamed_answer(protocol):
    if protocol == "openai":
        return sse(
            ("", {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}),
            *[("", {"choices": [{"index": 0, "delta": {"content": piece}}]}) for piece in PIECES],
            ("", {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}),
            ("", {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3}}),
            ("", "[DONE]"),
        )
    if protocol == "anthropic":
        return sse(
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {"role": "assistant", "content": [], "usage": {"input_tokens": 9}},
                },
            ),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "thinking", "thinking": ""},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": "Cite T1."},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "signature_delta", "signature": "sig"},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 1,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            ("ping", {"type": "ping"}),
            *[
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": 1,
                        "delta": {"type": "text_delta", "text": piece},
                    },
                )
                for piece in PIECES
            ],
            ("content_block_stop", {"type": "content_block_stop", "index": 1}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": 3},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        )
    return sse(
        *[
            ("", {"candidates": [{"content": {"role": "model", "parts": [{"text": piece}]}}]})
            for piece in PIECES
        ],
        (
            "",
            {
                "candidates": [{"content": {"parts": [{"text": ""}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 5},
            },
        ),
    )


def provider(monkeypatch, *bodies):
    """Serve each provider request from the next body; record URL and payload."""
    responses = iter(bodies)
    requests = []

    def urlopen(request, timeout):
        requests.append((request.full_url, json.loads(request.data)))
        body = next(responses)
        return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    return requests


@pytest.mark.parametrize("provider_name", ["openai", "openai_compatible", "anthropic", "gemini"])
def test_answer_text_streams_once_evidence_exists(monkeypatch, provider_name):
    protocol = "openai" if provider_name == "openai_compatible" else provider_name
    requests = provider(monkeypatch, TOOL_TURN[protocol], streamed_answer(protocol))
    settings = config(provider_name)
    progress = Recorder()

    run = run_tool_loop(
        create_chat_adapter(settings), registry(), settings, "Find a", {}, progress=progress
    )

    assert run.answer == "One matching revision. [T1]"
    assert not run.warnings
    assert run.citation_check is not None
    assert progress.of("delta") == PIECES
    assert progress.of("status") == [
        READING_QUESTION,
        "Searching parts",
        WRITING_ANSWER,
        CHECKING_SOURCES,
    ]
    # The first turn has no evidence yet, so the model's text is not streamed.
    (first_url, first), (second_url, second) = requests
    assert "stream" not in first and "stream" not in first_url
    if protocol == "openai":
        assert second["stream"] is True
        assert ("stream_options" in second) == (provider_name == "openai")
    elif protocol == "anthropic":
        assert second["stream"] is True
    else:
        assert first_url.endswith(":generateContent")
        assert second_url.endswith(":streamGenerateContent?alt=sse")


def test_streamed_tool_call_is_rebuilt_and_its_preamble_discarded(monkeypatch):
    streamed_call = sse(
        (
            "message_start",
            {"type": "message_start", "message": {"role": "assistant", "content": []}},
        ),
        (
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Let me check."},
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "c2", "name": "search_items"},
            },
        ),
        *[
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": piece},
                },
            )
            for piece in ['{"que', 'ry": "b"}']
        ],
        (
            "message_delta",
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
        ),
    )
    requests = provider(
        monkeypatch, TOOL_TURN["anthropic"], streamed_call, streamed_answer("anthropic")
    )
    settings = config("anthropic")
    tools = registry()
    progress = Recorder()

    run = run_tool_loop(
        create_chat_adapter(settings), tools, settings, "Find a and b", {}, progress=progress
    )

    assert run.answer == "One matching revision. [T1]"
    assert [args.args[1].query for args in tools.execute.call_args_list] == ["a", "b"]
    assert progress.events.index(("reset", "")) > progress.events.index(("delta", "Let me check."))
    # The rebuilt turn is sent back exactly as a non-streamed one would be.
    replayed = requests[2][1]["messages"][-2]["content"]
    assert replayed == [
        {"type": "text", "text": "Let me check."},
        {"type": "tool_use", "id": "c2", "name": "search_items", "input": {"query": "b"}},
    ]


def test_streamed_openai_tool_call_pieces_are_joined(monkeypatch):
    pieces = sse(
        (
            "",
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c2",
                                    "type": "function",
                                    "function": {"name": "search_items", "arguments": '{"q'},
                                }
                            ]
                        },
                    }
                ]
            },
        ),
        (
            "",
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [{"index": 0, "function": {"arguments": 'uery":"b"}'}}]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        ),
        ("", "[DONE]"),
    )
    provider(monkeypatch, TOOL_TURN["openai"], pieces, streamed_answer("openai"))
    settings = config("openai")
    tools = registry()
    progress = Recorder()

    run = run_tool_loop(
        create_chat_adapter(settings), tools, settings, "Find a and b", {}, progress=progress
    )

    assert run.answer == "One matching revision. [T1]"
    assert [args.args[1].query for args in tools.execute.call_args_list] == ["a", "b"]
    assert "reset" not in [event for event, _ in progress.events]


def test_gemini_thought_signatures_survive_streaming(monkeypatch):
    signed_call = sse(
        (
            "",
            {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "search_items",
                                        "args": {"query": "b"},
                                    },
                                    "thoughtSignature": "opaque",
                                }
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        ),
    )
    requests = provider(monkeypatch, TOOL_TURN["gemini"], signed_call, streamed_answer("gemini"))
    settings = config("gemini")

    run_tool_loop(
        create_chat_adapter(settings), registry(), settings, "Find", {}, progress=Recorder()
    )

    replayed = requests[2][1]["contents"][-2]["parts"][0]
    assert replayed["thoughtSignature"] == "opaque"


def test_streaming_can_be_turned_off_for_a_gateway(monkeypatch):
    final = {"choices": [{"finish_reason": "stop", "message": {"content": "Done. [T1]"}}]}
    requests = provider(monkeypatch, TOOL_TURN["openai"], final)
    settings = config("openai_compatible", ai_chat_streaming_enabled=False)
    progress = Recorder()

    run = run_tool_loop(
        create_chat_adapter(settings), registry(), settings, "Find a", {}, progress=progress
    )

    assert run.answer == "Done. [T1]"
    assert "stream" not in requests[1][1]
    assert progress.of("delta") == []
    assert WRITING_ANSWER in progress.of("status")


@pytest.mark.parametrize(
    "body",
    [
        sse(("error", {"type": "error", "error": {"type": "overloaded_error"}})),
        sse(("content_block_delta", "{not json")),
        b"data: " + b"x" * (1024**2 + 10) + b"\n\n",
    ],
    ids=["provider-error", "bad-json", "oversized-line"],
)
def test_broken_streams_keep_only_verified_results(monkeypatch, body):
    provider(monkeypatch, TOOL_TURN["anthropic"], body)
    settings = config("anthropic")
    progress = Recorder()

    run = run_tool_loop(
        create_chat_adapter(settings), registry(), settings, "Find a", {}, progress=progress
    )

    assert run.warnings[0] == "AI tool provider unavailable; showing verified results only."
    assert run.answer == "[T1] One matching revision."


def test_unverified_final_answer_replaces_the_streamed_draft():
    def turn(**kwargs):
        if "on_text" in kwargs:
            kwargs["on_text"]("Made up, no citation.")
        return ToolTurn("Made up, no citation.")

    model = adapter(ToolTurn("", [call()]))
    model.tool_turn.side_effect = [ToolTurn("", [call()]), None]
    model.tool_turn.side_effect = None
    turns = iter([ToolTurn("", [call()])])
    model.tool_turn.side_effect = lambda **kwargs: next(turns, None) or turn(**kwargs)
    progress = Recorder()

    run = run_tool_loop(model, registry(), config(), "Find a", {}, progress=progress)

    # The draft was shown, but the saved answer is the server's evidence summary.
    assert progress.of("delta") == ["Made up, no citation."]
    assert run.answer == "[T1] One matching revision."
    assert run.warnings == ["The model answer lacked valid evidence citations."]


def test_text_without_evidence_is_never_streamed():
    model = adapter(ToolTurn("I think it is steel."))
    progress = Recorder()

    run = run_tool_loop(model, registry(), config(), "Material?", {}, progress=progress)

    assert "on_text" not in model.tool_turn.call_args.kwargs
    assert progress.of("delta") == []
    assert run.answer.startswith("No verified engineering result")


def test_progress_is_optional_and_plain_calls_are_unchanged():
    model = adapter(ToolTurn("", [call()]), ToolTurn("One matching revision. [T1]"))

    run = run_tool_loop(model, registry(), config(), "Find a", {})

    assert run.answer == "One matching revision. [T1]"
    assert all("on_text" not in args.kwargs for args in model.tool_turn.call_args_list)


def test_assembly_impact_progress_counts_checked_revisions():
    from modelryx.assistant.tools import (
        EvidenceResult,
        RegisteredTool,
        WhereUsedArguments,
        WhereUsedCheck,
    )
    from modelryx.services.ai_tool_protocol import ToolDefinition

    item, revision = uuid.uuid4(), uuid.uuid4()
    tools = registry()
    where_used = ToolDefinition("get_where_used", "Usage", WhereUsedArguments.model_json_schema())
    tools.tools["get_where_used"] = RegisteredTool(where_used, WhereUsedArguments, Mock())
    tools.definitions = [*tools.definitions, where_used]
    search = EvidenceResult({"count": 1}, "One match.", versions=[(item, revision, None)])
    arguments = WhereUsedArguments(item_id=item, revision_id=revision, scope="current")
    usage = EvidenceResult(
        {"count": 0},
        "No usage.",
        where_used_check=WhereUsedCheck(arguments=arguments, fingerprint="f"),
    )
    tools.execute.side_effect = [search, usage]
    model = adapter(
        ToolTurn("", [call()]),
        ToolTurn(
            "",
            [
                ToolCall(
                    id="c2",
                    name="get_where_used",
                    arguments=arguments.model_dump(mode="json"),
                )
            ],
        ),
    )
    progress = Recorder()

    run_tool_loop(
        model,
        tools,
        config(),
        "Which assemblies use a?",
        {},
        assembly_scope="current",
        progress=progress,
    )

    assert "Checking assembly usage (1 of 1)" in progress.of("status")


# Endpoint ------------------------------------------------------------------------------


def events(body: str) -> list[tuple[str, dict]]:
    parsed = []
    for frame in body.split("\n\n"):
        lines = [line for line in frame.splitlines() if not line.startswith(":")]
        if not lines:
            continue
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        parsed.append((name, json.loads(data)))
    return parsed


class StreamingModel:
    """A provider that writes its final answer in pieces."""

    def __init__(self):
        self.turns = 0

    def initial_tool_messages(self, user):
        return [{"role": "user", "content": user}]

    def tool_result_messages(self, turn, outputs):
        return [{"role": "tool", "content": "result"}]

    def tool_turn(self, *, on_text=None, **kwargs):
        self.turns += 1
        if self.turns == 1:
            return ToolTurn("", [call()])
        for piece in PIECES if on_text else []:
            on_text(piece)
        return ToolTurn("".join(PIECES))


def _provider_mode(monkeypatch, model):
    monkeypatch.setattr(
        api, "AiGateway", lambda _: SimpleNamespace(chat_enabled=True, chat_adapter=model)
    )
    monkeypatch.setattr(api, "EngineeringToolRegistry", lambda *args: registry())


def test_stream_endpoint_sends_progress_text_then_the_saved_answer(monkeypatch):
    _provider_mode(monkeypatch, StreamingModel())

    response = client.post(
        "/api/v1/ai/assistant/messages/stream",
        headers=AUTH,
        json={"message": "Find housing parts", "context": {"workspace": {"page": "library"}}},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    sent = events(response.text)
    assert sent[0] == ("status", {"message": READING_QUESTION})
    assert [data["text"] for name, data in sent if name == "delta"] == PIECES
    name, answer = sent[-1]
    assert name == "answer"
    assert answer["answer"] == "One matching revision. [T1]"
    assert answer["intent"] == "TOOL_ASSISTED"
    with SessionLocal() as db:
        stored = db.get(AiMessage, uuid.UUID(answer["message_id"]))
        assert stored.content == answer["answer"]
    # The plain endpoint answers the same question in one response.
    plain = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={"message": "Find housing parts", "context": {}},
    )
    assert plain.status_code == 201


def test_deterministic_answers_arrive_in_one_event(monkeypatch):
    settings = get_settings().model_copy(update={"ai_tool_calling_enabled": False})
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)

    response = client.post(
        "/api/v1/ai/assistant/messages/stream",
        headers=AUTH,
        json={"message": "What is the weather?", "context": {"workspace": {"page": "ai"}}},
    )

    sent = events(response.text)
    assert [name for name, _ in sent] == ["status", "status", "answer"]
    assert sent[1] == ("status", {"message": "Looking up Modelryx data"})
    assert sent[-1][1]["intent"] in {"GUIDANCE", "DOCUMENT_SEARCH"}


def test_stream_reports_request_errors_as_an_event(monkeypatch):
    _provider_mode(monkeypatch, StreamingModel())

    response = client.post(
        "/api/v1/ai/assistant/messages/stream",
        headers=AUTH,
        json={"message": "Find housing", "conversation_id": str(uuid.uuid4()), "context": {}},
    )

    assert response.status_code == 200
    assert events(response.text)[-1] == (
        "error",
        {"status": 404, "detail": "Assistant conversation not found"},
    )


def test_stream_requires_sign_in():
    response = client.post(
        "/api/v1/ai/assistant/messages/stream", json={"message": "Find", "context": {}}
    )
    assert response.status_code == 401


def test_stopped_answer_saves_nothing(monkeypatch):
    db = Mock()
    db.scalars.return_value = []
    db.add.side_effect = lambda row: setattr(row, "id", getattr(row, "id", None) or uuid.uuid4())
    _provider_mode(monkeypatch, StreamingModel())
    monkeypatch.setattr(api, "user_for_principal", lambda *args: SimpleNamespace(id=uuid.uuid4()))
    monkeypatch.setattr(api, "record_audit", Mock())
    scope = RequestScope("reader", time.monotonic() + 60)
    scope.cancelled.set()
    token = REQUEST_SCOPE.set(scope)
    try:
        with pytest.raises(api.AnswerCancelled):
            api.answer_assistant_message(
                AssistantMessageRequest(message="Find housing", context=AssistantContext()),
                "trace",
                db,
                Principal("reader", "Reader", ("reader",)),
                config(),
                progress=Recorder(),
            )
    finally:
        REQUEST_SCOPE.reset(token)
    db.rollback.assert_called_once()
    db.commit.assert_not_called()


def test_closing_the_stream_cancels_the_running_answer(monkeypatch):
    started, released = threading.Event(), threading.Event()
    seen = {}

    class SlowModel(StreamingModel):
        def tool_turn(self, **kwargs):
            started.set()
            released.wait(5)
            seen["cancelled"] = REQUEST_SCOPE.get().cancelled.is_set()
            return super().tool_turn(**kwargs)

    _provider_mode(monkeypatch, SlowModel())

    with client.stream(
        "POST",
        "/api/v1/ai/assistant/messages/stream",
        headers=AUTH,
        json={"message": "Find gasket parts", "context": {}},
    ) as response:
        lines = response.iter_lines()
        assert next(lines) == "event: status"
        assert started.wait(5)
    released.set()
    deadline = time.monotonic() + 5
    while "cancelled" not in seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen.get("cancelled") is True
