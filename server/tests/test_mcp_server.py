"""Modelryx MCP server (L3): tokens, both protocol eras, and the visibility test matrix.

The L3 gate is "no unauthorized disclosure in the visibility test matrix with MCP clients": a
token acts exactly as its owner, every tool answers an unreadable item the same way as a missing
one, and search never lists it.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.api.mcp import MAX_BODY_BYTES, MODERN_VERSIONS, SUPPORTED_VERSIONS
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.core.auth import Principal
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import AuditLog, McpToken, User
from sqlalchemy import select
from test_ai_feedback import identity
from test_project_access import scoped  # noqa: F401 -- fixture

client = TestClient(app)
MODERN = MODERN_VERSIONS[0]


@pytest.fixture(autouse=True)
def mcp_on():
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: Settings(
        **{**base.model_dump(), "mcp_enabled": True}
    )
    yield
    app.dependency_overrides.pop(get_settings, None)


def _token(headers, name="Claude Desktop", **extra) -> dict:
    response = client.post("/api/v1/me/mcp-tokens", json={"name": name, **extra}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _legacy(token: str, method: str, params: dict | None = None, request_id=1, headers=None):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if request_id is not None:
        body["id"] = request_id
    return client.post(
        "/api/v1/mcp",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            **(headers or {}),
        },
    )


def _modern(token: str, method: str, params: dict | None = None, headers=None, version=MODERN):
    params = {
        **(params or {}),
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientInfo": {"name": "TestClient", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }
    request_headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": version,
        "Mcp-Method": method,
    }
    if method == "tools/call":
        request_headers["Mcp-Name"] = params["name"]
    request_headers.update(headers or {})
    return client.post(
        "/api/v1/mcp",
        json={"jsonrpc": "2.0", "id": "r1", "method": method, "params": params},
        headers=request_headers,
    )


def _call(token: str, name: str, arguments: dict) -> dict:
    response = _modern(token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_server_is_off_by_default() -> None:
    app.dependency_overrides.pop(get_settings, None)
    _, _, headers = identity("reader")
    assert client.post("/api/v1/mcp", json={}).status_code == 404
    listed = client.get("/api/v1/me/mcp-tokens", headers=headers).json()
    assert listed["enabled"] is False
    response = client.post("/api/v1/me/mcp-tokens", json={"name": "x"}, headers=headers)
    assert response.status_code == 409


def test_token_lifecycle_and_rejections() -> None:
    user_id, _, headers = identity("reader")
    created = _token(headers)
    token = created["token"]
    assert token.startswith("mdxmcp_") and created["token_prefix"] == token[:11]
    assert created["active"] is True
    listed = client.get("/api/v1/me/mcp-tokens", headers=headers).json()
    assert listed["enabled"] is True and listed["endpoint_path"] == "/api/v1/mcp"
    assert [row["id"] for row in listed["tokens"]] == [created["id"]]
    assert "token" not in listed["tokens"][0]
    with SessionLocal() as db:
        stored = db.get(McpToken, uuid.UUID(created["id"]))
        assert token not in stored.token_hash and len(stored.token_hash) == 64

    assert _legacy(token, "ping").status_code == 200
    # Missing, malformed, unknown and ordinary sign-in tokens are all the same 401.
    for bad in (None, "Bearer nope", f"Bearer {token}x", headers["Authorization"]):
        response = client.post(
            "/api/v1/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Authorization": bad} if bad else {},
        )
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"].startswith("Bearer")
        assert response.json()["error"]["code"] == -32001

    # Someone else cannot revoke it; the owner can, and it stops working at once.
    _, _, other_headers = identity("reader")
    path = f"/api/v1/me/mcp-tokens/{created['id']}"
    assert client.delete(path, headers=other_headers).status_code == 404
    assert client.delete(path, headers=headers).status_code == 204
    assert _legacy(token, "ping").status_code == 401

    # Expiry, deactivation and a changed auth version (password change, sign out everywhere).
    # Tokens are made first: a changed auth version also ends the browser sign-in.
    made = {
        change: _token(headers, name=change)["token"]
        for change in ("expire", "deactivate", "auth_version")
    }
    for change, token in made.items():
        assert _legacy(token, "ping").status_code == 200
        with SessionLocal() as db:
            user = db.get(User, user_id)
            record = db.scalar(
                select(McpToken).where(McpToken.name == change, McpToken.user_id == user_id)
            )
            if change == "expire":
                record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            elif change == "deactivate":
                user.is_active = False
            else:
                user.auth_version = (user.auth_version or 0) + 1
            db.commit()
        assert _legacy(token, "ping").status_code == 401
        if change == "deactivate":
            with SessionLocal() as db:
                db.get(User, user_id).is_active = True
                db.commit()


def test_token_limits() -> None:
    _, _, headers = identity("reader")
    too_long = client.post(
        "/api/v1/me/mcp-tokens", json={"name": "x", "expires_in_days": 400}, headers=headers
    )
    assert too_long.status_code == 422
    days = _token(headers, expires_in_days=7)
    expires = datetime.fromisoformat(days["expires_at"])
    assert timedelta(days=6) < expires - datetime.now(UTC) <= timedelta(days=7)


def test_legacy_handshake_and_tool_list() -> None:
    _, _, headers = identity("reader")
    token = _token(headers)["token"]
    response = _legacy(
        token,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "Claude Desktop", "version": "1"},
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "modelryx"
    assert "read-only" in result["instructions"]
    assert "mcp-session-id" not in response.headers
    newer = _legacy(token, "initialize", {"protocolVersion": "2099-01-01"}).json()["result"]
    assert newer["protocolVersion"] == "2025-11-25"
    # Notifications are accepted with no body.
    accepted = _legacy(token, "notifications/initialized", request_id=None)
    assert accepted.status_code == 202 and accepted.content == b""
    listed = _legacy(token, "tools/list", headers={"MCP-Protocol-Version": "2025-06-18"})
    tools = listed.json()["result"]["tools"]
    with SessionLocal() as db:
        expected = [
            tool.name
            for tool in EngineeringToolRegistry(
                db, Principal("x", "x"), app.dependency_overrides[get_settings]()
            ).definitions
        ]
    assert [tool["name"] for tool in tools] == expected
    assert all(tool["annotations"]["readOnlyHint"] is True for tool in tools)
    assert all(tool["inputSchema"]["type"] == "object" for tool in tools)
    unknown = _legacy(token, "resources/list").json()
    assert unknown["error"]["code"] == -32601
    bad_version = _legacy(token, "tools/list", headers={"MCP-Protocol-Version": "2024-01-01"})
    assert bad_version.status_code == 400
    assert bad_version.json()["error"]["data"]["supported"] == list(SUPPORTED_VERSIONS)
    for verb in (client.get, client.delete):
        assert verb("/api/v1/mcp").status_code == 405


def test_modern_requests_and_header_validation() -> None:
    _, _, headers = identity("reader")
    token = _token(headers)["token"]
    discover = _modern(token, "server/discover")
    assert discover.status_code == 200
    result = discover.json()["result"]
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == list(SUPPORTED_VERSIONS)
    assert result["cacheScope"] == "private" and result["ttlMs"] > 0
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "modelryx"
    listed = _modern(token, "tools/list").json()["result"]
    assert listed["tools"] and listed["resultType"] == "complete" and listed["ttlMs"] > 0

    mismatch = _modern(token, "tools/list", headers={"MCP-Protocol-Version": "2025-11-25"})
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == -32020
    wrong_method = _modern(token, "tools/list", headers={"Mcp-Method": "tools/call"})
    assert wrong_method.json()["error"]["code"] == -32020
    wrong_name = _modern(
        token,
        "tools/call",
        {"name": "get_bom", "arguments": {}},
        headers={"Mcp-Name": "get_where_used"},
    )
    assert wrong_name.status_code == 400 and wrong_name.json()["error"]["code"] == -32020
    encoded = _modern(
        token,
        "tools/call",
        {"name": "get_bom", "arguments": {}},
        headers={"Mcp-Name": "=?base64?Z2V0X2JvbQ==?="},
    )
    assert encoded.status_code == 200
    unsupported = _modern(token, "tools/list", version="2099-01-01")
    assert unsupported.status_code == 400
    error = unsupported.json()["error"]
    assert error["code"] == -32022 and error["data"]["requested"] == "2099-01-01"
    missing = _modern(token, "prompts/list")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == -32601

    unknown_tool = _modern(token, "tools/call", {"name": "drop_tables", "arguments": {}})
    assert unknown_tool.json()["error"]["code"] == -32602
    invalid = _call(token, "get_bom", {"item_id": "not-a-uuid"})
    assert (
        invalid["isError"] is True and invalid["structuredContent"]["error"] == "invalid_arguments"
    )

    batch = client.post(
        "/api/v1/mcp",
        json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
        headers={"Authorization": f"Bearer {token}"},
    )
    assert batch.status_code == 400
    # A body that is too large is refused at the limit, also without a token.
    too_large = client.post("/api/v1/mcp", content=b" " * (MAX_BODY_BYTES + 1))
    assert too_large.status_code == 413
    foreign = _legacy(token, "ping", headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403


def test_visibility_matrix(scoped) -> None:  # noqa: F811
    """Each principal sees through MCP exactly what they may read, and nothing more."""
    tokens = {who: _token(scoped.who[who][2], name=who)["token"] for who in scoped.who}
    secret = {"item_id": str(scoped.secret_item), "revision_id": str(scoped.secret_revision)}
    missing = {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}
    unavailable = {
        "error": "unavailable",
        "message": "Requested data is unavailable or inaccessible.",
    }
    revision_tools = [
        ("get_item_revision", {}),
        ("get_where_used", {"scope": "current"}),
        ("get_item_properties", {}),
        ("get_revision_insights", {}),
    ]
    for who, visible in (("admin", True), ("owner", True), ("member", True), ("outsider", False)):
        token = tokens[who]
        for name, extra in revision_tools:
            result = _call(token, name, {**secret, **extra})
            if visible:
                assert result["isError"] is False, (who, name, result)
            else:
                # Identical to an item that does not exist: no existence oracle.
                assert result["structuredContent"] == unavailable, (who, name)
                assert _call(token, name, {**missing, **extra})["structuredContent"] == unavailable
        # These need data the fixture part lacks (a BOM, a processing job), so they only show
        # that an unreadable revision answers like a missing one.
        for name in ("get_bom", "get_processing_status"):
            assert _call(token, name, secret)["structuredContent"] == unavailable
        history = _call(token, "get_revision_history", {"item_id": secret["item_id"]})
        assert history["isError"] is (not visible), (who, history)
        found = _call(
            token,
            "search_items",
            {"request": {"filters": {"item_number_regex": f"^{scoped.secret_number}$"}}},
        )
        assert found["isError"] is False
        data = found["structuredContent"]["data"]
        ids = {row["item_id"] for row in data["results"]}
        assert (str(scoped.secret_item) in ids) is visible, (who, data)
        # Counts do not leak hidden matches either.
        assert data["total"] == (1 if visible else 0)
        # General items stay readable for everyone.
        general = {"item_id": str(scoped.open_item), "revision_id": str(scoped.open_revision)}
        assert _call(token, "get_item_revision", general)["isError"] is False

    with SessionLocal() as db:
        outsider_id = scoped.who["outsider"][0]
        calls = db.scalars(
            select(AuditLog).where(
                AuditLog.actor_id == outsider_id, AuditLog.action == "ai.mcp.tool_call"
            )
        ).all()
        assert calls and {row.details_json["client"] for row in calls} == {"TestClient"}
        assert {"COMPLETED", "FAILED"} <= {row.details_json["status"] for row in calls}
