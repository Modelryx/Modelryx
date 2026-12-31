"""Reads a table from an Excel or CSV file. It knows nothing about what is in it.

The counterpart of ``table_export``. An Excel file is a ZIP file of XML files; only the cells of
the first visible sheet are read, so no library is needed for it.
"""

from __future__ import annotations

import csv
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree

Value = str | int | float | bool | None
MAX_BYTES = 10 * 1024 * 1024
# An Excel file is compressed; this limits what it may unpack to.
MAX_XML_BYTES = 100 * 1024 * 1024
MAX_ROWS = 2000
MAX_COLUMNS = 100
MAX_TEXT = 2000
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CELL = re.compile(r"([A-Z]{1,3})\d+")


class TableError(ValueError):
    """The file cannot be read; the message is safe to show to the user."""


@dataclass
class SourceTable:
    columns: list[str]
    rows: list[list[Value]]
    # The row number of each row in the file, as Excel shows it.
    lines: list[int]


def read_table(
    content: bytes, filename: str, *, max_rows: int = MAX_ROWS, max_text: int = MAX_TEXT
) -> SourceTable:
    """The first row that is not empty has the titles of the columns."""
    if not content:
        raise TableError("The file is empty")
    if len(content) > MAX_BYTES:
        raise TableError(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    if content.startswith(b"PK\x03\x04"):
        rows = _xlsx(content, max_rows)
    elif filename.casefold().endswith((".xlsx", ".xlsm", ".xls")) or content.startswith(
        b"\xd0\xcf\x11\xe0"
    ):
        raise TableError("This Excel file cannot be read. Save it as .xlsx or CSV and try again")
    else:
        rows = _csv(content)
    return _table(rows, max_rows, max_text)


def _clean(value: Value, max_text: int) -> Value:
    if not isinstance(value, str):
        return value
    text = " ".join(value.replace("\x00", "").split())
    if len(text) > max_text:
        raise TableError(f"A cell has more than {max_text} characters")
    return text or None


def _table(
    numbered: list[tuple[int, list[Value]]], max_rows: int, max_text: int
) -> SourceTable:
    cleaned = [(line, [_clean(value, max_text) for value in row]) for line, row in numbered]
    filled = [row for row in cleaned if any(value is not None for value in row[1])]
    if len(filled) < 2:
        raise TableError("The file needs a row with column titles and at least one more row")
    if len(filled) - 1 > max_rows:
        raise TableError(
            f"The file has {len(filled) - 1:,} rows, and one import can have {max_rows:,}. "
            "Split it into several files"
        )
    width = max(
        index + 1 for _, row in filled for index, value in enumerate(row) if value is not None
    )
    if width > MAX_COLUMNS:
        raise TableError(f"The file has more than {MAX_COLUMNS} columns")
    padded = [(line, (row + [None] * width)[:width]) for line, row in filled]
    titles = [
        str(value) if value is not None else f"Column {index}"
        for index, value in enumerate(padded[0][1], start=1)
    ]
    return SourceTable(titles, [row for _, row in padded[1:]], [line for line, _ in padded[1:]])


def _unquoted(text: str) -> str:
    """Without the apostrophe that ``table_export`` puts before what could be a formula."""
    return text[1:] if text[:1] == "'" and text[1:2] in ("=", "+", "-", "@") else text


def _csv(content: bytes) -> list[tuple[int, list[Value]]]:
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    else:
        # Excel on Windows saves "CSV" in the code page of the PC.
        encodings = ["utf-8-sig", "cp1252"]
    for encoding in encodings:
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise TableError("The text of this file cannot be read. Save it as CSV UTF-8")
    first = next((line for line in text.splitlines() if line.strip()), "")
    # Excel writes the separator of the PC's region.
    separator = max(";\t,", key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=separator)
    rows: list[tuple[int, list[Value]]] = []
    start = 1
    try:
        for row in reader:
            rows.append((start, [_unquoted(value) for value in row]))
            start = reader.line_num + 1
    except csv.Error as error:
        raise TableError(f"Line {reader.line_num} of the CSV file cannot be read") from error
    return rows


def _xlsx(content: bytes, max_rows: int) -> list[tuple[int, list[Value]]]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            return _sheet(book, max_rows)
    except TableError:
        raise
    except (
        zipfile.BadZipFile,
        ElementTree.ParseError,
        KeyError,
        ValueError,
        IndexError,
        NotImplementedError,
        RuntimeError,
        OSError,
        EOFError,
    ) as error:
        raise TableError(
            "This Excel file cannot be read. Save it as .xlsx or CSV and try again"
        ) from error


def _part(book: zipfile.ZipFile, name: str) -> ElementTree.Element:
    # The size is checked while unpacking, since the one that the file states can be wrong.
    with book.open(name) as stream:
        data = stream.read(MAX_XML_BYTES + 1)
    if len(data) > MAX_XML_BYTES:
        raise TableError("This Excel file is too large")
    # No Excel file has these, and they can make a small file grow without limit.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise TableError("This Excel file cannot be read")
    return ElementTree.fromstring(data)


def _text(element: ElementTree.Element) -> str:
    """The text of a cell, also when parts of it are formatted, without phonetic hints."""
    parts = [element.findtext(f"{_MAIN}t") or ""]
    parts += [run.findtext(f"{_MAIN}t") or "" for run in element.findall(f"{_MAIN}r")]
    return "".join(parts)


def _column(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - 64
    return number - 1


def _sheet(book: zipfile.ZipFile, max_rows: int) -> list[tuple[int, list[Value]]]:
    workbook = _part(book, "xl/workbook.xml")
    sheets = workbook.findall(f"{_MAIN}sheets/{_MAIN}sheet")
    sheet = next(row for row in [*sheets, None] if row is None or not row.get("state"))
    if sheet is None:
        raise TableError("The Excel file has no visible sheet")
    links = {row.get("Id"): row for row in _part(book, "xl/_rels/workbook.xml.rels")}
    target = links[sheet.get(_REL_ID)].get("Target") or ""
    path = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
    shared = (
        [_text(row) for row in _part(book, "xl/sharedStrings.xml").findall(f"{_MAIN}si")]
        if "xl/sharedStrings.xml" in book.namelist()
        else []
    )
    rows: list[tuple[int, list[Value]]] = []
    line = 0
    for row in _part(book, posixpath.normpath(path)).iter(f"{_MAIN}row"):
        line = int(row.get("r") or line + 1)
        cells: list[Value] = []
        for cell in row.findall(f"{_MAIN}c"):
            place = _CELL.fullmatch(cell.get("r") or "")
            index = _column(place.group(1)) if place else len(cells)
            value = _cell(cell, shared)
            if value is None or value == "":
                continue
            if index >= MAX_COLUMNS:
                raise TableError(f"The file has more than {MAX_COLUMNS} columns")
            cells.extend([None] * (index + 1 - len(cells)))
            cells[index] = value
        rows.append((line, cells))
        if len(rows) > max_rows * 10:
            raise TableError(f"The sheet has too many rows. One import can have {max_rows:,}")
    return rows


def _cell(cell: ElementTree.Element, shared: list[str]) -> Value:
    kind = cell.get("t") or "n"
    if kind == "inlineStr":
        inline = cell.find(f"{_MAIN}is")
        return _text(inline) if inline is not None else None
    raw = cell.findtext(f"{_MAIN}v")
    if raw is None:
        return None
    if kind == "s":
        return shared[int(raw)]
    if kind == "b":
        return raw == "1"
    if kind == "n":
        number = float(raw)
        # Excel stores 0.1 + 0.2 with all its digits, but shows and means 15 of them.
        number = float(f"{number:.15g}")
        return int(number) if number.is_integer() and abs(number) < 1e15 else number
    # An error such as #N/A is no value.
    return None if kind == "e" else raw
