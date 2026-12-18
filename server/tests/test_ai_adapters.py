import io
import json
import urllib.error
import urllib.request
import uuid
from email.message import Message
from unittest.mock import Mock
from urllib.response import addinfourl

import pytest
from fastapi import HTTPException
from modelryx.api import ai as ai_api
from modelryx.core.config import Settings
from modelryx.models import AiDocument
from modelryx.services.ai import AiGateway, RetrievedDocument
from modelryx.services.ai_adapters import _RejectProviderRedirect, post_json
from pydantic import ValidationError

SCHEMA = {
    "type": "object",
    "properties": {"count": {"type": "integer", "minimum": 0}},
    "required": ["count"],
    "additionalProperties": False,
}


def settings(provider="openai_compatible", **kwargs):
    return Settings(_env_file=None, ai_chat_provider=provider, ai_chat_model="test-model", **kwargs)


def respond(monkeypatch, body):
    captured = {}

    def urlopen(request, timeout):
        captured.update(
            url=request.full_url,
            headers={k.lower(): v for k, v in request.header_items()},
            body=json.loads(request.data),
            timeout=timeout,
        )
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    return captured


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini"])
def test_native_provider_requires_explicit_key_and_keeps_embeddings_separate(provider):
    gateway = AiGateway(
        settings(
            provider,
            ai_gateway_base_url="https://legacy.test/v1",
            ai_gateway_api_key="legacy",
            ai_embedding_model="embedding-model",
        )
    )
    assert not gateway.chat_enabled
    assert gateway.embeddings_enabled
    with pytest.raises(HTTPException) as error:
        gateway.answer("question", [])
    assert error.value.status_code == 503


def test_disabled_legacy_gateway_does_not_default_to_external_provider():
    assert not AiGateway(settings()).chat_enabled
    assert not AiGateway(settings(ai_chat_api_key="key")).chat_enabled


def test_chat_and_embedding_destinations_are_independent(monkeypatch):
    captured = respond(monkeypatch, {"data": [{"index": 0, "embedding": [0.0] * 1536}]})
    configured = settings(
        ai_chat_base_url="https://chat.test/v1",
        ai_gateway_base_url="https://embedding.test/v1",
        ai_embedding_model="embedding-model",
        ai_chat_allowed_origins=[],
        ai_embedding_allowed_origins=["https://EMBEDDING.test:443"],
    )
    gateway = AiGateway(configured)
    assert gateway.chat_status == "blocked"
    assert gateway.embedding_status == "available"
    with pytest.raises(HTTPException, match="blocked by policy"):
        gateway.answer("question", [])
    assert not captured
    assert gateway.embed(["part"])[0] == [0.0] * 1536
    assert captured["url"] == "https://embedding.test/v1/embeddings"

    reversed_policy = AiGateway(
        configured.model_copy(
            update={
                "ai_chat_allowed_origins": ["https://chat.test:443"],
                "ai_embedding_allowed_origins": [],
            }
        )
    )
    assert reversed_policy.chat_enabled and not reversed_policy.embeddings_enabled
    captured.clear()
    with pytest.raises(HTTPException, match="blocked by policy"):
        reversed_policy.embed(["part"])
    assert not captured


@pytest.mark.parametrize(
    "origin",
    [
        "https://*.provider.test",
        "https://provider.test/api",
        "https://user@provider.test",
        "https://provider.test?query",
        "ftp://provider.test",
        "http://[::1]bad",
    ],
)
def test_origin_lists_require_exact_http_origins(origin):
    with pytest.raises(ValidationError, match="exact HTTP"):
        settings(ai_chat_allowed_origins=[origin])


@pytest.mark.parametrize("kind", ["chat", "embedding"])
def test_disallowed_origin_is_rejected_before_payload_encoding(monkeypatch, kind):
    def forbidden(*_args, **_kwargs):
        pytest.fail("A blocked provider request must stop before encoding or admission")

    monkeypatch.setattr("modelryx.services.ai_adapters.encode_provider_payload", forbidden)
    monkeypatch.setattr("modelryx.services.ai_adapters.provider_admission", forbidden)
    configured = settings(**{f"ai_{kind}_allowed_origins": ["https://provider.test"]})
    with pytest.raises(HTTPException, match="blocked by policy"):
        post_json("https://provider.test:9443/api", {}, {}, 1, settings=configured, kind=kind)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_provider_transport_never_follows_redirects(monkeypatch, status):
    requests = []

    class FixtureTransport(urllib.request.HTTPHandler):
        def http_open(self, request):
            requests.append(request.full_url)
            headers = Message()
            headers["Location"] = "http://second.test/endpoint"
            response = addinfourl(io.BytesIO(b""), headers, request.full_url, status)
            response.msg = "Redirect fixture"
            return response

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), FixtureTransport(), _RejectProviderRedirect()
    )
    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER", opener)
    configured = settings(ai_chat_allowed_origins=["http://first.test", "http://second.test"])
    with pytest.raises(HTTPException, match=f"HTTP {status}"):
        post_json(
            "http://first.test/path",
            {},
            {"Authorization": "Bearer fixture"},
            1,
            settings=configured,
        )
    assert requests == ["http://first.test/path"]


