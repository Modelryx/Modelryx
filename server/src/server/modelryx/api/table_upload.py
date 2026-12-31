"""Tables that are uploaded as files."""

from fastapi import HTTPException, Request

from modelryx.services.table_import import MAX_BYTES


async def file_content(request: Request) -> bytes:
    """The request body, which is the file itself, without reading more than allowed."""
    content = bytearray()
    async for chunk in request.stream():
        content += chunk
        if len(content) > MAX_BYTES:
            raise HTTPException(413, f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return bytes(content)
