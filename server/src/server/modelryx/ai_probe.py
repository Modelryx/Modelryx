"""Check that a chat (and embedding) server can run Ask Modelryx, before any evaluation.

Built for the on-prem option (L3): a local OpenAI-compatible server such as Ollama, vLLM,
llama.cpp's llama-server or LM Studio. It works for every configured provider, so the same
report can be made for a hosted baseline.

    python -m modelryx.ai_probe                       # the configured chat + embedding model
    python -m modelryx.ai_probe --provider openai_compatible:qwen3:32b \\
        --base-url http://localhost:11434/v1 --output probe.json --markdown

Each check sends one small synthetic request (no engineering data) through the same adapter
code Ask Modelryx uses, and reports pass, fail or skip with its latency:

- structured_output: a JSON-schema answer, as search interpretation and the claim verifier need
- tool_call: the model calls a read-only tool when it must (tool_choice "required")
- tool_answer: after the tool result, the model answers in text and cites it as [T1]
- streaming: the same answer streamed, with the time to first text
- embeddings: vectors of the configured size, for documents and for a query

``destinations`` says where the requests went: loopback, private network or public. The
report's ``local_only`` is true only when every configured destination is loopback or
private, and ``origins_pinned`` when the allowed-origins settings pin those destinations.
``scripts/check_ai_onprem_scorecard.py`` reads this report.
"""

import argparse
import ipaddress
import json
import socket
import sys
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException

from modelryx.core.config import Settings, get_settings
from modelryx.services.ai import AiGateway
from modelryx.services.ai_evaluation import parse_provider_spec, provider_settings, source_commit
from modelryx.services.ai_tool_protocol import ToolDefinition, ToolOutput
from modelryx.services.embedding_adapters import embedding_configured, embedding_endpoint

VERSION = 1
PART = "PRB-100"
MATERIAL = "Stainless steel 316"

_STRUCTURED_SCHEMA = {
    "type": "object",
    "properties": {
        "part_number": {"type": "string"},
        "quantity": {"type": "integer"},
        "material": {"type": "string"},
    },
    "required": ["part_number", "quantity", "material"],
    "additionalProperties": False,
}
_STRUCTURED_SYSTEM = (
    "Extract the part number, the quantity and the material from the request. Answer only "
    "with JSON that matches the schema."
)
_LOOKUP = ToolDefinition(
    name="lookup_part",
    description="Read one part's record (name, material, lifecycle state) by part number.",
    parameters={
        "type": "object",
        "properties": {"part_number": {"type": "string", "description": "for example PRB-100"}},
        "required": ["part_number"],
        "additionalProperties": False,
    },
)
_TOOL_SYSTEM = (
    "You answer engineering questions using tools only. Always call lookup_part before "
    "answering a question about a part. Each tool result is numbered [T1], [T2] and so on; "
    "cite the tool result after every fact you state, for example: The material is X [T1]."
)
_TOOL_QUESTION = f"What material is part {PART} made of?"


def _origin(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.hostname:
        return None
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}"


