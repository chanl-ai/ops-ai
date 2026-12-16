"""A list reply that does not fit, by failure mode: an error given as a path into the reply
(`lines/rows/1/cells/amount`) that neither the model re-asked nor a person can match to a row of the document; a cell
that is plain text in a money column passing the check, so its row is read as nothing and never asked again. The re-ask
reads these errors (`ops_extract.prompt.reask`), so an error that names only the bad row and column is what sends back
only the bad rows. Rows are counted from 1, as a person counts them; a column is named by its key.

The check on a money or number cell must not turn the other way: a value a document really prints (a bracketed
negative, a percent, a typographic minus, a Swiss thousands mark, a rupee sign, a footnote star, `N/A`) refused as a
row error sends back a right row, and in the second reader's or the judge's answer drops the whole second opinion."""

from __future__ import annotations

import re
from typing import Any

from ops_extract.checks import answer_schema
from ops_extract.prompt import schema_errors, schema_for
from ops_extract.shapes import FieldDefinition

LINES: FieldDefinition = {
    "key": "lines",
    "type": "list",
    "fields": [
        {"key": "description", "type": "text"},
        {"key": "amount", "type": "money"},
        {"key": "date", "type": "date"},
    ],
}


LEFT_OUT = object()


def row(n: int, **cells: Any) -> dict[str, Any]:
    """Row `n` as the model replies it; a cell given as LEFT_OUT is not in the reply at all."""
    printed = {"description": f"Item {n}", "amount": 100 * n, "date": "2026-01-05"} | cells
    return {"quote": f"Item {n}", "page": 1, "cells": {k: v for k, v in printed.items() if v is not LEFT_OUT}}


def errors_for(*rows: dict[str, Any]) -> list[str]:
    return schema_errors({"lines": {"rows": [*rows]}}, answer_schema([LINES]))


def rows_named(errors: list[str]) -> set[int]:
    return {int(n) for e in errors for n in re.findall(r"\brow (\d+)\b", e, re.IGNORECASE)}


def test_a_cell_the_schema_refuses_is_reported_by_its_row_and_column_and_good_rows_are_not_named() -> None:
    """Row 2's amount is an object and row 4 has no date; rows 1 and 3 are fine. Each error says which row and which
    column, so the repair ask can name just those two."""
    errors = errors_for(row(1), row(2, amount={"total": 200}), row(3), row(4, date=LEFT_OUT))
    assert rows_named(errors) == {2, 4}, errors
    assert any(re.search(r"\brow 2\b", e, re.IGNORECASE) and "amount" in e for e in errors), errors
    assert any(re.search(r"\brow 4\b", e, re.IGNORECASE) and "date" in e for e in errors), errors
    assert all(rows_named([e]) for e in errors), errors


def test_a_text_amount_in_a_row_is_an_error_naming_the_row_and_column_while_written_out_numbers_pass() -> None:
    """Row 2's amount is words; row 1 is a number and row 3 is a number printed with a thousands comma."""
    errors = errors_for(row(1), row(2, amount="see attached note"), row(3, amount="1,350.00"))
    assert rows_named(errors) == {2}, errors
    assert any("amount" in e for e in errors), errors


TABLE: FieldDefinition = {
    "key": "lines",
    "type": "list",
    "fields": [{"key": "amount", "type": "money"}, {"key": "rate", "type": "number"}],
}
# Text a reader copies from a page into an amount or a rate column.
PRINTED = (
    "(1,234.56)",
    "12.5%",
    "\N{MINUS SIGN}1,234.00",
    "1'234.50",
    "\N{INDIAN RUPEE SIGN}1,200",
    "$1,234.56*",
    "N/A",
    "Nil",
)


def printed_answer(*texts: str) -> dict[str, Any]:
    """A reply with one row per text, the text in both columns of that row."""
    rows = [{"quote": t, "page": 1, "cells": {"amount": t, "rate": t}} for t in texts]
    return {"lines": {"rows": rows}}


def refused(errors: list[str]) -> list[str]:
    return [t for n, t in enumerate(PRINTED, 1) if n in rows_named(errors)]


def test_a_cell_as_the_document_prints_it_is_not_a_row_error_but_text_with_no_number_in_it_still_is() -> None:
    """Rows 1 to 8 print what documents print; row 9 is a note. Only row 9 is sent back."""
    errors = schema_errors(printed_answer(*PRINTED, "see attached note"), answer_schema([TABLE]))
    assert refused(errors) == [], errors
    assert rows_named(errors) == {len(PRINTED) + 1}, errors


def test_the_schema_the_second_reader_and_the_judge_answer_to_refuses_none_of_what_a_document_prints() -> None:
    """A second reader's or a judge's reply that does not fit is dropped whole, so a cell refused here loses the second
    opinion on every field of the read. `schema_for` is what the extraction job gives both."""
    errors = schema_errors(printed_answer(*PRINTED), schema_for([TABLE], many=False))
    assert refused(errors) == [], errors