@pytest.mark.parametrize("blocked", [True, False])
def test_global_answer_preserves_authorized_lexical_sources(monkeypatch, blocked):
    source = RetrievedDocument(
        document=AiDocument(
            id=uuid.uuid4(),
            item_id=uuid.uuid4(),
            revision_id=uuid.uuid4(),
            chunk_key="metadata",
            title="Bracket metadata",
            content="Recorded aluminum bracket",
            metadata_json={},
        ),
        score=1,
        item_number="BR-1",
        revision_code="A",
    )
    provider = Mock(side_effect=TimeoutError("provider request details"))
    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", provider)
    monkeypatch.setattr(ai_api, "retrieve", Mock(return_value=[source]))
    authorize = Mock()
    monkeypatch.setattr(ai_api, "authorize_query_sources", authorize)
    configured = settings(
        ai_chat_base_url="https://chat.test/v1",
        ai_chat_allowed_origins=[] if blocked else None,
        ai_provider_limits_enabled=False,
    )

    result = ai_api.query_modelryx(
        ai_api.AiQueryRequest(question="Find aluminum brackets"), None, Mock(), Mock(), configured
    )

    assert "BR-1, revision A" in result.answer
    assert result.sources[0].id == source.document.id
    assert authorize.call_count == 2
    assert provider.call_count == (0 if blocked else 1)
    warning = "deployment policy" if blocked else "explanation unavailable"
    assert any(warning in line for line in result.warnings)
    assert "provider request details" not in result.model_dump_json()


@pytest.mark.parametrize("provider", ["openai_compatible", "openai"])
def test_openai_chat_and_structured_output(monkeypatch, provider):
    captured = respond(
        monkeypatch,
        {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"count":2}'}}],
        },
    )
    gateway = AiGateway(
        settings(
            provider,
            ai_chat_api_key="chat-key",
            ai_chat_base_url="https://chat.test/v1/",
            ai_request_timeout_seconds=7,
            ai_chat_max_output_tokens=512,
        )
    )
    assert gateway.structured_chat(system="system", payload={"query": "parts"}, schema=SCHEMA) == {
        "count": 2,
    }
    assert captured["url"] == "https://chat.test/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer chat-key"
    assert captured["timeout"] == 7
    assert captured["body"]["response_format"]["json_schema"]["schema"] == SCHEMA
    assert captured["body"]["messages"][0] == {"role": "system", "content": "system"}
    token_field = "max_tokens" if provider == "openai_compatible" else "max_completion_tokens"
    assert captured["body"][token_field] == 512


def test_legacy_gateway_configuration_still_works(monkeypatch):
    captured = respond(monkeypatch, {"choices": [{"message": {"content": "Grounded answer"}}]})
    gateway = AiGateway(
        settings(
            ai_gateway_base_url="http://local.test/v1",
            ai_gateway_api_key="legacy-key",
        )
    )
    assert gateway.chat_enabled
    assert gateway.answer("question", []) == "Grounded answer"
    assert captured["url"] == "http://local.test/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer legacy-key"


def test_anthropic_structured_data_uses_forced_tool(monkeypatch):
    captured = respond(
        monkeypatch,
        {
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "name": "result", "input": {"count": 3}}],
        },
    )
    gateway = AiGateway(settings("anthropic", ai_chat_api_key="claude-key"))
    assert gateway.structured_chat(
        system="system",
        payload={"q": "parts"},
        schema=SCHEMA,
        schema_name="result",
    ) == {"count": 3}
    assert captured["url"] == "https://api.anthropic.com/v1/messages"
    assert captured["headers"]["x-api-key"] == "claude-key"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert captured["body"]["system"] == "system"
    assert captured["body"]["tools"][0]["input_schema"] == SCHEMA
    assert captured["body"]["tool_choice"]["name"] == "result"


