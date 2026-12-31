# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""XLSX workbooks and CSV files. Each sheet becomes a section holding one table.

The first non-empty row is the header row. A workbook's cells read as a person sees them, by each cell's number format:
0.05 formatted as a percent is "5.0%", a currency format keeps its sign, thousands separators and decimals, a formula
gives its computed value, a whole number stored as a float is written without `.0`, and dates are ISO strings. Hidden
sheets are left out: they hold workings nobody meant to publish. `picture_sheets` gives the pictures of a sheet with no
cells, for a caller that can show them to a model. `workbook_sheets` is the one reader of a workbook's cells: as shown
for knowledge and for the Markdown an extraction reads, and as stored (its default) for `spreadsheet_rows`, whose caller
is a workflow batch that coerces each value by its input's type.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from fractions import Fraction
from typing import Any, NamedTuple

from openpyxl import load_workbook
from openpyxl.packaging import relationship as _relationship
from openpyxl.xml.constants import ARC_CORE

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder, UnreadableFileError
from ops_ingest.parsers.text import decode

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_ROWS_PER_SHEET = 50_000
relationship: Any = _relationship  # its functions carry no types


_QUOTED = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.')
_CURRENCY = re.compile(r"[$£€¥]")
#: A currency tag, `[$€-407]`: the sign to show, then a locale. `[$-409]` names a locale and no sign.
_TAG = re.compile(r"\[\$([^\]-]*)(?:-[^\]]*)?\]")
_BRACKETED = re.compile(r"\[[^\]]*\]")
#: A fraction format, `# ?/?` or `# ??/16`: an optional whole part, then the places or the fixed value under the line.
_FRACTION = re.compile(r"(?:([0#?]+) +)?[0#?]+/([0#?]+|\d+)")
_PLACES = re.compile(r"\.([0#?]+)")


def _number(value: float, number_format: str) -> str:
    """A number as its cell shows it. Only the format's first part (positive numbers) is read, and of it the percent
    sign, a currency sign and which side of the number it stands on, thousands separators and the decimal places."""
    first = number_format.split(";", maxsplit=1)[0]
    digits = _QUOTED.sub("", first)
    if digits in ("", "General", "@") or not re.search(r"[0#?]", digits):
        whole = isinstance(value, int) or value.is_integer()
        return str(int(value)) if whole else format(value, ".15g")
    if (fraction := _FRACTION.search(digits)) and "%" not in digits:
        return _fraction(value, whole=fraction.group(1) is not None, under=fraction.group(2))
    places = len(found.group(1)) if (found := _PLACES.search(digits)) else 0
    if "%" in digits:
        return f"{value * 100:.{places}f}%"
    if "E+" in digits.upper() or "E-" in digits.upper():
        return f"{value:.{places}E}"
    text = f"{value:,.{places}f}" if "," in digits else f"{value:.{places}f}"
    sign, at = _currency(first)
    if not sign:
        return text
    if at < (found.start() if (found := re.search(r"[0#?]", first)) else at + 1):
        return f"-{sign}{text[1:]}" if text.startswith("-") else f"{sign}{text}"
    return f"{text} {sign}"


