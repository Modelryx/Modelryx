"""Requests to export a BOM or a list as a file. See docs/architecture/bom-export.md.

The answer has a button. The file is made when the user clicks it, by the same endpoint as on the
Structure page, which checks what the user may read and writes the audit log.
"""

import re
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from modelryx.api.assemblies import read_bom
from modelryx.assistant.models import AssistantContext, AssistantExportAction
from modelryx.core.auth import Principal
from modelryx.models import Item, Revision

Contents = Literal["parts", "structure", "direct"]
Format = Literal["xlsx", "csv"]


@dataclass(frozen=True)
class ExportRequest:
    # A BOM, the list of the Library, or whatever is open.
    subject: Literal["bom", "list", "open"]
    contents: Contents = "parts"
    format: Format = "xlsx"
    revision_code: str | None = None
    # A format that there is not, such as PDF.
    other_format: str | None = None


_SHEET = r"(?:excel|xlsx?|csv|spread ?sheet)"
_EXPORT = re.compile(r"\bexport(?:ing)?\b", re.I)
_TAKE = re.compile(r"\b(?:download|save)\b", re.I)
_AS_SHEET = re.compile(
    rf"\b(?:as|in|into|to|an?|for)\s+(?:an?\s+)?(?:ms |microsoft )?{_SHEET}\b", re.I
)
_CSV = re.compile(r"\bcsv\b", re.I)
_XLSX = re.compile(r"\b(?:excel|xlsx?)\b", re.I)
_OTHER_FORMAT = re.compile(r"\b(pdf|word|docx|json|xml|html)\b", re.I)
_BOM = re.compile(r"\b(?:boms?|bills? of materials?|parts?[- ]?lists?)\b", re.I)
_DIRECT = re.compile(
    r"\b(?:direct components?|(?:first|top|1st|single|one)[- ]level|level (?:1|one))\b", re.I
)
_STRUCTURE = re.compile(
    r"\b(?:structured?|hierarchy|hierarchical|indented|tree|(?:all|multi|every)[- ]?levels?|"
    r"with (?:all )?(?:the )?sub-?assemblies)\b",
    re.I,
)
_LIST = re.compile(r"\b(?:library|items|(?:search )?results)\b", re.I)
_SOME_LIST = re.compile(r"\b(?:parts|components|assemblies|list)\b", re.I)
# Something else is wanted, or it is a question about an export and not a request for one.
_NOT_THIS = re.compile(
    r"\b(?:import\w*|upload\w*|compar\w*|differ\w*|why|who|when|fail\w*|errors?|can't|cannot|"
    r"drawings?|cad files?|native files?|3d|preview|screenshots?|images?|pictures?|"
    r"metadata|properties|attachments?|notes|audit|step|stp|stl|iges|igs|dxf|dwg|jt|obj|3mf|"
    r"gltf|glb|(?:from|with) (?:an? |the |my )?" + _SHEET + r")\b",
    re.I,
)
_REVISION = re.compile(
    r"\brev(?:ision)?\.?\s+(?!(?:as|to|in|into|for|and|or|of|with|please|history)\b)"
    r"([a-z0-9][a-z0-9.\-]{0,9})(?<![.\-])\b",
    re.I,
)


def parse_export_request(message: str) -> ExportRequest | None:
    """What is to be exported, or None if the message does not ask for a file."""
    text = re.sub(r"\s+", " ", message).strip()
    bom = _BOM.search(text)
    export = _EXPORT.search(text)
    sheet = _AS_SHEET.search(text)
    if not (export or sheet or (bom and _TAKE.search(text))) or _NOT_THIS.search(text):
        return None
    direct = _DIRECT.search(text)
    structure = _STRUCTURE.search(text)
    if bom or direct or structure:
        subject = "bom"
    elif _LIST.search(text):
        subject = "list"
    else:
        subject = "open"
        if not sheet and not _SOME_LIST.search(text):
            # "Export this assembly" can also mean its CAD files.
            return None
    revision = _REVISION.search(text)
    other = _OTHER_FORMAT.search(text)
    return ExportRequest(
        subject=subject,
        contents="direct" if direct else "structure" if structure else "parts",
        format="csv" if _CSV.search(text) and not _XLSX.search(text) else "xlsx",
        revision_code=revision[1] if revision else None,
        other_format=other[1].upper() if other and not sheet else None,
    )


