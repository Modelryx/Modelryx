"""Receive request bodies without blocking the API event loop.

Upload handlers must stay ``async`` to read the request stream, but disk writes,
hashing and SQLAlchemy calls are blocking. Everything blocking here runs in the
AnyIO worker thread pool so one large or slow upload cannot stall other requests
served by the same process.
"""

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, TypeVar

import anyio
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

T = TypeVar("T")

# Request chunks are small (often 64 KiB); batch them so each thread-pool hop
# does a meaningful amount of disk and hashing work.
WRITE_BATCH_BYTES = 1024 * 1024


async def run_blocking(function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking work (database, filesystem, hashing) off the event loop."""
    return await run_in_threadpool(function, *args, **kwargs)


async def receive_small_body(request: Request, limit: int) -> bytes | None:
    """The request body, or None as soon as it passes ``limit`` bytes. For small bodies only."""
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            return None
        content += chunk
    return bytes(content)


async def file_chunks(path: Path) -> AsyncIterator[bytes]:
    """The content of a file, for a request that must not hold all of it in memory."""
    handle = await run_blocking(path.open, "rb")
    try:
        while chunk := await run_blocking(handle.read, WRITE_BATCH_BYTES):
            yield chunk
    finally:
        handle.close()


async def receive_body_to_file(
    request: Request,
    path: Path,
    *,
    mode: str,
    limit: int,
    overflow: HTTPException,
    digest: Any | None = None,
) -> int:
    """Stream the request body into ``path`` and return the number of bytes received.

    ``limit`` is the most bytes this request may add; going past it raises
    ``overflow`` before the offending chunk is written. Bytes accepted before an
    error stay on disk so resumable uploads keep their offset. ``digest`` (for
    example ``hashlib.sha256()``) is updated with every accepted byte.
    """
    handle = await run_blocking(path.open, mode)
    received = 0
    pending: list[bytes] = []
    pending_size = 0

    def write(chunks: list[bytes]) -> None:
        for chunk in chunks:
            if digest is not None:
                digest.update(chunk)
            handle.write(chunk)

    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            received += len(chunk)
            if received > limit:
                raise overflow
            pending.append(chunk)
            pending_size += len(chunk)
            if pending_size >= WRITE_BATCH_BYTES:
                batch, pending, pending_size = pending, [], 0
                await run_blocking(write, batch)
    finally:
        # Shield cleanup so a client disconnect or cancellation cannot leak the
        # file handle or drop bytes that were already accepted.
        with anyio.CancelScope(shield=True):
            try:
                if pending:
                    await run_blocking(write, pending)
            finally:
                await run_blocking(handle.close)
    return received
