"""A word a document prints in a list row's amount column, by failure mode: Free, Included, Waived or TBD refused as a
row error, so the one repair ask sends back a right row and a second answer that repeats it fails the read; the same
word saved as no amount, flagged as a wrong type, where the row should hold a zero amount and keep the word. Text with
no amount meaning in it, such as "see attached note", stays a row error."""

from __future__ import annotations

import re
from typing import Any, cast

from ops_extract.checks import answer_schema
from ops_extract.prompt import schema_errors
from ops_extract.result import scored
from ops_extract.shapes import FieldDefinition

LINES: FieldDefinition = {
    "key": "lines",
    "type": "list",
    "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
}
WORDS = ("Free", "Included", "Waived", "TBD")


def answer_of(*amounts: str) -> dict[str, Any]:
    """A reply with one row per text, the text in the row's amount column."""
    rows = [
        {"quote": f"Item {n}  {text}", "page": 1, "cells": {"description": f"Item {n}", "amount": text}}
        for n, text in enumerate(amounts, 1)
    ]
    return {"lines": {"rows": rows}}


def test_a_word_in_the_amount_column_is_not_a_row_error_but_text_with_no_amount_meaning_still_is() -> None:
    """Rows 1 to 4 print a word where an amount goes; row 5 is a note. Only row 5 is sent back."""
    errors = schema_errors(answer_of(*WORDS, "see attached note"), answer_schema([LINES]))
    named = {int(n) for e in errors for n in re.findall(r"\brow (\d+)\b", e, re.IGNORECASE)}
    assert named == {len(WORDS) + 1}, errors
    assert any("amount" in e for e in errors), errors


def test_a_word_in_the_amount_column_is_saved_as_a_zero_amount_with_the_word_kept() -> None:
    """The row keeps its place in the list with an amount of 0 and the word as printed, not as no amount marked as the
    wrong type."""
    texts = {1: "\n".join(f"Item {n}  {word}" for n, word in enumerate(WORDS, 1))}
    _, out = scored([LINES], answer_of(*WORDS), texts, set(), file_id="f_1", many=False, review_below=None, floor=0.8)
    saved: Any = cast(Any, out)["fields"]["lines"]
    cells = [r["cells"]["amount"] for r in saved["rows"]]
    assert [c["value"] for c in cells] == [0, 0, 0, 0], cells
    assert [c["extractedValue"] for c in cells] == list(WORDS), cells
    assert not any("rejected" in c for c in cells), cells
    assert [v["amount"] for v in saved["value"]] == [0, 0, 0, 0], saved["value"]
