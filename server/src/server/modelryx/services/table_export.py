"""Writes a table as an Excel or CSV file. It knows nothing about what is in it.

See docs/architecture/bom-export.md.
"""

import csv
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import xlsxwriter

ExportFormat = Literal["xlsx", "csv"]
Cell = str | int | float | datetime | None
MEDIA_TYPES: dict[str, str] = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8",
}
# Excel has no more levels of groups, and no longer texts in a cell.
MAX_GROUP_LEVEL = 7
MAX_CELL_TEXT = 32_767
# What a spreadsheet can take for the start of a formula.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass(frozen=True)
class Column:
    title: str
    width: int = 14


@dataclass
class Table:
    name: str
    columns: Sequence[Column]
    rows: list[Sequence[Cell]]
    # For each row how deep it is below the top, to fold what belongs together. Excel only.
    levels: list[int] | None = None
    # What the file is about, on a sheet of its own. Excel only.
    about: list[tuple[str, Cell]] = field(default_factory=list)


def words(code: str) -> str:
    """``IN_APPROVAL`` as a person reads it."""
    return code.replace("_", " ").capitalize()


def write_table(table: Table, format_: ExportFormat) -> bytes:
    return _xlsx(table) if format_ == "xlsx" else _csv(table)


def _csv_cell(value: Cell) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        text = f"{value:.6f}".rstrip("0").rstrip(".")
        return "0" if text in {"-0", ""} else text
    if isinstance(value, int):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
    text = _CONTROL.sub("", value)
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def _csv(table: Table) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\r\n")
    writer.writerow([column.title for column in table.columns])
    writer.writerows([_csv_cell(value) for value in row] for row in table.rows)
    # With the mark, Excel reads the file as UTF-8.
    return stream.getvalue().encode("utf-8-sig")


def _xlsx(table: Table) -> bytes:
    stream = io.BytesIO()
    options = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    with xlsxwriter.Workbook(stream, options) as book:
        head = book.add_format({"bold": True, "bottom": 1, "text_wrap": True, "valign": "top"})
        bold = book.add_format({"bold": True, "valign": "top"})
        moment = book.add_format({"num_format": "yyyy-mm-dd hh:mm", "align": "left"})
        wrapped = book.add_format({"text_wrap": True, "valign": "top", "align": "left"})

        def write(sheet, row: int, column: int, value: Cell, style=None) -> None:
            if value is None or value == "":
                return
            if isinstance(value, str):
                # Always as text, so that an item number such as 00123 or 1E5 stays what it is.
                sheet.write_string(row, column, _CONTROL.sub("", value)[:MAX_CELL_TEXT], style)
            elif isinstance(value, datetime):
                # Excel has no time zones. The title of the column says that it is UTC.
                sheet.write_datetime(
                    row, column, value.astimezone(UTC).replace(tzinfo=None), moment
                )
            else:
                sheet.write_number(row, column, value, style)

        sheet = book.add_worksheet(table.name)
        for index, column in enumerate(table.columns):
            sheet.set_column(index, index, column.width)
            write(sheet, 0, index, column.title, head)
        # A group belongs to the line above it.
        sheet.outline_settings(True, False, True, False)
        for number, row in enumerate(table.rows, start=1):
            level = table.levels[number - 1] if table.levels else 0
            if level:
                sheet.set_row(number, None, None, {"level": min(level, MAX_GROUP_LEVEL)})
            for index, value in enumerate(row):
                write(sheet, number, index, value)
        sheet.freeze_panes(1, 0)
        # On paper: as wide as a page, with the titles on each.
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(0)
        if table.rows:
            sheet.autofilter(0, 0, len(table.rows), len(table.columns) - 1)
        if table.about:
            about = book.add_worksheet("About this file")
            about.set_column(0, 0, 28)
            about.set_column(1, 1, 70)
            about.fit_to_pages(1, 0)
            for number, (label, value) in enumerate(table.about):
                write(about, number, 0, label, bold)
                write(about, number, 1, value, wrapped)
    return stream.getvalue()