def _fraction(value: float, *, whole: bool, under: str) -> str:
    """A number as a fraction format shows it: `1 1/2`, `3/2` without a whole part, `2` when nothing is left over.
    `under` is the format's part below the line: placeholders give the most digits, a number is the value itself."""
    amount = Fraction(abs(value))
    if under.isdigit() and int(under) > 0:
        part = Fraction(round(amount * int(under)), int(under))
        over, below = part.numerator * (int(under) // part.denominator), int(under)
    else:
        part = amount.limit_denominator(10 ** len(under) - 1)
        over, below = part.numerator, part.denominator
    sign = "-" if value < 0 and over else ""
    if not whole:
        return f"{sign}{over}/{below}" if over % below else f"{sign}{over // below}"
    units, left = divmod(over, below)
    if not left:
        return f"{sign}{units}"
    return f"{sign}{units} {left}/{below}" if units else f"{sign}{left}/{below}"


def _currency(first: str) -> tuple[str, int]:
    """The currency sign a format shows and where in the format it stands: the sign its tag names, or else one
    written in the format itself. The `$` that opens a tag is never the sign."""
    tag = _TAG.search(first)
    if tag and tag.group(1):
        return tag.group(1), tag.start()
    written = _CURRENCY.search(_BRACKETED.sub(lambda m: " " * len(m.group()), first))
    return (written.group(), written.start()) if written else ("", 0)


def _stored(value: object) -> str:
    """A cell's stored value as text: a whole number without `.0`, a date as an ISO string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time(0) else value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value).strip()


def _shown(cell: Any) -> str:
    """One workbook cell as a person sees it: a number by its cell's format, anything else as stored."""
    value: object = cell.value
    if isinstance(value, int | float) and not isinstance(value, bool):
        return _number(value, str(getattr(cell, "number_format", None) or "General"))
    return _stored(value)


def _sheets(workbook: Any, *, as_shown: bool, hidden: bool) -> list[tuple[str, list[list[str]]]]:
    return [
        (sheet.title, [[_shown(c) if as_shown else _stored(c.value) for c in row] for row in sheet.iter_rows()])
        for sheet in workbook.worksheets
        if hidden or sheet.sheet_state == "visible"
    ]


def workbook_sheets(data: bytes, *, as_shown: bool = False) -> list[tuple[str, list[list[str]]]]:
    """Each sheet of a workbook as its name and its rows of cells, in sheet order; a formula reads as the value the
    workbook last computed for it. By default every sheet with each cell's stored value, which is what a caller that
    computes with the values needs. With `as_shown`, what a person reading the workbook sees: each cell by its number
    format, and the visible sheets only."""
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return _sheets(workbook, as_shown=as_shown, hidden=not as_shown)
    finally:
        workbook.close()


class SheetPicture(NamedTuple):
    """A picture on a sheet that has no cells, and the page of the workbook's reading it is."""

    page: int
    sheet: str
    data: bytes


def picture_sheets(data: bytes) -> list[SheetPicture]:
    """The pictures of the visible sheets that hold nothing else, in sheet order, each a page after the one the cells
    are read into. A picture is taken as the workbook keeps it: printed, a wide one is cut over several pages. A
    chart is not one: its numbers are cells of another sheet."""
    found: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        names = set(package.namelist())
        if not any(n.startswith("xl/media/") for n in names):
            return []

        def related(path: str, kind: str) -> list[str]:
            rels = str(relationship.get_rels_path(path))
            links: list[Any] = list(relationship.get_dependents(package, rels)) if rels in names else []
            return [str(r.target) for r in links if r.Type.endswith(f"/{kind}") and r.target in names]

        workbook: Any = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            cells = False
            for sheet in (s for s in workbook.worksheets if s.sheet_state == "visible"):
                if any(_stored(c.value) for row in sheet.iter_rows() for c in row):
                    cells = True
                    continue
                for drawing in related(sheet._worksheet_path, "drawing"):
                    found += [(sheet.title, package.read(p)) for p in related(drawing, "image")]
        finally:
            workbook.close()
    return [SheetPicture(n, name, picture) for n, (name, picture) in enumerate(found, start=2 if cells else 1)]


def _add_sheet(builder: DocumentBuilder, name: str, rows: list[list[str]], keep: bool) -> None:
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    if len(rows) > MAX_ROWS_PER_SHEET + 1:
        builder.warnings.append(
            f"Sheet {name} has {len(rows) - 1} rows; only the first {MAX_ROWS_PER_SHEET} were read."
        )
        rows = rows[: MAX_ROWS_PER_SHEET + 1]
    builder.heading(name, 1)
    builder.table(rows[0], rows[1:], sheet=name, keep_as_table=keep)


def _csv_rows(data: bytes) -> list[list[str]]:
    text = decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)]


def spreadsheet_rows(data: bytes, *, filename: str) -> tuple[list[str], list[dict[str, str]]]:
    """A CSV or the first sheet of an Excel workbook as its header row and one dict per row after it, keyed by the
    header (a batch starts one run per row). Values are the ones the cells store, never their formatted text: the batch
    coerces each by its workflow input's type. Blank rows are left out; the dialect of a CSV is sniffed as `parse_csv`
    does, so a quoted comma stays inside its value. Raises UnreadableFileError for a workbook that cannot be opened."""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        try:
            sheets = workbook_sheets(data)
        except (zipfile.BadZipFile, KeyError) as exc:
            raise UnreadableFileError(filename, "an Excel") from exc
        rows = sheets[0][1] if sheets else []
    else:
        rows = _csv_rows(data)
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return [], []
    header = rows[0]
    return header, [{h: (r[i] if i < len(r) else "") for i, h in enumerate(header)} for r in rows[1:]]


def parse_xlsx(
    data: bytes,
    *,
    filename: str,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
) -> ParsedDocument:
    parsing = parsing or ParsingSettings()
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise UnreadableFileError(filename, "an Excel") from exc
    builder = DocumentBuilder()
    try:
        for name, rows in _sheets(workbook, as_shown=True, hidden=False):
            _add_sheet(builder, name, rows, parsing.tables)
        props = workbook.properties
        # openpyxl fills in what a workbook does not say: itself as the author and now as the date.
        author = props.creator if props.creator != "openpyxl" else None
        dated = _says_modified(data)
        title = props.title or None
        source = SourceMetadata(
            filename=filename,
            mime_type=XLSX_MIME,
            size_bytes=len(data),
            title=title,
            author=author or None,
            modified=props.modified.isoformat() if dated and props.modified else None,
            fields=fields or {},
        )
    finally:
        workbook.close()
    return builder.build(title=title, source=source)


def _says_modified(data: bytes) -> bool:
    """Whether the workbook's own properties carry the date it was last changed."""
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        return ARC_CORE in package.namelist() and b":modified" in package.read(ARC_CORE)


def parse_csv(
    data: bytes,
    *,
    filename: str,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
) -> ParsedDocument:
    parsing = parsing or ParsingSettings()
    rows = _csv_rows(data)
    builder = DocumentBuilder()
    _add_sheet(builder, filename.rsplit(".", 1)[0], rows, parsing.tables)
    source = SourceMetadata(filename=filename, mime_type="text/csv", size_bytes=len(data), fields=fields or {})
    return builder.build(title=None, source=source)
