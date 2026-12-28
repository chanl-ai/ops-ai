# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`table_rows`: one `row` chunk per table row, with columns used by role (spec 14.4 to 14.6).

| Role | In `text` | In `indexed_text` | In `metadata` |
|---|---|---|---|
| searchable | yes | yes | no (the key column also as `row_key`) |
| metadata | yes | no | yes, under its snake_case name |
| ignored | no | no | no |

Columns the settings do not name are searchable. With no key column, the first searchable column is
the key. The key column is always searchable, so a row can be found by the value that names it. A table's caption
is searchable on each of its rows, and is not part of the text an answer cites.

Beside a text splitter only a lookup table of at most `MAX_ROWS` rows is split into rows (`qualifies`);
`keep_lookup_tables` returns every other table to its section's text first, so a table is never left out of both. A
source with `table_rows` alone splits every table into rows, of any length.
"""

from __future__ import annotations

import re
from decimal import Decimal

from ops_contracts.amounts import SCALES
from ops_ingest.models import Chunk, ColumnRole, Paragraph, ParsedDocument, Section, Table, TableColumn
from ops_ingest.strategies.base import SplitContext
from ops_ingest.text import snake_case

_BAND_HEADER = re.compile(r"band|amount|range", re.IGNORECASE)
_NUMBER = rf"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*({'|'.join(SCALES)})?"
# The least a table needs to be looked up by row: a header and a value to find by it need two columns, and one row
# alone is a statement rather than a list to choose from.
MIN_COLUMNS, MIN_ROWS = 2, 2
# The most rows of a table that a document source turns into pieces beside a text splitter. A row piece is embedded and
# indexed on its own and a spreadsheet sheet holds up to 50,000 rows, where the text split writes about one piece per
# seven rows, so an export or a ledger would multiply a source's pieces by the table's length. A table over it stays
# text; a source that splits by rows alone asked for every row and is not held to it. 500 is above any fee or rate
# schedule a policy document prints and below the size where one table outweighs the rest of its source.
MAX_ROWS = 500


def column_count(table: Table) -> int:
    """The wider of the headers and the widest row, so a row longer than its headers loses no cell."""
    return max([len(table.headers), *(len(row) for row in table.rows)])


def qualifies(table: Table) -> bool:
    """Whether the table is a lookup table: at least `MIN_COLUMNS` columns, `MIN_ROWS` rows with a cell filled, and no
    more than `MAX_ROWS` rows."""
    filled = sum(1 for row in table.rows if any(cell.strip() for cell in row))
    return column_count(table) >= MIN_COLUMNS and filled >= MIN_ROWS and len(table.rows) <= MAX_ROWS


def column_names(table: Table) -> list[str]:
    """One distinct name per column: a blank or missing header is `Column N`, and a repeat of a name takes its count
    (`Fee`, `Fee (2)`), so no two cells of a row share a name and none is merged or dropped."""
    names: list[str] = []
    taken: set[str] = set()
    for n in range(column_count(table)):
        base = " ".join(table.headers[n].split()) if n < len(table.headers) else ""
        base = base or f"Column {n + 1}"
        name, count = base, 1
        while name.lower() in taken:
            count += 1
            name = f"{base} ({count})"
        taken.add(name.lower())
        names.append(name)
    return names


def keep_lookup_tables(document: ParsedDocument) -> ParsedDocument:
    """`document` with each table that is not a lookup table as a paragraph of its text, where it stood. The caller's
    document is not changed."""
    if all(qualifies(table) for table in document.tables):
        return document
    sections = [
        section.model_copy(
            update={
                "blocks": [
                    Paragraph(text=block.as_text(), page=block.page, furniture=block.furniture, main=block.main)
                    if isinstance(block, Table) and not qualifies(block)
                    else block
                    for block in section.blocks
                ]
            }
        )
        for section in document.sections
    ]
    return document.model_copy(update={"sections": sections})


def _num(digits: str, suffix: str | None) -> float:
    return float(Decimal(digits.replace(",", "")) * (SCALES[suffix.casefold()] if suffix else 1))


def parse_band(value: str) -> tuple[float, float | None] | None:
    """`<= $250,000` → (0, 250000); `$250,001 - $500,000` → (250001, 500000); `500k+` → (500000, None)."""
    v = value.strip()
    if m := re.fullmatch(rf"(?:<=|\u2264|up to|under|below|<)\s*{_NUMBER}", v, re.IGNORECASE):
        return (0.0, _num(m.group(1), m.group(2)))
    if m := re.fullmatch(rf"(?:>=|\u2265|over|above|>|from)\s*{_NUMBER}", v, re.IGNORECASE):
        return (_num(m.group(1), m.group(2)), None)
    if m := re.fullmatch(rf"{_NUMBER}\s*(?:\+|and above|or more)", v, re.IGNORECASE):
        return (_num(m.group(1), m.group(2)), None)
    if m := re.fullmatch(rf"{_NUMBER}\s*(?:-|\u2013|to)\s*{_NUMBER}", v, re.IGNORECASE):
        return (_num(m.group(1), m.group(2)), _num(m.group(3), m.group(4)))
    if m := re.fullmatch(_NUMBER, v, re.IGNORECASE):
        n = _num(m.group(1), m.group(2))
        return (n, n)
    return None


def resolve_columns(headers: list[str], configured: list[TableColumn]) -> tuple[dict[str, ColumnRole], str | None]:
    """Return each header's role and the key header."""
    by_name = {c.name.strip().lower(): c for c in configured}
    roles: dict[str, ColumnRole] = {}
    key: str | None = None
    for header in headers:
        column = by_name.get(header.strip().lower())
        role: ColumnRole = column.role if column else "searchable"
        if column and column.key:
            role = "searchable"
            key = header
        roles[header] = role
    if key is None:
        key = next((h for h in headers if roles[h] == "searchable"), None)
    return roles, key