_CONTENTS_TEXT = {
    "parts": ("parts list", "It has every part once, with its total quantity."),
    "structure": ("structure", "It has all levels, with quantities per assembly and in total."),
    "direct": ("direct components", "It has the first level only."),
}
_FORMAT_TEXT = {"xlsx": "Excel", "csv": "CSV"}
_LIBRARY_ANSWER = (
    "The Library page exports a list of items. Search and filter there until it shows what you "
    "need, then click Export. The file has all pages of the list, as Excel or CSV."
)
_WHICH_ANSWER = (
    "Which BOM do you want to export? Open the assembly, or name its item number, for example "
    "“Export the parts list of ASM-1001”."
)


def _unknown_number(message: str, revision_code: str | None) -> str | None:
    """A word that looks like an item number, for an answer about the one that is not found."""
    for word in message.split():
        token = word.strip(".,;:!?\"'()[]“”‘’")
        if token.casefold() in {"1st", (revision_code or "").casefold()}:
            continue
        if re.search(r"\d", token) and (re.search(r"[a-z_-]", token, re.I) or len(token) > 2):
            return token
    return None


def _find(
    db: Session, principal: Principal, context: AssistantContext, message: str,
    request: ExportRequest,
) -> tuple[Item, Revision] | str:
    """The assembly that is meant, or why there is none."""
    from modelryx.api.items import readable_item_revision
    from modelryx.assistant.follow_up import named_item, visible_revisions

    pointer = named_item(db, principal, message)
    if pointer is None and (number := _unknown_number(message, request.revision_code)):
        return f"I can't find an item {number} that you may read."
    if pointer is None or (context.item and pointer.item_id == context.item.item_id):
        # The revision that is open, which can be another than the current one.
        pointer = context.item or pointer
    if pointer is None:
        return _LIBRARY_ANSWER if request.subject == "open" else _WHICH_ANSWER
    item = db.get(Item, pointer.item_id)
    if item is None or item.status != "ACTIVE":
        raise HTTPException(status_code=404, detail="Item not found")
    if request.revision_code:
        revisions = visible_revisions(db, principal, item)
        code = request.revision_code.casefold()
        for revision in revisions:
            if revision.revision_code.casefold() == code:
                return item, revision
        codes = ", ".join(row.revision_code for row in revisions) or "none"
        return (
            f"{item.part_number} has no revision {request.revision_code} that you may read. "
            f"Readable revisions: {codes}."
        )
    revision_id = pointer.revision_id or item.current_revision_id
    if revision_id is None:
        return f"{item.part_number} has no revision yet."
    return item, readable_item_revision(db, item.id, revision_id, principal)


def answer_export_request(
    db: Session, principal: Principal, context: AssistantContext, message: str
) -> tuple[str, tuple[Item, Revision] | None, AssistantExportAction | None]:
    """The answer, what it is about, and the button."""
    request = parse_export_request(message) or ExportRequest("open")
    if request.subject == "list":
        return _LIBRARY_ANSWER, None, None
    found = _find(db, principal, context, message, request)
    if isinstance(found, str):
        return found, None, None
    item, revision = found
    name = f"{item.part_number}, revision {revision.revision_code}"
    if item.part_type != "ASSEMBLY":
        return f"{item.part_number} is a part, so it has no BOM to export.", found, None
    try:
        bom = read_bom(revision.id, db, principal, 1)
    except HTTPException as exc:
        if exc.status_code not in {403, 409}:
            raise
        return f"The BOM of {name} cannot be exported: {exc.detail}.", found, None
    if not bom.occurrences:
        return f"No components are recorded for {name}, so there is nothing to export.", found, None
    title, about = _CONTENTS_TEXT[request.contents]
    if revision.lifecycle_state == "WORKING":
        state = "This is the working BOM, which can still change."
    elif revision.lifecycle_state == "SUPERSEDED":
        state = "This revision is superseded by a newer one."
    else:
        state = f"This revision is {revision.lifecycle_state.lower()}."
    refused = (
        f"There is no export as {request.other_format}, only as Excel or CSV. "
        if request.other_format else ""
    )
    answer = (
        f"{refused}The {title} of {name} is ready to export as {_FORMAT_TEXT[request.format]}. "
        f"{about} {state} The Structure page has the other contents and formats."
    )
    return answer, found, AssistantExportAction(
        item_id=item.id,
        revision_id=revision.id,
        item_number=item.part_number,
        revision_code=revision.revision_code,
        contents=request.contents,
        format=request.format,
    )
