"""Serve a stored object over HTTP from any storage backend, with single byte-range support."""

import re
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

if TYPE_CHECKING:
    from modelryx.services.storage import StorageProvider

CHUNK_BYTES = 1024 * 1024
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(value: str | None, size: int) -> tuple[int, int] | None | bool:
    """Resolve one ``Range`` header against ``size``.

    Returns ``(start, end)`` (inclusive) for a satisfiable single range, ``None`` to serve
    the whole object (no header, or a form this server does not narrow, such as several
    ranges), and ``False`` when the range cannot be satisfied.
    """
    if not value:
        return None
    match = _RANGE.match(value.strip())
    if match is None:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:
        length = int(last)
        if length == 0 or size == 0:
            return False
        return max(0, size - length), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        return False
    return start, end


class ObjectResponse(Response):
    """Stream an object, answering ``Range: bytes=a-b`` requests with 206 responses.

    The object is opened only when the response is sent, and read in a worker thread so
    remote stores do not block the event loop.
    """

    def __init__(
        self,
        storage: "StorageProvider",
        storage_key: str,
        size: int,
        *,
        media_type: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.storage = storage
        self.storage_key = storage_key
        self.size = size
        self.status_code = 200
        self.media_type = media_type
        self.background = None
        self.body = b""
        self.init_headers(headers)
        self.headers["accept-ranges"] = "bytes"
        self.headers["content-length"] = str(size)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request_headers = Headers(scope=scope)
        method = scope.get("method", "GET")
        selected = None
        if_range = request_headers.get("if-range")
        if if_range is None or if_range == self.headers.get("etag"):
            selected = parse_range(request_headers.get("range"), self.size)
        if selected is False:
            self.status_code = 416
            self.headers["content-range"] = f"bytes */{self.size}"
            self.headers["content-length"] = "0"
            await send({"type": "http.response.start", "status": 416,
                        "headers": self.raw_headers})
            await send({"type": "http.response.body", "body": b""})
            return
        start, end = selected if selected else (0, self.size - 1)
        if selected:
            self.status_code = 206
            self.headers["content-range"] = f"bytes {start}-{end}/{self.size}"
            self.headers["content-length"] = str(end - start + 1)
        await send({"type": "http.response.start", "status": self.status_code,
                    "headers": self.raw_headers})
        remaining = end - start + 1 if self.size else 0
        if method == "HEAD" or remaining <= 0:
            await send({"type": "http.response.body", "body": b""})
            return
        if selected:
            stream = await run_in_threadpool(self.storage.open_range, self.storage_key, start, end)
        else:
            stream = await run_in_threadpool(self.storage.open_read, self.storage_key)
        try:
            while remaining > 0:
                chunk = await run_in_threadpool(stream.read, min(CHUNK_BYTES, remaining))
                if not chunk:
                    raise OSError(f"Stored object {self.storage_key} ended early")
                remaining -= len(chunk)
                await send({"type": "http.response.body", "body": chunk,
                            "more_body": remaining > 0})
        finally:
            await run_in_threadpool(stream.close)