def test_anthropic_text_ignores_non_text_blocks(monkeypatch):
    respond(
        monkeypatch,
        {
            "stop_reason": "end_turn",
            "content": [
                {"type": "thinking", "thinking": "private"},
                {"type": "text", "text": "Verified "},
                {"type": "text", "text": "answer"},
            ],
        },
    )
    assert AiGateway(settings("anthropic", ai_chat_api_key="key")).answer("question", []) == (
        "Verified answer"
    )


def test_gemini_structured_output_and_header_auth(monkeypatch):
    captured = respond(
        monkeypatch,
        {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "internal thought", "thought": True},
                            {"text": '{"count":4}'},
                        ]
                    },
                }
            ],
        },
    )
    gateway = AiGateway(settings("gemini", ai_chat_api_key="gemini-key"))
    assert gateway.structured_chat(system="system", payload={"q": "parts"}, schema=SCHEMA) == {
        "count": 4,
    }
    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/test-model:generateContent"
    )
    assert captured["headers"]["x-goog-api-key"] == "gemini-key"
    assert "gemini-key" not in captured["url"]
    # Gemini gets the schema without value bounds; the gateway still checks them locally.
    assert captured["body"]["generationConfig"]["responseJsonSchema"] == {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
        "additionalProperties": False,
    }
    assert captured["body"]["systemInstruction"]["parts"] == [{"text": "system"}]


def test_gemini_plain_answer_does_not_request_json(monkeypatch):
    captured = respond(
        monkeypatch,
        {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Answer"}]}}],
        },
    )
    assert AiGateway(settings("gemini", ai_chat_api_key="key")).answer("question", []) == "Answer"
    assert "responseJsonSchema" not in captured["body"]["generationConfig"]


def test_native_openai_accepts_existing_domain_schema(monkeypatch):
    from modelryx.engineering_search.models import SearchRequest

    captured = respond(monkeypatch, {"choices": [{"message": {"content": "{}"}}]})
    gateway = AiGateway(settings("openai", ai_chat_api_key="key"))
    result = gateway.structured_chat(
        system="system", payload={}, schema=SearchRequest.model_json_schema()
    )
    assert SearchRequest.model_validate(result).entity_type == "item"
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["body"]["response_format"]["json_schema"]["strict"] is False


@pytest.mark.parametrize("provider", ["anthropic", "gemini"])
def test_native_structured_results_use_shared_schema_validation(monkeypatch, provider):
    body = (
        {
            "stop_reason": "tool_use",
            "content": [
                {"type": "tool_use", "name": "modelryx_structured_output", "input": {"count": -1}}
            ],
        }
        if provider == "anthropic"
        else {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": '{"count":-1}'}]}}
            ]
        }
    )
    respond(monkeypatch, body)
    with pytest.raises(HTTPException) as error:
        AiGateway(settings(provider, ai_chat_api_key="key")).structured_chat(
            system="system",
            payload={},
            schema=SCHEMA,
        )
    assert error.value.status_code == 502


@pytest.mark.parametrize(
    ("provider", "body"),
    [
        ("openai", {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}),
        ("openai", {"choices": [{"message": {"content": None, "refusal": "refused"}}]}),
        ("openai", {"choices": [{"message": {"content": {"invalid": "type"}}}]}),
        ("anthropic", {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "x"}]}),
        ("anthropic", {"stop_reason": "end_turn", "content": []}),
        ("gemini", {"candidates": [{"finishReason": "SAFETY"}]}),
        ("gemini", {"candidates": [{"finishReason": "MAX_TOKENS"}]}),
        ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}),
    ],
)
def test_incomplete_or_blocked_answers_are_not_success(monkeypatch, provider, body):
    respond(monkeypatch, body)
    with pytest.raises(HTTPException) as error:
        AiGateway(settings(provider, ai_chat_api_key="key")).answer("question", [])
    assert error.value.status_code == 502


@pytest.mark.parametrize(
    "content", ['{"count":-1}', '{"count":"2"}', '{"count":2,"extra":true}', "[]", "not json"]
)
def test_structured_response_is_validated_locally(monkeypatch, content):
    respond(monkeypatch, {"choices": [{"message": {"content": content}}]})
    gateway = AiGateway(settings("openai", ai_chat_api_key="key"))
    with pytest.raises(HTTPException) as error:
        gateway.structured_chat(system="system", payload={}, schema=SCHEMA)
    assert error.value.status_code == 502


