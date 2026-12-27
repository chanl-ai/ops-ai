"""A word a document prints where an amount goes, by failure mode: Free, Included, Waived or TBD refused as a row error,
so the one repair ask sends back a right row and a second answer that repeats it fails the read; Free, Included and
Waived saved as no amount flagged as the wrong type, where the row should hold a zero amount and keep the word; TBD,
which means the price is not set yet, saved as 0, which reads as free; the same words in a field outside a list saved
as 0 at full confidence. Text with no amount meaning in it, such as "see attached note", stays a row error."""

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
ZERO_WORDS = ("Free", "Included", "Waived")
WORDS = (*ZERO_WORDS, "TBD")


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


def test_free_included_and_waived_save_as_zero_with_the_word_kept_and_tbd_as_no_amount_for_review() -> None:
    """Every word keeps its row and the word as printed. The three that mean nothing is charged hold 0; TBD means the
    price is not set, so its cell holds no value and a person checks it."""
    texts = {1: "\n".join(f"Item {n}  {word}" for n, word in enumerate(WORDS, 1))}
    _, out = scored([LINES], answer_of(*WORDS), texts, set(), file_id="f_1", many=False, review_below=None, floor=0.8)
    saved: Any = cast(Any, out)["fields"]["lines"]
    cells = [r["cells"]["amount"] for r in saved["rows"]]
    assert [c["extractedValue"] for c in cells] == list(WORDS), cells
    assert [c["value"] for c in cells] == [0, 0, 0, None], cells
    assert not any("rejected" in c for c in cells[: len(ZERO_WORDS)]), cells
    assert cells[-1]["needsReview"] is True, cells[-1]
    assert [v["amount"] for v in saved["value"]] == [0, 0, 0, None], saved["value"]


def test_an_amount_word_in_a_field_outside_a_list_has_no_value_and_goes_to_review() -> None:
    """A field that reads Free or TBD is not a priced line; nothing marks it as an amount of 0, so it is kept as said,
    with no value, for a person to settle."""
    fields: list[FieldDefinition] = [
        {"key": "amount_due", "type": "money"},
        {"key": "setup_fee", "type": "money"},
    ]
    answer: Any = {
        "amount_due": {"value": "TBD", "quote": "Amount due: TBD", "page": 1},
        "setup_fee": {"value": "Free", "quote": "Setup fee: Free", "page": 1},
    }
    texts = {1: "Amount due: TBD\nSetup fee: Free"}
    _, out = scored(fields, answer, texts, set(), file_id="f_1", many=False, review_below=None, floor=0.8)
    results: Any = cast(Any, out)["fields"]
    assert [results[k]["value"] for k in ("amount_due", "setup_fee")] == [None, None], results
    assert [results[k]["needsReview"] for k in ("amount_due", "setup_fee")] == [True, True], results
    assert [results[k]["extractedValue"] for k in ("amount_due", "setup_fee")] == ["TBD", "Free"], results
