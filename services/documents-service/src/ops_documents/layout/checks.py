# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Checks on what was read, each a problem a person can act on: a column that does not add up to its total, a cell
under no header, a date that is not a real date, a value without its row's unit. A failed check marks the value for
review (or refuses it, for a date); it never changes the value."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ops_documents.layout.tables import cells, headers
from ops_documents.layout.words import Page

# OCR reads the micro sign as a Latin u or a Greek mu; all three are the same unit.
_MICRO = str.maketrans({"u": "µ", "μ": "µ"})
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%d.%m.%Y", "%d %B %Y", "%d %b %Y",
                 "%B %d, %Y", "%b %d, %Y")  # fmt: skip


def number(text: str) -> Decimal | None:
    """A printed amount: commas and currency signs dropped, (1,200) negative. None when it is not a number."""
    t = re.sub(r"[,\s$€£]", "", text)
    negative = t.startswith("(") and t.endswith(")")
    try:
        n = Decimal(t.strip("()"))
    except InvalidOperation:
        return None
    return -n if negative else n


def column_sums(page: Page) -> list[dict[str, str]]:
    """Each table with a Total row: every headed column must add up to its total. A data cell under no header is a
    problem of its own (header:<table>), since its column cannot be checked or named."""
    problems = list[dict[str, str]]()
    for table in page.tables:
        heads, found = headers(table, page), cells(table, page)
        if any(c.column is None and c.text for c in found):
            problems.append({"check": f"header:{table.id}", "why": "a column has values but no header"})
        totals = {c.col: c for c in found if (c.row_label or "").lower().startswith("total")}
        for col, total in totals.items():
            head, want = heads[col], number(total.text)
            if head is None or want is None:
                continue
            column = [c for c in found if c.col == col and c is not total]
            have = sum((number(c.text) or Decimal(0) for c in column), Decimal(0))
            if have != want:
                empty = [c.row_label or f"row {c.row}" for c in column if number(c.text) is None]
                why = f"{head} adds up to {have}, total says {want}" + (
                    f"; no value for {', '.join(empty)}" if empty else ""
                )
                ids = " ".join(i for c in [*column, total] for i in c.sources)
                problems.append({"check": f"sum:{table.id}:{head}", "why": why, "words": ids})
    page.problems += problems
    return problems


def units(got: dict[str, dict[str, Any]], definitions: list[dict[str, Any]]) -> list[str]:
    """Fields with a unit whose source words do not carry it; each goes to review."""
    flagged = list[str]()
    for d in definitions:
        entry, unit = got.get(d["field"]) or {}, d.get("unit")
        if not unit or entry.get("value") is None:
            continue
        if str(unit).translate(_MICRO) not in str(entry.get("quote") or "").translate(_MICRO).split():
            entry["needsReview"] = True
            flagged.append(d["field"])
    return flagged


def _real_date(text: str) -> bool:
    for fmt in _DATE_FORMATS:
        try:
            datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
        return True
    return False


def dates(got: dict[str, dict[str, Any]], definitions: list[dict[str, Any]]) -> list[str]:
    """Date fields whose words are not a real date in any accepted format; each is refused."""
    refused = list[str]()
    for d in definitions:
        entry = got.get(d["field"]) or {}
        if d.get("type") == "date" and entry.get("value") is not None and not _real_date(str(entry["value"])):
            entry.update(value=None, rejected="date", needsReview=True)
            refused.append(d["field"])
    return refused