def test_anthropic_rejects_unrequested_tool(monkeypatch):
    respond(
        monkeypatch,
        {
            "stop_reason": "tool_use",
            "content": [
                {"type": "tool_use", "name": "execute_command", "input": {"count": 2}},
            ],
        },
    )
    with pytest.raises(HTTPException):
        AiGateway(settings("anthropic", ai_chat_api_key="key")).structured_chat(
            system="system",
            payload={},
            schema=SCHEMA,
        )


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("secret request"),
        urllib.error.URLError("secret URL"),
        urllib.error.HTTPError("https://secret", 429, "secret", {}, io.BytesIO(b"secret body")),
    ],
)
def test_transport_errors_are_sanitized(monkeypatch, failure):
    monkeypatch.setattr("modelryx.services.ai_adapters.time.sleep", lambda seconds: None)

    def urlopen(*args, **kwargs):
        raise failure

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    with pytest.raises(HTTPException) as error:
        AiGateway(settings("openai", ai_chat_api_key="key")).answer("question", [])
    assert error.value.status_code == 502
    assert "secret" not in error.value.detail


@pytest.mark.parametrize("raw", [b"not json", b"[]"])
def test_invalid_provider_json_is_normalized(monkeypatch, raw):
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        lambda *args, **kwargs: io.BytesIO(raw),
    )
    with pytest.raises(HTTPException) as error:
        AiGateway(settings("gemini", ai_chat_api_key="key")).answer("question", [])
    assert error.value.status_code == 502


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ai_chat_provider": "unknown"},
        {"ai_chat_max_output_tokens": 0},
        {"ai_request_timeout_seconds": 0},
    ],
)
def test_invalid_configuration_is_rejected(kwargs):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **kwargs)


def test_gemini_schema_drops_value_constraints_but_keeps_property_names():
    from modelryx.services.ai_adapters import gemini_response_schema

    schema = {
        "type": "object",
        "title": "Request",
        "properties": {
            "format": {"type": "string", "maxLength": 20, "title": "Format"},
            "when": {"anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]},
            "rows": {"type": "array", "maxItems": 5, "items": {"$ref": "#/$defs/Row"}},
        },
        "$defs": {
            "Row": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}}
        },
    }

    assert gemini_response_schema(schema) == {
        "type": "object",
        "properties": {
            "format": {"type": "string"},
            "when": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "rows": {"type": "array", "items": {"$ref": "#/$defs/Row"}},
        },
        "$defs": {"Row": {"type": "object", "properties": {"n": {"type": "integer"}}}},
    }


def test_gemini_falls_back_to_json_mode_when_it_rejects_the_schema(monkeypatch):
    from modelryx.services import ai_adapters

    monkeypatch.setattr(ai_adapters, "_GEMINI_REJECTED_SCHEMAS", set())
    bodies = []
    answer = {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"count":2}'}]}}]
    }

    def urlopen(request, timeout):
        body = json.loads(request.data)
        bodies.append(body)
        if "responseJsonSchema" in body["generationConfig"]:
            raise urllib.error.HTTPError(
                request.full_url, 400, "Bad Request", Message(), io.BytesIO(b"{}")
            )
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    gateway = AiGateway(settings("gemini", ai_chat_api_key="key"))

    assert gateway.structured_chat(system="system", payload={"q": 1}, schema=SCHEMA) == {"count": 2}
    assert len(bodies) == 2
    fallback = bodies[1]
    assert fallback["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseJsonSchema" not in fallback["generationConfig"]
    assert '"count"' in fallback["systemInstruction"]["parts"][0]["text"]

    # The rejection is remembered, so the next request goes straight to JSON mode.
    assert gateway.structured_chat(system="system", payload={"q": 2}, schema=SCHEMA) == {"count": 2}
    assert len(bodies) == 3
    assert "responseJsonSchema" not in bodies[2]["generationConfig"]

    # JSON mode answers are still checked against the full schema (minimum 0).
    answer["candidates"][0]["content"]["parts"][0]["text"] = '{"count":-1}'
    with pytest.raises(HTTPException):
        gateway.structured_chat(system="system", payload={"q": 3}, schema=SCHEMA)


def test_gemini_keeps_its_schema_after_errors_other_than_a_rejected_schema(monkeypatch):
    from modelryx.services import ai_adapters

    monkeypatch.setattr(ai_adapters, "_GEMINI_REJECTED_SCHEMAS", set())
    calls = []

    def urlopen(request, timeout):
        calls.append(request)
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many", Message(), io.BytesIO(b"{}")
        )

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    with pytest.raises(HTTPException):
        AiGateway(
            settings("gemini", ai_chat_api_key="key", ai_provider_max_retries=0)
        ).structured_chat(system="system", payload={}, schema=SCHEMA)
    assert len(calls) == 1
    assert ai_adapters._GEMINI_REJECTED_SCHEMAS == set()


def _http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://provider.test", status, "error", headers, io.BytesIO())


