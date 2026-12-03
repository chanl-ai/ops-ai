# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Table cells tied to their row label and column header. A cell takes the header printed above its own column and the
label printed at the start of its own row; a column with no header gets none rather than a neighbour's."""

from __future__ import annotations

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
