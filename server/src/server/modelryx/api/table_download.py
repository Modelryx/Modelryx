"""Tables as files to download."""

import re

from fastapi import Response

from modelryx.services.storage import content_disposition
from modelryx.services.table_export import MEDIA_TYPES, ExportFormat, Table, write_table

# For the ``responses`` of an endpoint, so that the API description names the file types.
FILE_RESPONSES: dict[int | str, dict] = {
    200: {"content": {kind.split(";")[0]: {} for kind in MEDIA_TYPES.values()}}
}


def table_response(table: Table, format_: ExportFormat, name: str) -> Response:
    """The table as a file. ``name`` is without the ending, and may have any characters."""
    stem = re.sub(r"[^\w.-]+", "-", name)
    return Response(
        write_table(table, format_),
        media_type=MEDIA_TYPES[format_],
        headers={
            "Content-Disposition": content_disposition(f"{stem}.{format_}"),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