def _answers(monkeypatch, *outcomes):
    """Make provider calls return or raise ``outcomes`` in order; returns sleeps and calls."""
    sleeps, calls = [], []
    pending = list(outcomes)

    def urlopen(request, timeout):
        calls.append(request)
        outcome = pending.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(json.dumps(outcome).encode())

    monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", urlopen)
    monkeypatch.setattr("modelryx.services.ai_adapters.time.sleep", sleeps.append)
    return sleeps, calls


OPENAI_ANSWER = {"choices": [{"message": {"content": "Answer"}, "finish_reason": "stop"}]}


def test_rate_limited_and_overloaded_calls_are_retried_with_retry_after(monkeypatch):
    sleeps, calls = _answers(
        monkeypatch, _http_error(429, retry_after="7"), _http_error(503), OPENAI_ANSWER
    )
    gateway = AiGateway(settings("openai", ai_chat_api_key="key"))

    assert gateway.answer("question", []) == "Answer"
    assert len(calls) == 3
    # Retry-After wins; without it the second retry backs off exponentially (1 s, 2 s, ...).
    assert sleeps == [7.0, 2.0]


def test_retries_stop_after_the_configured_limit(monkeypatch):
    sleeps, calls = _answers(monkeypatch, *[_http_error(429)] * 4)
    gateway = AiGateway(settings("openai", ai_chat_api_key="key", ai_provider_max_retries=3))

    with pytest.raises(HTTPException) as error:
        gateway.answer("question", [])
    assert error.value.detail == "AI provider request failed (HTTP 429)"
    assert len(calls) == 4
    assert sleeps == [1.0, 2.0, 4.0]


def test_client_errors_are_not_retried(monkeypatch):
    sleeps, calls = _answers(monkeypatch, _http_error(400))
    with pytest.raises(HTTPException):
        AiGateway(settings("openai", ai_chat_api_key="key")).answer("question", [])
    assert len(calls) == 1
    assert sleeps == []


def test_retry_wait_is_capped_and_ignores_unparseable_retry_after():
    from modelryx.services.ai_adapters import retry_wait_seconds

    assert retry_wait_seconds(1, "3600") == 60.0
    assert retry_wait_seconds(2, "Wed, 21 Oct 2026 07:28:00 GMT") == 2.0
    assert retry_wait_seconds(10, None) == 60.0


def test_pacer_spaces_provider_calls(monkeypatch):
    from modelryx.services import ai_adapters

    clock = [100.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(round(seconds, 6))
        clock[0] += seconds

    monkeypatch.setattr(ai_adapters.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ai_adapters.time, "sleep", sleep)
    _, calls = _answers(monkeypatch, OPENAI_ANSWER, OPENAI_ANSWER, OPENAI_ANSWER)
    monkeypatch.setattr(ai_adapters.time, "sleep", sleep)
    gateway = AiGateway(settings("openai", ai_chat_api_key="key"))

    with ai_adapters.pace_provider_calls(5):
        for _ in range(3):
            gateway.answer("question", [])
    assert ai_adapters._PROVIDER_PACER is None
    assert len(calls) == 3
    assert sleeps == [12.0, 12.0]


@pytest.mark.parametrize(
    ("model", "sent"),
    [
        ("claude-haiku-5-5", True),
        ("claude-sonnet-5-5", True),
        ("claude-haiku-4-5", False),
        ("test-model", False),
    ],
)
def test_claude_structured_output_sends_effort_only_where_supported(monkeypatch, model, sent):
    captured = respond(
        monkeypatch,
        {
            "stop_reason": "tool_use",
            "content": [
                {"type": "tool_use", "name": "modelryx_structured_output", "input": {"count": 1}}
            ],
        },
    )
    gateway = AiGateway(
        Settings(
            _env_file=None, ai_chat_provider="anthropic", ai_chat_model=model, ai_chat_api_key="key"
        )
    )

    assert gateway.structured_chat(system="s", payload={}, schema=SCHEMA, effort="low") == {
        "count": 1
    }
    assert captured["body"].get("output_config") == ({"effort": "low"} if sent else None)


def test_effort_is_ignored_by_providers_without_it(monkeypatch):
    captured = respond(
        monkeypatch,
        {"choices": [{"finish_reason": "stop", "message": {"content": '{"count":2}'}}]},
    )
    gateway = AiGateway(settings("openai", ai_chat_api_key="key"))

    assert gateway.structured_chat(system="s", payload={}, schema=SCHEMA, effort="low") == {
        "count": 2
    }
    assert "output_config" not in captured["body"]
    assert "reasoning_effort" not in captured["body"]
