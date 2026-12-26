"""Uploads must not stall other requests served by the same API process.

Each test holds an upload inside its blocking work (database, file or hashing)
and checks that the event loop still answers other requests meanwhile. If the
blocking work ran on the event loop, the concurrent request could not be served
until the upload finished and these tests would fail.
"""

import asyncio
import hashlib
import threading
import uuid
from pathlib import Path

import httpx
import pytest
from artifact_helpers import commit_item
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api import attachments as attachments_api
from modelryx.api import staging as staging_api
from modelryx.api.main import app
from modelryx.core.uploads import receive_body_to_file, receive_small_body
from modelryx.services import external_workers
from starlette.requests import Request

client = TestClient(app)

HOLD_SECONDS = 10


class Gate:
    """Hold a worker thread until the test releases it."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def hold(self) -> None:
        self.entered.set()
        assert self.release.wait(HOLD_SECONDS), "test never released the held upload"

    async def wait_entered(self) -> None:
        for _ in range(HOLD_SECONDS * 100):
            if self.entered.is_set():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("upload never reached its blocking step")


def _request(chunks: list[bytes]) -> Request:
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]

    async def receive():
        return messages.pop(0)

    return Request({"type": "http", "method": "PUT", "headers": []}, receive)


async def _loop_stays_responsive(upload: asyncio.Task, gate: Gate) -> None:
    await gate.wait_entered()
    ticks = 0
    for _ in range(5):
        await asyncio.sleep(0.01)
        ticks += 1
    assert ticks == 5
    assert not upload.done()


async def _concurrent_request_is_served(upload: asyncio.Task, gate: Gate, http) -> None:
    await gate.wait_entered()
    health = await asyncio.wait_for(http.get("/health/live"), timeout=5)
    assert health.status_code == 200
    assert not upload.done(), "upload finished before the concurrent request was checked"


def test_body_is_written_and_hashed_off_the_event_loop(tmp_path: Path) -> None:
    gate = Gate()
    chunks = [b"a" * 700_000, b"b" * 700_000, b"c" * 10]
    body = b"".join(chunks)

    class HeldDigest:
        def __init__(self) -> None:
            self.inner = hashlib.sha256()

        def update(self, data: bytes) -> None:
            gate.hold()
            self.inner.update(data)

    async def exercise() -> int:
        digest = HeldDigest()
        upload = asyncio.create_task(
            receive_body_to_file(
                _request(chunks),
                tmp_path / "body.bin",
                mode="wb",
                limit=len(body),
                overflow=HTTPException(status_code=413),
                digest=digest,
            )
        )
        try:
            await _loop_stays_responsive(upload, gate)
        finally:
            gate.release.set()
        received = await upload
        assert digest.inner.hexdigest() == hashlib.sha256(body).hexdigest()
        return received

    assert asyncio.run(exercise()) == len(body)
    assert (tmp_path / "body.bin").read_bytes() == body


def test_overflow_keeps_accepted_bytes_for_resume(tmp_path: Path) -> None:
    target = tmp_path / "partial.bin"
    target.write_bytes(b"0123")

    async def exercise() -> None:
        with pytest.raises(HTTPException) as raised:
            await receive_body_to_file(
                _request([b"4567", b"89", b"too-much"]),
                target,
                mode="ab",
                limit=8,
                overflow=HTTPException(status_code=413),
            )
        assert raised.value.status_code == 413

    asyncio.run(exercise())
    assert target.read_bytes() == b"0123456789"


def _attachment_upload_url(content: bytes) -> str:
    item = commit_item(
        client,
        item_number=f"ITEM-{uuid.uuid4().hex}",
        name="Concurrent upload item",
        files=[("item.FCStd", b"concurrent-upload-fcstd")],
    )
    created = client.post(
        f"/api/v1/items/{item['item_id']}/attachments",
        headers=AUTH,
        json={
            "name": "Large drawing",
            "attachment_type": "DRAWING",
            "filename": "large.pdf",
            "mime_type": "application/pdf",
            "byte_size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["versions"][0]["upload_url"]


def test_attachment_upload_does_not_stall_other_requests(monkeypatch) -> None:
    content = b"%PDF-" + b"x" * (3 * 1024 * 1024)
    upload_url = _attachment_upload_url(content)
    gate = Gate()
    promote = attachments_api.promote_attachment_blob

    def held_promote(*args, **kwargs):
        gate.hold()
        return promote(*args, **kwargs)

    monkeypatch.setattr(attachments_api, "promote_attachment_blob", held_promote)

    async def exercise() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            upload = asyncio.create_task(
                http.put(
                    upload_url,
                    headers={**AUTH, "Content-Type": "application/pdf"},
                    content=content,
                )
            )
            try:
                await _concurrent_request_is_served(upload, gate, http)
            finally:
                gate.release.set()
            return await upload

    uploaded = asyncio.run(exercise())
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["state"] == "READY"


def test_staging_upload_does_not_stall_other_requests(monkeypatch) -> None:
    content = b"staged" * 200_000
    created = client.post(
        "/api/v1/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "files": [
                {
                    "logical_path": "large.FCStd",
                    "filename": "large.FCStd",
                    "mime_type": "application/octet-stream",
                    "byte_size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    staged_file = created.json()["files"][0]
    gate = Gate()
    record_audit = staging_api.record_audit

    def held_audit(*args, **kwargs):
        if kwargs.get("action") == "staging.file_verified":
            gate.hold()
        return record_audit(*args, **kwargs)

    monkeypatch.setattr(staging_api, "record_audit", held_audit)

    async def exercise() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            upload = asyncio.create_task(
                http.put(
                    staged_file["upload_url"],
                    headers={**AUTH, "Content-Type": "application/octet-stream"},
                    content=content,
                )
            )
            try:
                await _concurrent_request_is_served(upload, gate, http)
            finally:
                gate.release.set()
            return await upload

    uploaded = asyncio.run(exercise())
    assert uploaded.status_code == 200, uploaded.text
    states = {row["id"]: row["state"] for row in uploaded.json()["files"]}
    assert states[staged_file["id"]] == "VERIFIED"


def test_staging_upload_rejected_when_session_cancelled_mid_upload(monkeypatch) -> None:
    content = b"cancelled-mid-upload"
    created = client.post(
        "/api/v1/staging",
        headers=AUTH,
        json={
            "client_staging_id": str(uuid.uuid4()),
            "files": [
                {
                    "logical_path": "part.FCStd",
                    "filename": "part.FCStd",
                    "mime_type": "application/octet-stream",
                    "byte_size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    staging = created.json()
    target = staging_api._staging_upload_target

    def cancel_after_checks(db, *args, **kwargs):
        result = target(db, *args, **kwargs)
        result[1].status = "CANCELLED"
        db.commit()
        return result

    monkeypatch.setattr(staging_api, "_staging_upload_target", cancel_after_checks)
    uploaded = client.put(
        staging["files"][0]["upload_url"],
        headers={**AUTH, "Content-Type": "application/octet-stream"},
        content=content,
    )
    assert uploaded.status_code == 409, uploaded.text


def test_a_small_body_is_not_read_past_its_limit() -> None:
    read = []

    class Endless:
        async def stream(self):
            for number in range(1000):
                read.append(number)
                yield b"x" * 10

    assert asyncio.run(receive_small_body(Endless(), 25)) is None
    assert len(read) == 3


def test_looking_for_an_offline_worker_does_not_stall_other_requests(monkeypatch) -> None:
    gate = Gate()

    def discover(_db, _settings):
        gate.hold()
        return []

    monkeypatch.setattr(external_workers, "discover_workers", discover)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            check = asyncio.create_task(
                http.get("/api/v1/workers/preflight?worker_type=example_cad", headers=AUTH)
            )
            try:
                await _concurrent_request_is_served(check, gate, http)
            finally:
                gate.release.set()
            return await check

    response = asyncio.run(exercise())
    assert response.status_code == 200, response.text
    assert response.json()["available"] is False
