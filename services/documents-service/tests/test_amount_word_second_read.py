"""The second read's doubts for the amount cells of a list row: a word a document prints where an amount goes (Free,
Included, Waived) that both readers give is a printed amount, so it does not go to the judge as "does not parse as
money"."""

from __future__ import annotations

from typing import Any

from ops_documents.second_read import compared
from ops_extract.shapes import FieldDefinition

LINES: FieldDefinition = {
    "key": "lines",
    "type": "list",
    "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
}
WORDS = ("Free", "Included", "Waived")


def test_an_amount_word_both_readers_give_in_a_list_row_is_not_doubted_as_not_parsing_as_money() -> None:
    rows = [
        {"quote": f"Item {n}  {w}", "page": 1, "cells": {"description": f"Item {n}", "amount": w}}
        for n, w in enumerate(WORDS, 1)
    ]
    said: Any = {"lines": {"rows": rows}}
    markdown = "\n".join(f"Item {n}  {w}" for n, w in enumerate(WORDS, 1))
    reads = compared([LINES], said, said, markdown)
    assert {f"lines[{n}].amount": reads[f"lines[{n}].amount"]["doubts"] for n in range(len(WORDS))} == {
        f"lines[{n}].amount": [] for n in range(len(WORDS))
    }, reads
