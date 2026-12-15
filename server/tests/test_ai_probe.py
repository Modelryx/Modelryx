"""The on-prem compatibility probe (L3) against a fake local OpenAI-compatible server."""

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import HTTPException
from modelryx import ai_probe
from modelryx.core.config import Settings
from modelryx.services.ai_adapters import OpenAIChatAdapter
from modelryx.services.ai_tool_protocol import ToolDefinition

ANSWER = "Part PRB-100 is made of Stainless steel 316 [T1]."


class FakeLocalServer:
    """Mimics Ollama's /v1/chat/completions and /api/embed closely enough for the probe.

    ``tool_finish`` is the finish_reason sent with tool calls ("stop" like older Ollama
    and llama.cpp builds); ``ignores_tools`` answers in text even when a tool is required,
    as a model on a server that ignores tool_choice can.
    """

    def __init__(self, *, tool_finish="tool_calls", ignores_tools=False, cite=True, dims=16):
        self.tool_finish = tool_finish
        self.ignores_tools = ignores_tools
        self.cite = cite
        self.dims = dims
        self.requests: list[tuple[str, dict]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):  # noqa: N802 - http.server naming
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((self.path, body))
                if self.path == "/api/embed":
                    vectors = [[0.1] * fake.dims for _ in body["input"]]
                    return self.send_json({"embeddings": vectors})
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return None
                return fake.chat(self, body)

            def send_json(self, value):
                data = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def chat(self, handler, body):
        if "response_format" in body:
            content = json.dumps(
                {"part_number": "PRB-100", "quantity": 4, "material": "Stainless steel 316"}
            )
            return handler.send_json(
                {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
            )
        answered = body["messages"][-1]["role"] == "tool"
        if answered or self.ignores_tools:
            text = ANSWER if self.cite else ANSWER.replace(" [T1]", "")
            if body.get("stream"):
                return self.stream(handler, text)
            return handler.send_json(
                {"choices": [{"finish_reason": "stop", "message": {"content": text}}]}
            )
        call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "lookup_part", "arguments": '{"part_number":"PRB-100"}'},
        }
        return handler.send_json(
            {
                "choices": [
                    {
                        "finish_reason": self.tool_finish,
                        "message": {"content": "", "tool_calls": [call]},
                    }
                ]
            }
        )

    @staticmethod
    def stream(handler, text):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        for piece in (text[:10], text[10:]):
            chunk = {"choices": [{"index": 0, "delta": {"content": piece}}]}
            handler.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        done = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        handler.wfile.write(f"data: {json.dumps(done)}\n\ndata: [DONE]\n\n".encode())

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def local_settings(server, **kwargs):
    values = {
        "ai_chat_provider": "openai_compatible",
        "ai_chat_base_url": f"{server.origin}/v1",
        "ai_chat_model": "qwen3:8b",
        "ai_chat_allowed_origins": [server.origin],
        "ai_embedding_provider": "ollama",
        "ai_embedding_base_url": server.origin,
        "ai_embedding_model": "nomic-embed-text",
        "ai_embedding_dimensions": server.dims,
        "ai_embedding_allowed_origins": [server.origin],
        **kwargs,
    }
    return Settings(_env_file=None, **values)


def by_id(report):
    return {row["id"]: row for row in report["checks"]}


def test_probe_passes_against_a_compatible_local_server():
    with FakeLocalServer() as server:
        report = ai_probe.probe(local_settings(server))
    checks = by_id(report)
    assert report["compatible"] is True
    assert report["local_only"] is True
    assert report["origins_pinned"] is True
    assert [row["status"] for row in report["checks"]] == ["pass"] * 5
    assert checks["streaming"]["chunks"] == 2
    assert checks["streaming"]["first_text_ms"] >= 0
    assert report["chat_model"] == "openai_compatible:qwen3:8b"
    assert report["embedding_model"] == "ollama:nomic-embed-text@16"
    assert {row["scope"] for row in report["destinations"]} == {"loopback"}
    # The probe sends only its own synthetic text, never engineering data.
    sent = json.dumps([body for _, body in server.requests])
    assert "PRB-100" in sent
    chat = [body for path, body in server.requests if path == "/v1/chat/completions"]
    assert chat[1]["tool_choice"] == "required"
    assert chat[1]["parallel_tool_calls"] is False
    markdown = ai_probe.to_markdown(report)
    assert "| tool_call | Pass |" in markdown
    assert "Compatible: **yes**" in markdown


def test_probe_accepts_tool_calls_finished_with_stop():
    with FakeLocalServer(tool_finish="stop") as server:
        report = ai_probe.probe(local_settings(server))
    assert report["compatible"] is True


def test_probe_explains_a_server_that_ignores_required_tools():
    with FakeLocalServer(ignores_tools=True) as server:
        report = ai_probe.probe(local_settings(server))
    checks = by_id(report)
    assert report["compatible"] is False
    assert checks["tool_call"]["status"] == "fail"
    assert "tool_choice" in checks["tool_call"]["detail"]
    assert checks["tool_answer"]["detail"] == "needs a passing tool_call check"
    assert checks["structured_output"]["status"] == "pass"


