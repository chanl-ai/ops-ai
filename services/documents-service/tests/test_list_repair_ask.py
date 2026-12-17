"""The one repair ask after a list reply with a bad row, through the extraction route, by failure mode: the repair
reply holding only the repaired row taken as the whole answer, so the read keeps one row and loses the good ones and
the header fields (or fails for the fields it leaves out); a second repair ask. models-service is faked at HTTP as
`test_incomplete_replies.py` fakes it, so the reading service's own model client reads each reply."""

from __future__ import annotations

from typing import Any

from .conftest import Make
from .test_extractions import Floor
from .test_incomplete_replies import Replies, read, whole

INVOICE_TEXT = b"Invoice INV-77\nBolts 4.50\nNuts 4.50\nPins 4.50\nTotal 13.50\n"
INVOICE = [
    {"key": "invoice", "type": "text", "required": True},
    {
        "key": "line_items",
        "type": "list",
        "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
    },
    {"key": "total", "type": "money", "required": True},
]


def line(item: str, amount: Any) -> dict[str, Any]:
    return {"quote": f"{item} 4.50", "page": 1, "cells": {"description": item, "amount": amount}}


# The Nuts amount is an object, not a printed value; Bolts and Pins are right.
FIRST = {
    "invoice": {"value": "INV-77", "quote": "Invoice INV-77", "page": 1},
    "line_items": {"rows": [line("Bolts", "4.50"), line("Nuts", {"total": 4.5}), line("Pins", "4.50")]},
    "total": {"value": "13.50", "quote": "Total 13.50", "page": 1},
}


async def test_a_list_with_one_bad_row_is_asked_again_once_and_the_repair_keeps_the_good_rows_and_the_header(
    make: Make,
) -> None:
    """The model answers the second ask with the one row it was sent back and nothing else."""
    models = Replies(whole(FIRST), whole({"line_items": {"rows": [line("Nuts", "4.50")]}}))
    s = make(models.service(), Floor())
    async with s.client as c:
        body = await read(c, await s.stored(INVOICE_TEXT), fields=INVOICE)
    assert body["status"] == "done", body
    assert models.steps == ["extract", "extract:reask"], models.steps
    fields = body["fields"]
    assert [r["description"] for r in fields["line_items"]["value"]] == ["Bolts", "Nuts", "Pins"], fields["line_items"]
    assert fields["invoice"]["value"] == "INV-77" and fields["total"]["value"] is not None, fields
