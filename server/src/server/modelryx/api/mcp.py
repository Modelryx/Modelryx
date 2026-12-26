"""Modelryx MCP server (L3): the read-only engineering tools for MCP clients.

Claude Desktop, IDEs and other agents connect to ``POST /api/v1/mcp`` with a personal MCP token
and call the same read-only tools Ask Modelryx uses, under the token owner's own permissions:
every tool call re-reads the user, checks read access on each item and revision it touches, and
rechecks the evidence before it is returned (``EngineeringToolRegistry.verify``). No AI provider
is involved and nothing is written except an audit record of each call.

Transport: Streamable HTTP, answered with single JSON responses. The server is dual-era:

* modern clients (protocol ``2026-07-28``) send the version, client info and capabilities in
  each request's ``_meta`` plus the ``MCP-Protocol-Version``, ``Mcp-Method`` and ``Mcp-Name``
  headers, and may call ``server/discover``;
* legacy clients (``2025-03-26`` to ``2025-11-25``) start with ``initialize``. The server keeps
  no session state, so no ``Mcp-Session-Id`` is issued and GET/DELETE return 405.
"""

import base64
import binascii
import hashlib
import json
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from modelryx.core.audit import record_audit, user_for_principal
from modelryx.core.auth import Principal, current_principal, principal_for_user
from modelryx.core.config import Settings, get_settings
from modelryx.core.db import get_db
from modelryx.core.uploads import receive_small_body
from modelryx.models import McpToken

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp"])
tokens_router = APIRouter(prefix="/api/v1/me/mcp-tokens", tags=["mcp"])
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]
Actor = Annotated[Principal, Depends(current_principal)]