def test_probe_fails_an_answer_without_citations():
    with FakeLocalServer(cite=False) as server:
        report = ai_probe.probe(local_settings(server))
    checks = by_id(report)
    assert checks["tool_answer"]["status"] == "fail"
    assert "[T1]" in checks["tool_answer"]["detail"]


def test_probe_checks_embedding_dimensions():
    with FakeLocalServer(dims=16) as server:
        report = ai_probe.probe(local_settings(server, ai_embedding_dimensions=32))
    checks = by_id(report)
    assert checks["embeddings"]["status"] == "fail"
    assert report["compatible"] is False


def test_probe_skips_optional_checks_and_reports_unpinned_origins():
    with FakeLocalServer() as server:
        report = ai_probe.probe(
            local_settings(
                server,
                ai_embedding_model="",
                ai_chat_allowed_origins=None,
                ai_chat_streaming_enabled=False,
            )
        )
    checks = by_id(report)
    assert checks["embeddings"]["status"] == "skip"
    assert checks["streaming"]["status"] == "skip"
    assert report["compatible"] is True
    assert report["origins_pinned"] is False
    assert report["embedding_model"] is None


def test_probe_reports_a_blocked_or_missing_chat_provider():
    blocked = Settings(
        _env_file=None,
        ai_chat_base_url="http://127.0.0.1:9/v1",
        ai_chat_model="m",
        ai_chat_allowed_origins=["http://127.0.0.1:8"],
    )
    report = ai_probe.probe(blocked)
    assert report["compatible"] is False
    assert "blocked" in by_id(report)["structured_output"]["detail"]
    missing = ai_probe.probe(Settings(_env_file=None))
    assert "not configured" in by_id(missing)["tool_call"]["detail"]


def test_probe_reports_an_unreachable_server():
    report = ai_probe.probe(
        Settings(_env_file=None, ai_chat_base_url="http://127.0.0.1:9/v1", ai_chat_model="m")
    )
    assert by_id(report)["structured_output"]["detail"].startswith("HTTP 502")


@pytest.mark.parametrize(
    ("host", "scope"),
    [
        ("127.0.0.1", "loopback"),
        ("localhost", "loopback"),
        ("[::1]", "loopback"),
        ("10.1.2.3", "private"),
        ("192.168.0.20", "private"),
        ("8.8.8.8", "public"),
        ("name.invalid", "unresolved"),
    ],
)
def test_classify_host(host, scope):
    assert ai_probe.classify_host(host) == scope


def test_main_writes_the_report_and_exits_by_compatibility(tmp_path, monkeypatch, capsys):
    with FakeLocalServer() as server:
        monkeypatch.setattr(ai_probe, "get_settings", lambda: local_settings(server))
        output = tmp_path / "probe.json"
        assert ai_probe.main(["--output", str(output), "--markdown"]) == 0
    assert json.loads(output.read_text())["compatible"] is True
    assert "Compatible: **yes**" in capsys.readouterr().out
    monkeypatch.setattr(ai_probe, "get_settings", lambda: Settings(_env_file=None))
    assert ai_probe.main([]) == 1
    with pytest.raises(SystemExit):
        ai_probe.main(["--base-url", "http://127.0.0.1:1/v1"])


TOOL = ToolDefinition("lookup_part", "Read a part", {"type": "object", "properties": {}})


def _turn(monkeypatch, provider, finish_reason, calls=True):
    message = {"content": "" if calls else "Done [T1]"}
    if calls:
        message["tool_calls"] = [
            {"id": "c1", "type": "function", "function": {"name": "lookup_part", "arguments": "{}"}}
        ]
    body = {"choices": [{"finish_reason": finish_reason, "message": message}]}
    monkeypatch.setattr(
        "modelryx.services.ai_adapters._PROVIDER_OPENER.open",
        lambda *args, **kwargs: io.BytesIO(json.dumps(body).encode()),
    )
    adapter = OpenAIChatAdapter(
        Settings(
            _env_file=None,
            ai_chat_provider=provider,
            ai_chat_base_url="http://127.0.0.1:11434/v1",
            ai_chat_api_key="key" if provider == "openai" else None,
            ai_chat_model="m",
        )
    )
    return adapter.tool_turn(system="s", messages=[], tools=[TOOL], require_tool=True, timeout=5)


def test_compatible_servers_may_finish_tool_calls_with_stop(monkeypatch):
    assert _turn(monkeypatch, "openai_compatible", "stop").calls[0].name == "lookup_part"
    with pytest.raises(HTTPException):
        _turn(monkeypatch, "openai", "stop")
    # A tool_calls finish without calls stays invalid everywhere.
    with pytest.raises(HTTPException):
        _turn(monkeypatch, "openai_compatible", "tool_calls", calls=False)
