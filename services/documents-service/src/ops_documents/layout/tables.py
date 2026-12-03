# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Table cells tied to their row label and column header."""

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


def cells(table: Table, page: Page) -> list[Cell]:
    raise NotImplementedError