SERVER_NAME = "modelryx"
SERVER_VERSION = "0.1.0"
MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS
TOKEN_PREFIX = "mdxmcp_"
MAX_BODY_BYTES = 64 * 1024
MAX_RESULT_BYTES = 48_000
LIST_TTL_MS = 5 * 60 * 1000
INSTRUCTIONS = (
    "Modelryx is a product data management system for CAD parts, assemblies and drawings. "
    "These tools are read-only and answer only from data the signed-in user may read. Use "
    "search_items to find items, then pass the exact item_id and revision_id it returns to the "
    "other tools; never invent identifiers. Unknown or missing values are not zero, and an "
    "unavailable result can mean the item does not exist or is not readable."
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNAUTHORIZED = -32001
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT = "io.modelcontextprotocol/clientInfo"
META_SERVER = "io.modelcontextprotocol/serverInfo"


class McpError(Exception):
    def __init__(self, http_status: int, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message
        self.data = data


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    body: dict[str, Any] = {"jsonrpc": "2.0", "error": error}
    if request_id is not None:
        body["id"] = request_id
    return body


def _json(content: dict, status_code: int = 200, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(
        content, status_code=status_code, headers={"Cache-Control": "no-store", **(headers or {})}
    )


def _check_origin(request: Request, settings: Settings) -> None:
    # DNS-rebinding protection: a browser page may only reach the endpoint from the web app.
    origin = request.headers.get("origin")
    if origin is not None and origin not in settings.cors_origins:
        raise McpError(status.HTTP_403_FORBIDDEN, INVALID_REQUEST, "Origin not allowed")


def authenticate(db: Session, request: Request) -> McpToken:
    """Resolve the MCP token; any failure is the same 401 so tokens cannot be probed."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    record = None
    if scheme.lower() == "bearer" and token.startswith(TOKEN_PREFIX) and len(token) < 200:
        record = db.scalar(select(McpToken).where(McpToken.token_hash == hash_token(token)))
    now = _now()
    if (
        record is None
        or record.revoked_at is not None
        or record.expires_at <= now
        or not record.user.is_active
        or (record.user.auth_version or 0) != record.auth_version
    ):
        raise McpError(
            status.HTTP_401_UNAUTHORIZED, UNAUTHORIZED, "Invalid, expired or revoked MCP token"
        )
    if record.last_used_at is None or now - record.last_used_at > timedelta(minutes=1):
        record.last_used_at = now
        db.commit()
    return record


def _decode_header_value(value: str) -> str:
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise McpError(400, HEADER_MISMATCH, "Malformed base64 header value") from exc
    return value


def _era(request: Request, message: dict) -> tuple[str, str]:
    """Return (era, protocol version) for a request, validating the modern headers."""
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    header_version = request.headers.get("mcp-protocol-version")
    method = message.get("method")
    if method != "initialize" and isinstance(meta, dict) and META_VERSION in meta:
        version = meta[META_VERSION]
        if header_version is None or header_version != version:
            raise McpError(
                400,
                HEADER_MISMATCH,
                "Header mismatch: MCP-Protocol-Version must match "
                "_meta io.modelcontextprotocol/protocolVersion",
            )
        if version not in MODERN_VERSIONS:
            raise McpError(
                400,
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                {"supported": list(SUPPORTED_VERSIONS), "requested": version},
            )
        if request.headers.get("mcp-method") != method:
            raise McpError(400, HEADER_MISMATCH, "Header mismatch: Mcp-Method")
        if method == "tools/call":
            name_header = request.headers.get("mcp-name")
            if name_header is None or _decode_header_value(name_header) != params.get("name"):
                raise McpError(400, HEADER_MISMATCH, "Header mismatch: Mcp-Name")
        return "modern", version
    if header_version is not None and header_version not in LEGACY_VERSIONS:
        raise McpError(
            400,
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            {"supported": list(SUPPORTED_VERSIONS), "requested": header_version},
        )
    return "legacy", header_version or "2025-03-26"


def _tool_list(db: Session, principal: Principal, settings: Settings) -> list[dict]:
    from modelryx.assistant.tools import EngineeringToolRegistry

    registry = EngineeringToolRegistry(db, principal, settings)
    return [
        {
            "name": definition.name,
            "title": definition.name.replace("_", " ").capitalize(),
            "description": definition.description,
            "inputSchema": definition.parameters,
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        }
        for definition in registry.definitions
    ]


def _call_tool(
    db: Session,
    token: McpToken,
    settings: Settings,
    params: dict,
    client_name: str | None,
    request_id: str,
) -> dict:
    from modelryx.assistant.tools import EngineeringToolRegistry

    name = params.get("name")
    arguments = params.get("arguments") or {}
    principal = principal_for_user(token.user)
    registry = EngineeringToolRegistry(db, principal, settings)
    tool = registry.tools.get(name) if isinstance(name, str) else None
    if tool is None:
        raise McpError(200, INVALID_PARAMS, f"Unknown tool: {str(name)[:100]}")
    started = time.monotonic()
    deadline = started + settings.ai_tool_timeout_seconds

    def remaining() -> float:
        return max(0.1, deadline - time.monotonic())

    code = None
    result_body: dict
    try:
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        validated = tool.arguments.model_validate(arguments)
        result = registry.execute(name, validated, remaining())
        data_text = json.dumps(result.data, allow_nan=False, default=str)
        if len(data_text) > MAX_RESULT_BYTES:
            raise ValueError("result too large")
        registry.verify([result], remaining=remaining())
        data = json.loads(data_text)
        result_body = {
            "content": [
                {"type": "text", "text": json.dumps({"summary": result.summary, "data": data})}
            ],
            "structuredContent": {"summary": result.summary, "data": data},
            "isError": False,
        }
        call_status = "COMPLETED"
    except (ValidationError, ValueError, TypeError, RecursionError):
        db.rollback()
        code = "invalid_arguments"
        message = "Match the tool's input schema and limits."
        call_status = "FAILED"
    except (HTTPException, SQLAlchemyError):
        # Never reveal whether an unreadable item exists, or raw SQL errors.
        db.rollback()
        code = "unavailable"
        message = "Requested data is unavailable or inaccessible."
        call_status = "FAILED"
    if code is not None:
        result_body = {
            "content": [{"type": "text", "text": f"{code}: {message}"}],
            "structuredContent": {"error": code, "message": message},
            "isError": True,
        }
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    record_audit(
        db,
        actor_id=token.user_id,
        action="ai.mcp.tool_call",
        entity_type="mcp_token",
        entity_id=token.id,
        request_id=request_id,
        details={
            "tool": name,
            "status": call_status,
            "error": code,
            "duration_ms": duration_ms,
            "client": (client_name or "")[:100] or None,
        },
    )
    db.commit()
    return result_body


def _client_name(params: dict, legacy_client: str | None) -> str | None:
    meta = params.get("_meta") if isinstance(params, dict) else None
    info = meta.get(META_CLIENT) if isinstance(meta, dict) else None
    if isinstance(info, dict) and isinstance(info.get("name"), str):
        return info["name"]
    return legacy_client


def _dispatch(
    db: Session,
    token: McpToken,
    settings: Settings,
    message: dict,
    era: str,
    version: str,
    request_id: str,
    legacy_client: str | None,
) -> dict:
    method = message["method"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        raise McpError(200, INVALID_PARAMS, "params must be an object")
    server_info = {"name": SERVER_NAME, "title": "Modelryx", "version": SERVER_VERSION}
    capabilities = {"tools": {"listChanged": False}}
    if method == "initialize" and era == "legacy":
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
            "capabilities": capabilities,
            "serverInfo": server_info,
            "instructions": INSTRUCTIONS,
        }
    if method == "server/discover":
        return {
            "supportedVersions": list(SUPPORTED_VERSIONS),
            "capabilities": capabilities,
            "instructions": INSTRUCTIONS,
            "ttlMs": LIST_TTL_MS,
            "cacheScope": "private",
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        result: dict[str, Any] = {"tools": _tool_list(db, principal_for_user(token.user), settings)}
        if era == "modern":
            result.update(ttlMs=LIST_TTL_MS, cacheScope="private")
        return result
    if method == "tools/call":
        return _call_tool(
            db, token, settings, params, _client_name(params, legacy_client), request_id
        )
    raise McpError(404 if era == "modern" else 200, METHOD_NOT_FOUND, "Method not found")


@router.post("", include_in_schema=False)
async def mcp_endpoint(request: Request, db: Db, settings: Config) -> Response:
    if not settings.mcp_enabled:
        return _json({"detail": "The Modelryx MCP server is turned off"}, 404)
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    message: Any = None
    try:
        _check_origin(request, settings)
        raw = await receive_small_body(request, MAX_BODY_BYTES)
        if raw is None:
            raise McpError(413, INVALID_REQUEST, "Request too large")
        try:
            message = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise McpError(400, PARSE_ERROR, "Parse error") from exc
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            # Batches were removed in 2025-06-18; responses are never sent to a server here.
            raise McpError(400, INVALID_REQUEST, "Expected one JSON-RPC request or notification")
        token = await _run(authenticate, db, request)
        if "id" not in message:
            return Response(status_code=status.HTTP_202_ACCEPTED)
        era, version = _era(request, message)
        legacy_client = request.headers.get("user-agent")
        result = await _run(
            _dispatch, db, token, settings, message, era, version, request_id, legacy_client
        )
        if era == "modern":
            result = {
                "resultType": "complete",
                **result,
                "_meta": {
                    META_SERVER: {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        return _json({"jsonrpc": "2.0", "id": message["id"], "result": result})
    except McpError as exc:
        request_rpc_id = message.get("id") if isinstance(message, dict) else None
        headers = (
            {"WWW-Authenticate": 'Bearer realm="modelryx-mcp"'} if exc.http_status == 401 else {}
        )
        return _json(
            _rpc_error(request_rpc_id, exc.code, exc.message, exc.data), exc.http_status, headers
        )


async def _run(function, *args):
    from fastapi.concurrency import run_in_threadpool

    return await run_in_threadpool(function, *args)


@router.get("", include_in_schema=False)
@router.delete("", include_in_schema=False)
def mcp_not_allowed() -> Response:
    # No standalone SSE stream and no sessions to end: this server answers every POST with JSON.
    return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": "POST"})


class McpTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class McpTokenResponse(BaseModel):
    id: uuid.UUID
    name: str
    token_prefix: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    revoked_at: datetime | None
    active: bool


class McpTokenCreated(McpTokenResponse):
    token: str


class McpTokenList(BaseModel):
    enabled: bool
    endpoint_path: str
    tokens: list[McpTokenResponse]


def _token_response(record: McpToken, model=McpTokenResponse, **extra) -> McpTokenResponse:
    active = (
        record.revoked_at is None
        and record.expires_at > _now()
        and record.auth_version == (record.user.auth_version or 0)
    )
    return model(
        id=record.id,
        name=record.name,
        token_prefix=record.token_prefix,
        created_at=record.created_at,
        last_used_at=record.last_used_at,
        expires_at=record.expires_at,
        revoked_at=record.revoked_at,
        active=active,
        **extra,
    )


@tokens_router.get("", response_model=McpTokenList)
def list_mcp_tokens(db: Db, principal: Actor, settings: Config) -> McpTokenList:
    user = user_for_principal(db, principal)
    rows = db.scalars(
        select(McpToken).where(McpToken.user_id == user.id).order_by(McpToken.created_at.desc())
    ).all()
    return McpTokenList(
        enabled=settings.mcp_enabled,
        endpoint_path=router.prefix,
        tokens=[_token_response(row) for row in rows],
    )


@tokens_router.post("", response_model=McpTokenCreated, status_code=201)
def create_mcp_token(
    payload: McpTokenCreate, request: Request, db: Db, principal: Actor, settings: Config
) -> McpTokenCreated:
    if not settings.mcp_enabled:
        raise HTTPException(409, "The Modelryx MCP server is turned off")
    user = user_for_principal(db, principal)
    days = payload.expires_in_days or settings.mcp_token_default_days
    if days > settings.mcp_token_max_days:
        raise HTTPException(422, f"MCP tokens can last at most {settings.mcp_token_max_days} days")
    now = _now()
    active = db.scalar(
        select(func.count())
        .select_from(McpToken)
        .where(
            McpToken.user_id == user.id,
            McpToken.revoked_at.is_(None),
            McpToken.expires_at > now,
        )
    )
    if active >= settings.mcp_max_tokens_per_user:
        raise HTTPException(409, "Revoke an MCP token before creating another")
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    record = McpToken(
        user_id=user.id,
        name=payload.name.strip(),
        token_hash=hash_token(token),
        token_prefix=token[: len(TOKEN_PREFIX) + 4],
        auth_version=user.auth_version or 0,
        created_at=now,
        expires_at=now + timedelta(days=days),
    )
    db.add(record)
    db.flush()
    record_audit(
        db,
        actor_id=user.id,
        action="ai.mcp.token_created",
        entity_type="mcp_token",
        entity_id=record.id,
        request_id=getattr(request.state, "request_id", str(uuid.uuid4())),
        details={"name": record.name, "expires_at": record.expires_at.isoformat()},
    )
    db.commit()
    db.refresh(record)
    return _token_response(record, McpTokenCreated, token=token)


@tokens_router.delete("/{token_id}", status_code=204)
def revoke_mcp_token(token_id: uuid.UUID, request: Request, db: Db, principal: Actor) -> Response:
    user = user_for_principal(db, principal)
    record = db.get(McpToken, token_id)
    if record is None or record.user_id != user.id:
        raise HTTPException(404, "MCP token not found")
    if record.revoked_at is None:
        record.revoked_at = _now()
        record_audit(
            db,
            actor_id=user.id,
            action="ai.mcp.token_revoked",
            entity_type="mcp_token",
            entity_id=record.id,
            request_id=getattr(request.state, "request_id", str(uuid.uuid4())),
            details={"name": record.name},
        )
        db.commit()
    return Response(status_code=204)
