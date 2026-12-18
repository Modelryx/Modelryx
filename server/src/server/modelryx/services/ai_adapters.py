"""Provider-specific chat protocols. Domain tools remain owned by Modelryx."""

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any, Literal, Protocol

from fastapi import HTTPException
from pydantic import ValidationError

from modelryx.core.config import ProviderAvailability, Settings, get_settings
from modelryx.services.ai_capacity import REQUEST_SCOPE, check_request, provider_admission
from modelryx.services.ai_tool_protocol import ToolCall, ToolDefinition, ToolOutput, ToolTurn


class ProviderUsageRecorder:
    """Collect token usage from provider responses for offline model evaluation.

    Evaluation runs install one with ``record_provider_usage``. Production requests never
    install a recorder, so this is a no-op outside evaluation tools.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def add(self, kind: str, response: dict[str, Any]) -> None:
        usage: dict[str, int] = {}
        for group in (response.get("usage"), response.get("usageMetadata")):
            if isinstance(group, dict):
                usage.update(
                    {
                        key: value
                        for key, value in group.items()
                        if type(value) is int and 0 <= value < 2**63
                    }
                )
        with self._lock:
            self.calls.append({"kind": kind, "usage": usage})

    def drain(self) -> list[dict[str, Any]]:
        with self._lock:
            calls, self.calls = self.calls, []
        return calls


_USAGE_RECORDER: ProviderUsageRecorder | None = None


class record_provider_usage:  # noqa: N801 - used as a context manager
    """Install a process-wide usage recorder (evaluation tools only)."""

    def __enter__(self) -> ProviderUsageRecorder:
        global _USAGE_RECORDER
        if _USAGE_RECORDER is not None:
            raise RuntimeError("a provider usage recorder is already installed")
        _USAGE_RECORDER = ProviderUsageRecorder()
        return _USAGE_RECORDER

    def __exit__(self, *_: object) -> None:
        global _USAGE_RECORDER
        _USAGE_RECORDER = None


class _RejectProviderRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_PROVIDER_OPENER = urllib.request.build_opener(_RejectProviderRedirect())

# Provider answers worth retrying: rate limits and temporary server-side failures.
RETRYABLE_PROVIDER_STATUSES = frozenset({429, 500, 502, 503, 504})
_RETRY_BASE_SECONDS = 1.0
_RETRY_MAX_WAIT_SECONDS = 60.0


class ProviderPacer:
    """Space provider calls to at most ``requests_per_minute`` across threads.

    Evaluation tools install one with ``pace_provider_calls`` to stay inside a provider
    account's request limit; production requests never install a pacer.
    """

    def __init__(self, requests_per_minute: float):
        if requests_per_minute <= 0:
            raise ValueError("requests_per_minute must be positive")
        self.interval = 60.0 / requests_per_minute
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.interval
        if start > now:
            time.sleep(start - now)


_PROVIDER_PACER: ProviderPacer | None = None


class pace_provider_calls:  # noqa: N801 - used as a context manager
    """Install a process-wide pacer for provider calls (evaluation tools only)."""

    def __init__(self, requests_per_minute: float | None):
        self.pacer = ProviderPacer(requests_per_minute) if requests_per_minute else None

    def __enter__(self) -> ProviderPacer | None:
        global _PROVIDER_PACER
        _PROVIDER_PACER = self.pacer
        return self.pacer

    def __exit__(self, *_: object) -> None:
        global _PROVIDER_PACER
        _PROVIDER_PACER = None


def _pace() -> None:
    pacer = _PROVIDER_PACER
    if pacer is not None:
        pacer.wait()


def retry_wait_seconds(attempt: int, retry_after: str | None) -> float:
    """Seconds to wait before retry ``attempt`` (1-based), honouring Retry-After seconds."""
    if retry_after:
        try:
            return min(_RETRY_MAX_WAIT_SECONDS, max(0.0, float(retry_after.strip())))
        except ValueError:
            pass
    return min(_RETRY_MAX_WAIT_SECONDS, _RETRY_BASE_SECONDS * 2 ** (attempt - 1))


def _wait_for_retry(attempt: int, retry_after: str | None, max_retries: int) -> bool:
    """Sleep before another attempt; False when retries or the request deadline ran out."""
    if attempt > max_retries:
        return False
    wait = retry_wait_seconds(attempt, retry_after)
    scope = REQUEST_SCOPE.get()
    if scope and time.monotonic() + wait >= scope.deadline:
        return False
    time.sleep(wait)
    check_request()
    return True


def encode_provider_payload(payload):
    """Reject oversized structures before allocating an unbounded JSON body."""
    limit = 4 * 1024**2
    remaining = limit
    ancestors = set()

    def visit(value, depth=0):
        nonlocal remaining
        check_request()
        remaining -= 1 + (len(value) if isinstance(value, str) else 0)
        if remaining < 0 or depth > 128:
            raise HTTPException(413, "AI provider payload exceeds the supported size")
        if isinstance(value, (dict, list, tuple)):
            if id(value) in ancestors:
                raise ValueError("circular payload")
            if len(value) > remaining:
                raise HTTPException(413, "AI provider payload exceeds the supported size")
            ancestors.add(id(value))
            if isinstance(value, dict):
                for key, entry in value.items():
                    visit(key, depth + 1)
                    visit(entry, depth + 1)
            else:
                for entry in value:
                    visit(entry, depth + 1)
            ancestors.remove(id(value))

    try:
        visit(payload)
        chunks, size = [], 0
        for part in json.JSONEncoder(allow_nan=False).iterencode(payload):
            chunk = part.encode("utf-8")
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "AI provider payload exceeds the supported size")
            chunks.append(chunk)
        return b"".join(chunks)
    except (ValueError, TypeError, UnicodeError):
        raise HTTPException(502, "AI request payload is not valid JSON") from None


def post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    *,
    settings: Settings | None = None,
    output_tokens: int = 0,
    kind: Literal["chat", "embedding"] = "chat",
) -> dict[str, Any]:
    settings = settings or get_settings()
    if not settings.allows_ai_provider(kind, url):
        raise HTTPException(503, "The configured AI provider destination is blocked by policy")
    encoded = encode_provider_payload(payload)
    attempt = 0
    while True:
        attempt += 1
        try:
            return _post_json_once(
                url,
                encoded,
                headers,
                timeout,
                settings=settings,
                output_tokens=output_tokens,
                kind=kind,
            )
        except _RetryableProviderError as exc:
            if not _wait_for_retry(attempt, exc.retry_after, settings.ai_provider_max_retries):
                raise HTTPException(
                    502, f"AI provider request failed (HTTP {exc.status})"
                ) from None


class _RetryableProviderError(Exception):
    def __init__(self, status: int, retry_after: str | None):
        super().__init__(status)
        self.status = status
        self.retry_after = retry_after


def _post_json_once(
    url: str,
    encoded: bytes,
    headers: dict[str, str],
    timeout: float,
    *,
    settings: Settings,
    output_tokens: int,
    kind: Literal["chat", "embedding"],
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        _pace()
        with provider_admission(settings, len(encoded), output_tokens, kind) as reservation:
            check_request()
            scope = REQUEST_SCOPE.get()
            if scope:
                timeout = min(timeout, max(0.001, scope.deadline - time.monotonic()))
            with _PROVIDER_OPENER.open(request, timeout=timeout) as response:
                raw = response.read(reservation.max_response_bytes + 1)
            check_request()
            if len(raw) > reservation.max_response_bytes:
                raise HTTPException(502, "AI provider response exceeded the configured byte limit")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("expected an object")
            reservation.report(result)
            recorder = _USAGE_RECORDER
            if recorder is not None:
                recorder.add(kind, result)
            return result
    except urllib.error.HTTPError as exc:
        # Provider bodies and URLs may contain credentials or engineering inputs.
        status = exc.code
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        exc.close()
        if status in RETRYABLE_PROVIDER_STATUSES:
            raise _RetryableProviderError(status, retry_after) from None
        raise HTTPException(502, f"AI provider request failed (HTTP {status})") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(502, "AI provider is unavailable or timed out") from None
    except (ValueError, UnicodeError):
        raise HTTPException(502, "AI provider returned invalid JSON") from None


# Receives each piece of answer text as the provider streams it (S8).
TextSink = Callable[[str], None]
# Longest single server-sent event line accepted from a provider.
_MAX_STREAM_LINE = 1024**2


def _server_sent_events(response, limit: int, deadline: float):
    """Yield (event, data) pairs from a provider's text/event-stream body.

    Counts every byte against the reservation's response limit, and checks the request's
    cancel flag and deadline between events, so a closed browser tab stops the provider read.
    """
    received = 0
    event, data = "", []
    while True:
        check_request()
        if time.monotonic() >= deadline:
            raise TimeoutError
        line = response.readline(_MAX_STREAM_LINE + 1)
        if not line:
            break
        received += len(line)
        if received > limit or len(line) > _MAX_STREAM_LINE:
            raise HTTPException(502, "AI provider response exceeded the configured byte limit")
        text = line.decode("utf-8").rstrip("\r\n")
        if not text:
            if data:
                yield event, "\n".join(data)
            event, data = "", []
        elif text.startswith(":"):
            continue
        else:
            field, _, value = text.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)
    if data:
        yield event, "\n".join(data)


def post_json_stream(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    accumulator: "StreamAccumulator",
    *,
    settings: Settings | None = None,
    output_tokens: int = 0,
    query: str = "",
) -> dict[str, Any]:
    """POST a streaming chat request and rebuild the provider's non-streaming response.

    The same policy, admission, byte limit and usage accounting as ``post_json`` apply. The
    rebuilt response goes through each adapter's usual validation, so a streamed turn is
    accepted or rejected exactly like a non-streamed one.
    """
    settings = settings or get_settings()
    if not settings.allows_ai_provider("chat", url):
        raise HTTPException(503, "The configured AI provider destination is blocked by policy")
    encoded = encode_provider_payload(payload)
    # The policy check covers the destination; a fixed query (Gemini's alt=sse) is added after.
    request = urllib.request.Request(
        f"{url}?{query}" if query else url,
        data=encoded,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            **headers,
        },
        method="POST",
    )
    try:
        with provider_admission(settings, len(encoded), output_tokens, "chat") as reservation:
            check_request()
            scope = REQUEST_SCOPE.get()
            deadline = time.monotonic() + timeout
            if scope:
                deadline = min(deadline, scope.deadline)
                timeout = min(timeout, max(0.001, scope.deadline - time.monotonic()))
            with _PROVIDER_OPENER.open(request, timeout=timeout) as response:
                for event, data in _server_sent_events(
                    response, reservation.max_response_bytes, deadline
                ):
                    if data == "[DONE]":
                        break
                    value = json.loads(data)
                    if not isinstance(value, dict):
                        raise ValueError("expected an object")
                    accumulator.add(event, value)
            check_request()
            result = accumulator.result()
            reservation.report(result)
            recorder = _USAGE_RECORDER
            if recorder is not None:
                recorder.add("chat", result)
            return result
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        raise HTTPException(502, f"AI provider request failed (HTTP {status})") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(502, "AI provider is unavailable or timed out") from None
    except (ValueError, UnicodeError):
        raise HTTPException(502, "AI provider returned invalid JSON") from None


class StreamAccumulator:
    """Rebuild one provider response from its stream events, passing answer text on."""

    def __init__(self, on_text: TextSink):
        self.on_text = on_text

    def add(self, event: str, data: dict[str, Any]) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    def result(self) -> dict[str, Any]:  # pragma: no cover - abstract
        raise NotImplementedError

    def text(self, value: Any) -> None:
        if isinstance(value, str) and value:
            self.on_text(value)


class OpenAIStream(StreamAccumulator):
    """Chat Completions chunks: content and tool call pieces keyed by index."""

    def __init__(self, on_text: TextSink):
        super().__init__(on_text)
        self.content: list[str] = []
        self.refusal: list[str] = []
        self.calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None

    def add(self, event: str, data: dict[str, Any]) -> None:
        if isinstance(data.get("error"), dict):
            raise HTTPException(502, "AI provider stream reported an error")
        if isinstance(data.get("usage"), dict):
            self.usage = data["usage"]
        for choice in data.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                self.content.append(delta["content"])
                self.text(delta["content"])
            if isinstance(delta.get("refusal"), str):
                self.refusal.append(delta["refusal"])
            for piece in delta.get("tool_calls") or []:
                call = self.calls.setdefault(
                    int(piece["index"]),
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if piece.get("id"):
                    call["id"] = piece["id"]
                if piece.get("type"):
                    call["type"] = piece["type"]
                function = piece.get("function") or {}
                call["function"]["name"] += function.get("name") or ""
                call["function"]["arguments"] += function.get("arguments") or ""
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]

    def result(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": "".join(self.content) or None}
        if self.refusal:
            message["refusal"] = "".join(self.refusal)
        if self.calls:
            message["tool_calls"] = [self.calls[index] for index in sorted(self.calls)]
        response: dict[str, Any] = {
            "choices": [{"index": 0, "message": message, "finish_reason": self.finish_reason}]
        }
        if self.usage is not None:
            response["usage"] = self.usage
        return response


class AnthropicStream(StreamAccumulator):
    """Messages API events: content blocks rebuilt in order, thinking signatures kept."""

    def __init__(self, on_text: TextSink):
        super().__init__(on_text)
        self.message: dict[str, Any] = {}
        self.blocks: dict[int, dict[str, Any]] = {}
        self.inputs: dict[int, list[str]] = {}
        self.usage: dict[str, Any] = {}

    def add(self, event: str, data: dict[str, Any]) -> None:
        kind = data.get("type", event)
        if kind == "error":
            raise HTTPException(502, "AI provider stream reported an error")
        if kind == "message_start":
            self.message = dict(data["message"])
            self.usage.update(self.message.get("usage") or {})
        elif kind == "content_block_start":
            block = dict(data["content_block"])
            index = int(data["index"])
            if block.get("type") == "tool_use":
                self.inputs[index] = []
            self.blocks[index] = block
            self.text(block.get("text") if block.get("type") == "text" else None)
        elif kind == "content_block_delta":
            index = int(data["index"])
            block = self.blocks[index]
            delta = data["delta"]
            match delta.get("type"):
                case "text_delta":
                    block["text"] = block.get("text", "") + delta["text"]
                    self.text(delta["text"])
                case "input_json_delta":
                    self.inputs[index].append(delta["partial_json"])
                case "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + delta["thinking"]
                case "signature_delta":
                    block["signature"] = block.get("signature", "") + delta["signature"]
                case "citations_delta":
                    block.setdefault("citations", []).append(delta["citation"])
        elif kind == "message_delta":
            self.message.update({key: value for key, value in (data.get("delta") or {}).items()})
            self.usage.update(data.get("usage") or {})

    def result(self) -> dict[str, Any]:
        blocks = []
        for index in sorted(self.blocks):
            block = self.blocks[index]
            if index in self.inputs:
                raw = "".join(self.inputs[index])
                block["input"] = json.loads(raw) if raw else {}
            blocks.append(block)
        return {**self.message, "content": blocks, "usage": self.usage}


class GeminiStream(StreamAccumulator):
    """streamGenerateContent chunks: parts appended in order, adjacent plain text merged."""

    def __init__(self, on_text: TextSink):
        super().__init__(on_text)
        self.parts: list[dict[str, Any]] = []
        self.role = "model"
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None

    @staticmethod
    def plain(part: dict[str, Any]) -> bool:
        return set(part) <= {"text", "thought"} and "text" in part

    def add(self, event: str, data: dict[str, Any]) -> None:
        if isinstance(data.get("error"), dict):
            raise HTTPException(502, "AI provider stream reported an error")
        if isinstance(data.get("usageMetadata"), dict):
            self.usage = data["usageMetadata"]
        candidates = data.get("candidates") or []
        if not candidates:
            return
        candidate = candidates[0]
        content = candidate.get("content") or {}
        self.role = content.get("role") or self.role
        for part in content.get("parts") or []:
            part = dict(part)
            if "text" in part and not part.get("thought"):
                self.text(part["text"])
            last = self.parts[-1] if self.parts else None
            if (
                last is not None
                and self.plain(part)
                and self.plain(last)
                and bool(last.get("thought")) == bool(part.get("thought"))
            ):
                last["text"] += part["text"]
            else:
                self.parts.append(part)
        if candidate.get("finishReason"):
            self.finish_reason = candidate["finishReason"]

    def result(self) -> dict[str, Any]:
        response: dict[str, Any] = {
            "candidates": [
                {
                    "finishReason": self.finish_reason,
                    "content": {"role": self.role, "parts": self.parts},
                }
            ]
        }
        if self.usage is not None:
            response["usageMetadata"] = self.usage
        return response


def invalid_response() -> HTTPException:
    return HTTPException(502, "AI provider returned an invalid or incomplete chat response")


def text_result(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise invalid_response()
    return value


class ChatAdapter(Protocol):
    @property
    def availability(self) -> ProviderAvailability: ...

    @property
    def enabled(self) -> bool: ...

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        schema_name: str = "modelryx_structured_output",
        timeout: float | None = None,
        effort: str | None = None,
    ) -> str | dict[str, Any]: ...

    def initial_tool_messages(self, user: str) -> list[dict[str, Any]]: ...

    def tool_turn(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        require_tool: bool,
        timeout: float,
        on_text: TextSink | None = None,
    ) -> ToolTurn: ...

    def tool_result_messages(self, turn: ToolTurn, outputs: list[ToolOutput]) -> list[dict]: ...


class BaseChatAdapter:
    default_base_url = ""

    def __init__(self, settings: Settings):
        self.settings = settings
        # Legacy gateway settings remain the default only for the compatible adapter.
        # Native providers must not accidentally send a legacy gateway key elsewhere.
        compatible = settings.ai_chat_provider == "openai_compatible"
        self.base_url = (
            settings.ai_chat_base_url
            or (settings.ai_gateway_base_url if compatible else None)
            or self.default_base_url
        )
        self.api_key = settings.ai_chat_api_key or (
            settings.ai_gateway_api_key if compatible else None
        )

    @property
    def availability(self) -> ProviderAvailability:
        if not (
            self.base_url
            and self.settings.ai_chat_model
            and (self.api_key or self.settings.ai_chat_provider == "openai_compatible")
        ):
            return "not_configured"
        return "available" if self.settings.allows_ai_provider("chat", self.base_url) else "blocked"

    @property
    def enabled(self) -> bool:
        return self.availability == "available"

    def post(
        self,
        path: str,
        payload: dict,
        headers: dict[str, str],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self.availability == "not_configured":
            raise HTTPException(503, "AI chat provider is not configured")
        return post_json(
            f"{self.base_url.rstrip('/')}/{path.lstrip('/')}",
            payload,
            headers,
            min(timeout, self.settings.ai_request_timeout_seconds)
            if timeout is not None
            else self.settings.ai_request_timeout_seconds,
            settings=self.settings,
            output_tokens=self.settings.ai_chat_max_output_tokens,
        )

    def post_stream(
        self,
        path: str,
        payload: dict,
        headers: dict[str, str],
        timeout: float,
        accumulator: StreamAccumulator,
        query: str = "",
    ) -> dict[str, Any]:
        if self.availability == "not_configured":
            raise HTTPException(503, "AI chat provider is not configured")
        return post_json_stream(
            f"{self.base_url.rstrip('/')}/{path.lstrip('/')}",
            payload,
            headers,
            min(timeout, self.settings.ai_request_timeout_seconds),
            accumulator,
            settings=self.settings,
            output_tokens=self.settings.ai_chat_max_output_tokens,
            query=query,
        )

    def streams(self, on_text: TextSink | None) -> bool:
        """Stream this turn only when someone is listening and streaming is on."""
        return on_text is not None and self.settings.ai_chat_streaming_enabled

    def initial_tool_messages(self, user: str) -> list[dict[str, Any]]:
        return [{"role": "user", "content": user}]


class OpenAIChatAdapter(BaseChatAdapter):
    default_base_url = "https://api.openai.com/v1"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        if settings.ai_chat_provider == "openai_compatible" and not (
            settings.ai_chat_base_url or settings.ai_gateway_base_url
        ):
            self.base_url = ""  # Preserve the legacy opt-in behavior.

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        schema_name: str = "modelryx_structured_output",
        timeout: float | None = None,
        effort: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.settings.ai_chat_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.settings.ai_chat_provider == "openai_compatible":
            payload["temperature"] = 0
            payload["max_tokens"] = self.settings.ai_chat_max_output_tokens
        else:
            # Reasoning models do not universally accept temperature or max_tokens.
            payload["max_completion_tokens"] = self.settings.ai_chat_max_output_tokens
        if schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                # Existing domain schemas contain optional/defaulted fields and
                # open metadata objects outside OpenAI's strict schema subset.
                # Preserve legacy gateway behavior; validate native output locally.
                "json_schema": {
                    "name": schema_name,
                    "strict": self.settings.ai_chat_provider == "openai_compatible",
                    "schema": schema,
                },
            }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = self.post("chat/completions", payload, headers, timeout)
        try:
            choice = response["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise invalid_response()
            if choice["message"].get("refusal"):
                raise invalid_response()
            return text_result(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, AttributeError):
            raise invalid_response() from None

    def tool_turn(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        require_tool: bool,
        timeout: float,
        on_text: TextSink | None = None,
    ) -> ToolTurn:
        payload = {
            "model": self.settings.ai_chat_model,
            "messages": [{"role": "system", "content": system}, *messages],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                        "strict": False,
                    },
                }
                for tool in tools
            ],
            "tool_choice": "required" if require_tool else "auto",
            "parallel_tool_calls": False,
            (
                "max_tokens"
                if self.settings.ai_chat_provider == "openai_compatible"
                else "max_completion_tokens"
            ): self.settings.ai_chat_max_output_tokens,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        if self.streams(on_text):
            payload["stream"] = True
            if self.settings.ai_chat_provider == "openai":
                # Compatible gateways may reject stream_options; usage is then unreported.
                payload["stream_options"] = {"include_usage": True}
            response = self.post_stream(
                "chat/completions", payload, headers, timeout, OpenAIStream(on_text)
            )
        else:
            response = self.post("chat/completions", payload, headers, timeout)
        try:
            choice = response["choices"][0]
            message = choice["message"]
            if message.get("refusal") or choice["finish_reason"] not in {"stop", "tool_calls"}:
                raise invalid_response()
            calls = [
                ToolCall(
                    id=call["id"],
                    name=call["function"]["name"],
                    arguments=json.loads(call["function"]["arguments"]),
                )
                for call in message.get("tool_calls", [])
            ]
            finished_with_calls = choice["finish_reason"] == "tool_calls" or (
                # Some local OpenAI-compatible servers (older Ollama and llama.cpp builds,
                # some vLLM parsers) finish a tool call turn with "stop". The calls are
                # still validated below; native OpenAI keeps the strict pairing.
                calls
                and choice["finish_reason"] == "stop"
                and self.settings.ai_chat_provider == "openai_compatible"
            )
            if bool(calls) != bool(finished_with_calls):
                raise invalid_response()
            text = message.get("content") or ""
            if not isinstance(text, str) or (not calls and not text.strip()):
                raise invalid_response()
            # Keep only protocol fields, never provider-generated roles.
            native = {"role": "assistant", "content": text or None}
            if calls:
                native["tool_calls"] = message["tool_calls"]
            return ToolTurn(text, calls, native)
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, ValidationError):
            raise invalid_response() from None

    def tool_result_messages(self, turn: ToolTurn, outputs: list[ToolOutput]) -> list[dict]:
        return [
            turn.message,
            *[
                {
                    "role": "tool",
                    "tool_call_id": output.call.id,
                    "content": json.dumps(output.result, allow_nan=False),
                }
                for output in outputs
            ],
        ]


_CLAUDE_MODEL = re.compile(
    r"claude-(opus|sonnet|haiku|fable|mythos)-(\d{1,2})(?:-(\d{1,2}))?(?!\d)", re.I
)


def claude_forced_tool_choice_supported(model: str) -> bool:
    """Whether a Claude model accepts tool_choice ``any``/``tool``.

    Claude Opus 5.5, Sonnet 5.5, Fable 5.1+ and Mythos 5.1+ reject forced tool use with a 400,
    and later models are assumed to follow them. ``auto`` works on every model, so an unknown
    newer model loses only the guarantee of a first tool call, never the request.
    """
    match = _CLAUDE_MODEL.search(model)
    if match is None:
        return True
    family = match.group(1).lower()
    version = (int(match.group(2)), int(match.group(3) or 0))
    if family in {"fable", "mythos"}:
        return version < (5, 1)
    return version < (5, 5)


def claude_effort_supported(model: str) -> bool:
    """Whether a Claude model accepts ``output_config.effort`` (Opus 4.5+, Sonnet 4.6+,
    Haiku 5+, Fable, Mythos). Unknown names get no effort, so the request never fails on it."""
    match = _CLAUDE_MODEL.search(model)
    if match is None:
        return False
    family = match.group(1).lower()
    version = (int(match.group(2)), int(match.group(3) or 0))
    minimum = {"opus": (4, 5), "sonnet": (4, 6), "haiku": (5, 0)}.get(family, (0, 0))
    return version >= minimum


# Sent on every turn when tool use cannot be forced, so the system prompt stays identical
# across a conversation (models with preserved thinking check that history is append-only).
REQUIRE_TOOL_INSTRUCTION = (
    "\nCall a registered tool before stating any engineering fact. Answer without a tool "
    "only to explain that a request is unsupported or to ask for clarification."
)


class AnthropicChatAdapter(BaseChatAdapter):
    default_base_url = "https://api.anthropic.com/v1"

    @property
    def forced_tool_choice(self) -> bool:
        configured = self.settings.ai_chat_forced_tool_choice
        if configured != "auto":
            return configured == "always"
        return claude_forced_tool_choice_supported(self.settings.ai_chat_model)

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        schema_name: str = "modelryx_structured_output",
        timeout: float | None = None,
        effort: str | None = None,
    ) -> str | dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.settings.ai_chat_model,
            "max_tokens": self.settings.ai_chat_max_output_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if effort and claude_effort_supported(self.settings.ai_chat_model):
            # Less thinking for short, well-specified jobs such as search interpretation.
            payload["output_config"] = {"effort": effort}
        if schema is not None:
            # A forced synthetic tool returns data only; it is never executed.
            payload["tools"] = [
                {
                    "name": schema_name,
                    "description": "Return the requested structured result.",
                    "input_schema": schema,
                }
            ]
            if self.forced_tool_choice:
                payload["tool_choice"] = {
                    "type": "tool",
                    "name": schema_name,
                    "disable_parallel_tool_use": True,
                }
            else:
                payload["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
                payload["system"] = (
                    f"{system}\nReturn the result only by calling the {schema_name} tool once."
                )
        response = self.post(
            "messages",
            payload,
            {
                "x-api-key": self.api_key or "",
                "anthropic-version": "2023-06-01",
            },
            timeout,
        )
        try:
            if response.get("stop_reason") != ("tool_use" if schema is not None else "end_turn"):
                raise invalid_response()
            blocks = response["content"]
            if schema is not None:
                calls = [block for block in blocks if block["type"] == "tool_use"]
                if len(calls) != 1 or calls[0]["name"] != schema_name:
                    raise invalid_response()
                result = calls[0]["input"]
                if not isinstance(result, dict):
                    raise invalid_response()
                return result
            return text_result("".join(b["text"] for b in blocks if b["type"] == "text"))
        except (KeyError, IndexError, TypeError, AttributeError):
            raise invalid_response() from None

    def tool_turn(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        require_tool: bool,
        timeout: float,
        on_text: TextSink | None = None,
    ) -> ToolTurn:
        forced = require_tool and self.forced_tool_choice
        if not self.forced_tool_choice:
            system += REQUIRE_TOOL_INSTRUCTION
        payload: dict[str, Any] = {
            "model": self.settings.ai_chat_model,
            "system": system,
            "messages": messages,
            "max_tokens": self.settings.ai_chat_max_output_tokens,
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                }
                for tool in tools
            ],
            "tool_choice": {
                "type": "any" if forced else "auto",
                "disable_parallel_tool_use": True,
            },
        }
        headers = {"x-api-key": self.api_key or "", "anthropic-version": "2023-06-01"}
        if self.streams(on_text):
            payload["stream"] = True
            response = self.post_stream(
                "messages", payload, headers, timeout, AnthropicStream(on_text)
            )
        else:
            response = self.post("messages", payload, headers, timeout)
        try:
            blocks = response["content"]
            calls = [
                ToolCall(id=block["id"], name=block["name"], arguments=block["input"])
                for block in blocks
                if block["type"] == "tool_use"
            ]
            if response["stop_reason"] != ("tool_use" if calls else "end_turn"):
                raise invalid_response()
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            if not calls and not text.strip():
                raise invalid_response()
            return ToolTurn(text, calls, {"role": "assistant", "content": blocks})
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, ValidationError):
            raise invalid_response() from None

    def tool_result_messages(self, turn: ToolTurn, outputs: list[ToolOutput]) -> list[dict]:
        return [
            turn.message,
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": output.call.id,
                        "content": json.dumps(output.result, allow_nan=False),
                        "is_error": output.is_error,
                    }
                    for output in outputs
                ],
            },
        ]


# Value constraints Gemini's constrained decoding turns into too many states ("The specified
# schema produces a constraint that has too many states for serving"). They are dropped from
# the schema sent to Gemini only; AiGateway.structured_chat still validates the answer
# against the full schema.
_GEMINI_DROPPED_SCHEMA_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minProperties",
        "maxProperties",
        "title",
        "default",
    }
)
# Schemas Gemini refused even after simplification; later requests use JSON mode with the
# schema in the instructions instead, so each one costs a single provider call.
_GEMINI_REJECTED_SCHEMAS: set[str] = set()
_NAMED_SUBSCHEMAS = frozenset({"properties", "$defs", "definitions", "patternProperties"})
_GEMINI_SCHEMA_LOCK = threading.Lock()


def gemini_response_schema(schema: Any) -> Any:
    """Return ``schema`` without the value constraints Gemini cannot serve."""
    if isinstance(schema, dict):
        simplified: dict[str, Any] = {}
        for key, value in schema.items():
            if key in _NAMED_SUBSCHEMAS and isinstance(value, dict):
                # Keys here are property or definition names, which are kept as they are.
                simplified[key] = {name: gemini_response_schema(sub) for name, sub in value.items()}
            elif key not in _GEMINI_DROPPED_SCHEMA_KEYWORDS:
                simplified[key] = gemini_response_schema(value)
        return simplified
    if isinstance(schema, list):
        return [gemini_response_schema(value) for value in schema]
    return schema


def _schema_key(schema: dict[str, Any]) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


class GeminiChatAdapter(BaseChatAdapter):
    default_base_url = "https://generativelanguage.googleapis.com/v1beta"

    def complete(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        schema_name: str = "modelryx_structured_output",
        timeout: float | None = None,
        effort: str | None = None,
    ) -> str:
        if schema is None:
            response = self._generate(system, user, None, timeout)
        else:
            key = _schema_key(schema)
            with _GEMINI_SCHEMA_LOCK:
                rejected = key in _GEMINI_REJECTED_SCHEMAS
            if rejected:
                response = self._generate_json_mode(system, user, schema, timeout)
            else:
                try:
                    response = self._generate(system, user, gemini_response_schema(schema), timeout)
                except HTTPException as exc:
                    if "(HTTP 400)" not in str(exc.detail):
                        raise
                    # Gemini rejects schemas it cannot compile (too many states). Ask for
                    # plain JSON with the schema in the instructions; the gateway validates.
                    with _GEMINI_SCHEMA_LOCK:
                        _GEMINI_REJECTED_SCHEMAS.add(key)
                    response = self._generate_json_mode(system, user, schema, timeout)
        try:
            candidate = response["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise invalid_response()
            return text_result(
                "".join(
                    part["text"]
                    for part in candidate["content"]["parts"]
                    if "text" in part and not part.get("thought")
                )
            )
        except (KeyError, IndexError, TypeError, AttributeError):
            raise invalid_response() from None

    def _generate(
        self,
        system: str,
        user: str,
        response_schema: dict[str, Any] | None,
        timeout: float | None,
        *,
        json_mode: bool = False,
    ) -> dict[str, Any]:
        generation: dict[str, Any] = {
            "maxOutputTokens": self.settings.ai_chat_max_output_tokens,
        }
        if response_schema is not None:
            generation.update(
                responseMimeType="application/json", responseJsonSchema=response_schema
            )
        elif json_mode:
            generation["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": generation,
        }
        model = urllib.parse.quote(self.settings.ai_chat_model.removeprefix("models/"), safe="")
        return self.post(
            f"models/{model}:generateContent",
            payload,
            {
                "x-goog-api-key": self.api_key or "",
            },
            timeout,
        )

    def _generate_json_mode(
        self, system: str, user: str, schema: dict[str, Any], timeout: float | None
    ) -> dict[str, Any]:
        instructions = (
            f"{system}\n\nReturn only a JSON object that matches this JSON Schema:\n"
            f"{json.dumps(gemini_response_schema(schema), separators=(',', ':'))}"
        )
        return self._generate(instructions, user, None, timeout, json_mode=True)

    def initial_tool_messages(self, user: str) -> list[dict[str, Any]]:
        return [{"role": "user", "parts": [{"text": user}]}]

    def tool_turn(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        require_tool: bool,
        timeout: float,
        on_text: TextSink | None = None,
    ) -> ToolTurn:
        model = urllib.parse.quote(self.settings.ai_chat_model.removeprefix("models/"), safe="")
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": messages,
            "generationConfig": {"maxOutputTokens": self.settings.ai_chat_max_output_tokens},
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parametersJsonSchema": tool.parameters,
                        }
                        for tool in tools
                    ]
                }
            ],
            "toolConfig": {"functionCallingConfig": {"mode": "ANY" if require_tool else "AUTO"}},
        }
        headers = {"x-goog-api-key": self.api_key or ""}
        if self.streams(on_text):
            response = self.post_stream(
                f"models/{model}:streamGenerateContent",
                payload,
                headers,
                timeout,
                GeminiStream(on_text),
                query="alt=sse",
            )
        else:
            response = self.post(f"models/{model}:generateContent", payload, headers, timeout)
        try:
            candidate = response["candidates"][0]
            if candidate["finishReason"] != "STOP":
                raise invalid_response()
            content = candidate["content"]
            calls = []
            for part in content["parts"]:
                if "functionCall" in part:
                    call = part["functionCall"]
                    calls.append(
                        ToolCall(
                            id=call.get("id") or f"gemini-{uuid.uuid4().hex}",
                            name=call["name"],
                            arguments=call.get("args", {}),
                        )
                    )
            text = "".join(
                p["text"] for p in content["parts"] if "text" in p and not p.get("thought")
            )
            if not calls and not text.strip():
                raise invalid_response()
            return ToolTurn(text, calls, {**content, "role": "model"})
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, ValidationError):
            raise invalid_response() from None

    def tool_result_messages(self, turn: ToolTurn, outputs: list[ToolOutput]) -> list[dict]:
        parts = []
        native_calls = [p["functionCall"] for p in turn.message["parts"] if "functionCall" in p]
        for output, native in zip(outputs, native_calls, strict=True):
            result = {"name": output.call.name, "response": output.result}
            if native.get("id"):
                result["id"] = native["id"]
            parts.append({"functionResponse": result})
        return [turn.message, {"role": "user", "parts": parts}]


def create_chat_adapter(settings: Settings) -> ChatAdapter:
    adapters = {
        "openai_compatible": OpenAIChatAdapter,
        "openai": OpenAIChatAdapter,
        "anthropic": AnthropicChatAdapter,
        "gemini": GeminiChatAdapter,
    }
    return adapters[settings.ai_chat_provider](settings)
