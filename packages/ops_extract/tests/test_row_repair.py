"""The one repair ask after a list reply with bad rows, by failure mode: the ask writing the whole list out again
instead of the bad rows; good rows lost when the reply holds only the repaired ones; a short reply taken as the list,
so rows vanish without anyone being told. Whether the extraction job sends exactly one such ask (step extract:reask) is
checked by documents-service's tests, which need a database."""

from __future__ import annotations

from typing import Any, cast

from ops_extract.checks import answer_schema
from ops_extract.prompt import Place, bad_rows, reask, repaired, schema_errors
from ops_extract.shapes import FieldDefinition

FIELDS: list[FieldDefinition] = [
    {"key": "supplier", "type": "text"},
    {
        "key": "lines",
        "type": "list",
        "fields": [
            {"key": "description", "type": "text"},
            {"key": "amount", "type": "money"},
            {"key": "date", "type": "date"},
        ],
    },
]
SCHEMA = answer_schema(FIELDS)


def row(n: int, **cells: Any) -> dict[str, Any]:
    printed = {"description": f"Item {n}", "amount": 100 * n, "date": "2026-01-05"} | cells
    return {"quote": f"Item {n}", "page": 1, "cells": printed}


def reply(*rows: dict[str, Any], supplier: str = "Acme") -> dict[str, Any]:
    return {"supplier": {"value": supplier, "quote": supplier, "page": 1}, "lines": {"rows": [*rows]}}


# Row 2's amount is a note and row 4 has no date; rows 1 and 3 are right.
FIRST = reply(
    row(1), row(2, amount="see attached note"), row(3), {**row(4), "cells": {"description": "Item 4", "amount": 400}}
)
BAD: dict[Place, list[int]] = {("lines",): [1, 3]}


def test_the_repair_ask_names_only_the_bad_rows_and_good_rows_are_kept_when_the_reply_holds_only_the_repairs() -> None:
    assert bad_rows(FIRST, SCHEMA) == BAD
    ask = reask("Read it.", schema_errors(FIRST, SCHEMA), FIRST, BAD)
    assert "Item 2" in ask and "Item 4" in ask and "Item 1" not in ask and "Item 3" not in ask, ask

    merged = cast(dict[str, Any], repaired(FIRST, reply(row(2), row(4), supplier="Elsewhere"), BAD))
    assert schema_errors(merged, SCHEMA) == []
    assert [r["cells"]["description"] for r in merged["lines"]["rows"]] == ["Item 1", "Item 2", "Item 3", "Item 4"]
    assert merged["lines"]["rows"][1]["cells"]["amount"] == 200
    assert merged["supplier"]["value"] == "Acme"


def test_a_reply_that_holds_the_whole_list_is_matched_row_by_row_number() -> None:
    merged = cast(dict[str, Any], repaired(FIRST, reply(row(1), row(2), row(3), row(4)), BAD))
    assert schema_errors(merged, SCHEMA) == []
    assert len(merged["lines"]["rows"]) == 4


def test_a_reply_with_the_wrong_number_of_rows_is_not_taken_as_the_list_and_fails_the_check_again() -> None:
    merged = repaired(FIRST, reply(row(2)), BAD)
    assert merged is FIRST
    assert any("row 2" in e for e in schema_errors(merged, SCHEMA))


def test_a_failure_outside_the_rows_asks_for_the_whole_answer_again() -> None:
    wrong: dict[str, Any] = {**FIRST, "supplier": {"value": ["Acme"], "quote": "Acme", "page": 1}}
    assert bad_rows(wrong, SCHEMA) is None