def split_table(table: Table, section: Section, ctx: SplitContext) -> list[Chunk]:
    names = column_names(table)
    roles, key = resolve_columns(names, ctx.settings.columns)
    known = {name.lower() for name in names}
    for column in ctx.settings.columns:
        if column.name.strip().lower() not in known:
            ctx.notes.append(f"Column {column.name} is not in the table; its role was not applied.")

    chunks: list[Chunk] = []
    for row in table.rows:
        cells = dict(zip(names, row + [""] * (len(names) - len(row)), strict=True))
        text_lines = [f"{h}: {cells[h]}" for h in names if roles[h] != "ignored" and cells[h]]
        indexed_lines = [f"{h}: {cells[h]}" for h in names if roles[h] == "searchable" and cells[h]]
        metadata = {snake_case(h): cells[h] for h in names if roles[h] == "metadata" and cells[h]}
        if key is not None:
            metadata["row_key"] = cells[key]
        if table.caption:
            metadata["table_caption"] = table.caption
        if table.sheet:
            metadata["sheet"] = table.sheet

        band: tuple[float, float | None] | None = None
        for header in names:
            if roles[header] == "searchable" and _BAND_HEADER.search(header) and cells[header]:
                band = parse_band(cells[header])
                if band is None:
                    ctx.notes.append(f"Band {cells[header]!r} in column {header} did not parse and is stored as text.")
                break

        text = "\n".join(text_lines)
        if not text:
            continue
        # The caption is not in `text`, which an answer cites; it is searched on every row so a question that names the
        # table ("annual fees by card") reaches its rows.
        searchable = [table.caption, *indexed_lines] if table.caption else indexed_lines
        chunks.append(
            Chunk(
                index=0,
                kind="row",
                text=text,
                indexed_text="\n".join(searchable),
                section_path=list(section.heading_path),
                metadata=metadata,
                page=table.page,
                row_band=band,
            )
        )
    return chunks
