# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Table cells tied to their row label and column header. A cell takes the header printed above its own column and the
label printed at the start of its own row; a column with no header gets none rather than a neighbour's."""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from ops_documents.layout.words import Page, Table


@dataclass(frozen=True)
class Cell:
    table: str
    row: int
    col: int
    row_label: str | None
    column: str | None
    text: str
    sources: tuple[str, ...]


def text_of(ids: list[str], page: Page) -> str | None:
    """The words' text in the order given, or None when the cell holds no word the page knows."""
    by_id = {w.id: w for w in page.words}
    words = [by_id[i].text for i in ids if i in by_id]
    return " ".join(words) if words else None


def headers(table: Table, page: Page) -> list[str | None]:
    return [text_of(ids, page) for ids in table.grid[0]] if table.grid else []


def cells(table: Table, page: Page) -> list[Cell]:
    """Every data cell (row 1 on, column 1 on), empty ones included, so a missing value is visible to the checks."""
    heads, out = headers(table, page), list[Cell]()
    for r, row in enumerate(table.grid[1:], start=1):
        label = text_of(row[0], page) if row else None
        for c, ids in enumerate(row[1:], start=1):
            column = heads[c] if c < len(heads) else None
            out.append(Cell(table.id, r, c, label, column, text_of(ids, page) or "", tuple(ids)))
    return out


def split(table: Table, page: Page) -> list[Table]:
    """Docling reads two statements stacked under each other as one table. A row with a label and no values is a
    section title only when it opens the table or the row after it repeats the header row: the table is cut there and
    the title dropped. Any other such row is a data row that lost its values, and stays so its column sum fails."""
    texts = [[text_of(c, page) for c in row] for row in table.grid]

    def label_only(row: list[str | None]) -> bool:
        return bool(row and row[0]) and not any(row[1:])

    header = next((row for row in texts if not label_only(row)), None)
    cuts = [r for r, row in enumerate(texts)
            if label_only(row) and (r == 0 or (r + 1 < len(texts) and texts[r + 1] == header))]  # fmt: skip
    if not cuts:
        return [table]
    bounds = [*cuts, len(table.grid)]
    parts = [table.grid[a + 1 : b] for a, b in itertools.pairwise(bounds)]
    if cuts[0] > 0:
        parts.insert(0, table.grid[: cuts[0]])
    tables = [Table(f"{table.id}.{i}", table.page, g) for i, g in enumerate(p for p in parts if len(p) > 1)]
    if len(tables) > 1:
        page.problems.append({"check": f"tables_merged:{table.id}", "why": f"one table read, split into {len(tables)}"})
    return tables