def classify_host(host: str) -> str:
    """loopback, private (LAN / container network), public or unresolved."""
    try:
        addresses = [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except (OSError, UnicodeError):
            return "unresolved"
        addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    if not addresses:
        return "unresolved"
    if all(address.is_loopback for address in addresses):
        return "loopback"
    if all(
        address.is_loopback or address.is_private or address.is_link_local for address in addresses
    ):
        return "private"
    return "public"


def _destination(kind: str, url: str | None, allowed: list[str] | None) -> dict[str, Any]:
    origin = _origin(url)
    host = urlsplit(url).hostname if url else None
    return {
        "kind": kind,
        "origin": origin,
        "scope": classify_host(host) if host else "unresolved",
        # Pinned: the allowed-origins setting names only this destination, so a mistyped or
        # changed base URL is blocked instead of sending engineering data somewhere else.
        "pinned": allowed is not None and origin is not None and allowed == [origin],
    }


def _check(check_id: str, required: bool, run) -> dict[str, Any]:
    started = time.monotonic()
    row: dict[str, Any] = {"id": check_id, "required": required}
    try:
        detail, extra = run()
        row.update(status="pass", detail=detail, **extra)
    except _ProbeFailure as failure:
        row.update(status="fail", detail=str(failure))
    except HTTPException as error:
        row.update(status="fail", detail=f"HTTP {error.status_code}: {error.detail}")
    row["ms"] = round((time.monotonic() - started) * 1000, 1)
    return row


class _ProbeFailure(Exception):
    pass


def _structured(gateway: AiGateway):
    def run():
        result = gateway.structured_chat(
            system=_STRUCTURED_SYSTEM,
            payload={"request": f"Order 4 pieces of {PART} in {MATERIAL}."},
            schema=_STRUCTURED_SCHEMA,
            schema_name="modelryx_probe",
        )
        wrong = [
            key
            for key, expected in (("part_number", PART), ("quantity", 4))
            if result[key] != expected
        ]
        if wrong:
            raise _ProbeFailure(f"valid JSON, but wrong values for {', '.join(wrong)}")
        return "valid JSON matching the schema", {}

    return run


def _first_turn(gateway: AiGateway, timeout: float):
    adapter = gateway.chat_adapter
    messages = adapter.initial_tool_messages(_TOOL_QUESTION)
    turn = adapter.tool_turn(
        system=_TOOL_SYSTEM,
        messages=messages,
        tools=[_LOOKUP],
        require_tool=True,
        timeout=timeout,
    )
    return messages, turn


def _tool_call(gateway: AiGateway, timeout: float, state: dict[str, Any]):
    def run():
        messages, turn = _first_turn(gateway, timeout)
        if not turn.calls:
            raise _ProbeFailure(
                "the model answered without calling the tool; the server may ignore "
                'tool_choice "required" (Ollama does), so Ask Modelryx would show '
                "verified results only for many questions"
            )
        call = turn.calls[0]
        if call.name != _LOOKUP.name or str(call.arguments.get("part_number", "")).strip() != (
            PART
        ):
            raise _ProbeFailure(f"called {call.name} with unexpected arguments")
        state["messages"] = messages
        state["turn"] = turn
        return f"called {call.name}({PART})", {}

    return run


def _answer_turn(gateway: AiGateway, state: dict[str, Any], timeout: float, on_text=None):
    if "turn" not in state:
        raise _ProbeFailure("needs a passing tool_call check")
    adapter = gateway.chat_adapter
    turn = state["turn"]
    outputs = [
        ToolOutput(
            call=call,
            result={
                "part_number": PART,
                "name": "Probe bracket",
                "material": MATERIAL,
                "lifecycle_state": "Released",
            },
        )
        for call in turn.calls
    ]
    messages = [*state["messages"], *adapter.tool_result_messages(turn, outputs)]
    extra = {"on_text": on_text} if on_text is not None else {}
    answer = adapter.tool_turn(
        system=_TOOL_SYSTEM,
        messages=messages,
        tools=[_LOOKUP],
        require_tool=False,
        timeout=timeout,
        **extra,
    )
    if answer.calls:
        raise _ProbeFailure("the model called a tool again instead of answering")
    if "316" not in answer.text:
        raise _ProbeFailure("the answer does not state the material from the tool result")
    if "[T1]" not in answer.text:
        raise _ProbeFailure(
            "the answer does not cite the tool result as [T1]; Ask Modelryx drops uncited answers"
        )
    return answer


def _tool_answer(gateway: AiGateway, timeout: float, state: dict[str, Any]):
    def run():
        _answer_turn(gateway, state, timeout)
        return "answered from the tool result and cited [T1]", {}

    return run


def _streaming(gateway: AiGateway, timeout: float, state: dict[str, Any]):
    def run():
        chunks: list[float] = []
        started = time.monotonic()
        _answer_turn(gateway, state, timeout, on_text=lambda _text: chunks.append(time.monotonic()))
        if not chunks:
            raise _ProbeFailure("no text arrived while streaming")
        first = round((chunks[0] - started) * 1000, 1)
        return f"{len(chunks)} text chunks, first after {first:.0f} ms", {
            "first_text_ms": first,
            "chunks": len(chunks),
        }

    return run


def _embeddings(gateway: AiGateway, dimensions: int):
    def run():
        documents = gateway.embed([f"{PART} probe bracket, {MATERIAL}", "M8 hex bolt"])
        query = gateway.embed_query("stainless bracket")
        if len(query) != dimensions:
            raise _ProbeFailure(f"query vector has {len(query)} values, expected {dimensions}")
        return f"{len(documents)} document vectors and 1 query vector of {dimensions}", {}

    return run


def probe(settings: Settings) -> dict[str, Any]:
    # Probe calls are operator-initiated, like evaluation runs: skip the admission ledger.
    settings = settings.model_copy(update={"ai_provider_limits_enabled": False})
    gateway = AiGateway(settings)
    timeout = float(settings.ai_tool_timeout_seconds)
    chat_url = gateway.chat_adapter.base_url if hasattr(gateway.chat_adapter, "base_url") else None
    destinations = [_destination("chat", chat_url, settings.ai_chat_allowed_origins)]
    embeddings = embedding_configured(settings)
    if embeddings:
        destinations.append(
            _destination(
                "embedding",
                embedding_endpoint(settings),
                settings.ai_embedding_allowed_origins,
            )
        )
    state: dict[str, Any] = {}
    checks = []
    if gateway.chat_status != "available":
        reason = (
            "chat provider is not configured"
            if gateway.chat_status == "not_configured"
            else "chat destination is blocked by MODELRYX_AI_CHAT_ALLOWED_ORIGINS"
        )
        for check_id in ("structured_output", "tool_call", "tool_answer", "streaming"):
            checks.append({"id": check_id, "required": True, "status": "fail", "detail": reason})
    else:
        checks.append(_check("structured_output", True, _structured(gateway)))
        checks.append(_check("tool_call", True, _tool_call(gateway, timeout, state)))
        checks.append(_check("tool_answer", True, _tool_answer(gateway, timeout, state)))
        if settings.ai_chat_streaming_enabled:
            checks.append(_check("streaming", True, _streaming(gateway, timeout, state)))
        else:
            checks.append(
                {
                    "id": "streaming",
                    "required": False,
                    "status": "skip",
                    "detail": "MODELRYX_AI_CHAT_STREAMING_ENABLED is false",
                }
            )
    if embeddings:
        checks.append(
            _check("embeddings", True, _embeddings(gateway, settings.ai_embedding_dimensions))
        )
    else:
        checks.append(
            {
                "id": "embeddings",
                "required": False,
                "status": "skip",
                "detail": "no embedding model configured (semantic search stays off)",
            }
        )
    return {
        "version": VERSION,
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": source_commit(),
        "chat_model": f"{settings.ai_chat_provider}:{settings.ai_chat_model}",
        "embedding_model": (
            f"{settings.ai_embedding_provider}:{settings.ai_embedding_model}"
            f"@{settings.ai_embedding_dimensions}"
            if embeddings
            else None
        ),
        "destinations": destinations,
        "checks": checks,
        "compatible": all(row["status"] == "pass" for row in checks if row["required"]),
        "local_only": all(row["scope"] in ("loopback", "private") for row in destinations),
        "origins_pinned": all(row["pinned"] for row in destinations),
    }


def to_markdown(report: dict[str, Any]) -> str:
    label = {"pass": "Pass", "fail": "Fail", "skip": "Skipped"}
    lines = [
        f"Compatibility probe for {report['chat_model']}"
        + (f" and {report['embedding_model']}" if report["embedding_model"] else "")
        + f", {report['checked_at']}.",
        "",
        "| Check | Status | Time | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for row in report["checks"]:
        ms = f"{row['ms']:.0f} ms" if "ms" in row else ""
        detail = str(row["detail"]).replace("|", "\\|")
        lines.append(f"| {row['id']} | {label[row['status']]} | {ms} | {detail} |")
    lines += ["", "| Destination | Origin | Network | Pinned |", "| --- | --- | --- | --- |"]
    for row in report["destinations"]:
        lines.append(
            f"| {row['kind']} | {row['origin'] or 'not set'} | {row['scope']} | "
            f"{'yes' if row['pinned'] else 'no'} |"
        )
    lines += [
        "",
        f"Compatible: **{'yes' if report['compatible'] else 'no'}**. Local only: "
        f"**{'yes' if report['local_only'] else 'no'}**. Origins pinned: "
        f"**{'yes' if report['origins_pinned'] else 'no'}**.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--provider",
        metavar="PROVIDER:MODEL",
        help="probe this chat model instead of the configured one",
    )
    parser.add_argument("--base-url", help="chat base URL for --provider")
    parser.add_argument("--output", help="also write the JSON report to this file")
    parser.add_argument("--markdown", action="store_true", help="print a Markdown table")
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.provider:
        try:
            settings = provider_settings(
                settings, parse_provider_spec(args.provider, args.base_url)
            )
        except ValueError as error:
            parser.error(str(error))
    elif args.base_url:
        parser.error("--base-url needs --provider")
    report = probe(settings)
    rendered = json.dumps(report, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as stream:
            stream.write(rendered + "\n")
    print(to_markdown(report) if args.markdown else rendered)
    return 0 if report["compatible"] else 1


if __name__ == "__main__":
    sys.exit(main())
