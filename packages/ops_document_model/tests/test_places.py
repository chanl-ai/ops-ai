# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Places to write and the one number of what is left to fill in. By failure mode: a place is judged by its stored
letters and not by what a reader sees, so the page and the file disagree; a person's own brackets become a place; a
fact, a table or the note is counted twice or not at all, or out of the order of the page.

The rules take the shapes of `ops_contracts.pieces` (parts, `Fact` by name, `PageSettings`); `to_fill` answers the
`toFill` of a document as its routes send it."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from ops_contracts import pieces as p

CASES = json.loads((Path(__file__).parents[1] / "place-cases.json").read_text())
NOTE = "This text is a starting point. Read every sentence and have the terms checked before you send it."
LAST = "Then delete this note."
SECURES = "[Say what secures the loan.]"


def _places() -> Any:
    return importlib.import_module("ops_document_model.places")


def _part(sent: dict[str, Any]) -> p.Piece:
    return p.PIECES.validate_python([sent])[0]


def _wire(answer: Any) -> Any:
    return answer.model_dump(mode="json", by_alias=True, exclude_none=True) if hasattr(answer, "model_dump") else answer


def test_a_place_stands_while_its_words_do() -> None:
    standing = _places().standing
    wrong = {
        case["name"]: got for case in CASES["cases"] if (got := list(standing(_part(case["piece"])))) != case["stands"]
    }
    assert not wrong, f"{len(wrong)} of {len(CASES['cases'])} cases: {wrong}"


def _document() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    parts: list[dict[str, Any]] = [
        {"id": "pc_1", "kind": "cover", "title": "Loan proposal", "subtitle": "{client}"},
        {"id": "pc_n1", "kind": "text", "attrs": {"style": "callout"}, "text": NOTE},
        {"id": "pc_2", "kind": "text", "text": "{lender} offers {client} a loan of {amount}. That is {amount}."},
        # The note split in two, its second half moved down and no longer shaded.
        {"id": "pc_n2", "kind": "text", "text": LAST},
        {"id": "pc_3", "kind": "text", "text": f"Security. {SECURES} The rate is {{rate}}.", "toConfirm": [SECURES]},
        {
            "id": "pc_4",
            "kind": "table",
            "columns": ["Item", "Cost"],
            "rows": [["Ovens", "$310,000"], ["[item]", "[amount]"], ["Fit-out", "[amount]"]],
            "toConfirm": ["[amount]", "[item]"],
        },
        {
            "id": "pc_5",
            "kind": "chart",
            "type": "bar",
            "title": "Sales by year",
            "categories": [],
            "series": [{"name": "Sales", "values": []}],
        },
        {
            "id": "pc_6",
            "kind": "chart",
            "type": "bar",
            "title": "Costs by year",
            "categories": ["2025"],
            "series": [{"name": "Costs", "values": [4]}],
        },
        # A word the chat was unsure of and a person's own brackets are nothing to fill in.
        {"id": "pc_7", "kind": "text", "text": "Ask {officer}. At 7.5%, see [annex 2].", "toConfirm": ["7.5%"]},
    ]
    facts: dict[str, dict[str, Any]] = {
        "client": {"label": "Borrower", "required": True},
        "lender": {"label": "Lender", "required": True, "value": "Harbor Bank"},
        "amount": {"label": "Loan amount", "required": True},
        "rate": {"label": "Interest rate"},
        "officer": {"value": "Maya Lind"},
        "signer": {"label": "Signer", "required": True},
        "spare": {"label": "Not asked for"},
    }
    page = {"footer": {"left": [[{"kind": "text", "text": "Ref {reference} for {client}"}]]}}
    return parts, facts, page


def _left(parts: list[dict[str, Any]], facts: dict[str, dict[str, Any]], page: dict[str, Any]) -> list[Any]:
    """What is left, each item as (kind, name, words, where); the note's words are the service's own."""
    said = _wire(
        _places().to_fill(
            p.PIECES.validate_python(parts),
            {name: p.Fact.model_validate(fact) for name, fact in facts.items()},
            p.PageSettings.model_validate(page),
        )
    )
    assert said["count"] == len(said["items"]), said
    return [
        ("note", None, None, tuple(i["pieceIds"]))
        if i["kind"] == "note"
        else (i["kind"], i.get("name"), i["words"], i.get("pieceId"))
        for i in said["items"]
    ]


def test_what_is_left_is_counted_once_in_page_order() -> None:
    parts, facts, page = _document()
    whole = [
        ("fact", "client", "Borrower", "pc_1"),
        ("note", None, None, ("pc_n1", "pc_n2")),
        ("fact", "amount", "Loan amount", "pc_2"),
        ("place", None, SECURES, "pc_3"),
        ("fact", "rate", "Interest rate", "pc_3"),
        # A table with open cells is one thing, under the words of its first open cell.
        ("place", None, "[item]", "pc_4"),
        ("figures", None, "Sales by year", "pc_5"),
        # After the parts: a fact only the footer names, then a required one named nowhere.
        ("fact", "reference", "reference", None),
        ("fact", "signer", "Signer", None),
    ]
    assert _left(parts, facts, page) == whole

    is_note = _places().is_note
    wrong = [case["name"] for case in CASES["notes"] if bool(is_note(_part(case["piece"]))) != case["note"]]
    assert not wrong, f"judged the other way: {wrong}"

    # The note counts once however it stands: partly deleted, then as one plain paragraph, then gone.
    def without(*ids: str, **changed: str) -> list[dict[str, Any]]:
        kept = [x for x in parts if x["id"] not in ids]
        return [{**x, "text": changed[x["id"]]} if x["id"] in changed else x for x in kept]

    partly = _left(
        without("pc_n2", pc_n1="Read every sentence and have the terms checked before you send it."), facts, page
    )
    assert partly == [("note", None, None, ("pc_n1",)) if i[0] == "note" else i for i in whole]
    moved = _left(without("pc_n1"), facts, page)
    assert [i for i in moved if i[0] == "note"] == [("note", None, None, ("pc_n2",))]
    assert [i[3] for i in moved].index(("pc_n2",)) == 2, "it counts where it stands, after what the cover and pc_2 ask"
    reworded = without("pc_n2", pc_n1="This is where we start. Our lawyers read all of it.")
    assert _left(reworded, facts, page) == [i for i in whole if i[0] != "note"]

    # Each thing leaves the list when it is filled, and nothing else moves.
    filled = {**facts, "client": {**facts["client"], "value": "Alder Street Bakery LLC"}}
    typed = without(pc_3="Security. A charge on the ovens. The rate is {rate}.")
    assert _left(typed, filled, page) == [i for i in whole if i[1] != "client" and i[2] != SECURES]


def test_a_place_in_a_table_is_named_by_its_title_or_its_section_heading() -> None:
    def table(piece_id: str, **title: str) -> dict[str, Any]:
        rows = [["Ovens", "[amount]"]]
        return {
            "id": piece_id,
            "kind": "table",
            "columns": ["Item", "Cost"],
            "rows": rows,
            "toConfirm": ["[amount]"],
            **title,
        }

    parts: list[dict[str, Any]] = [
        table("pc_1"),
        {"id": "pc_h", "kind": "heading", "level": 2, "text": "What it pays for"},
        table("pc_2", title="Costs and who pays"),
        table("pc_3"),
        {"id": "pc_4", "kind": "text", "text": "[Say why.]", "toConfirm": ["[Say why.]"]},
    ]
    said = _wire(_places().to_fill(p.PIECES.validate_python(parts), {}, p.PageSettings()))
    named = {item["pieceId"]: item.get("table") for item in said["items"]}
    assert named == {"pc_1": None, "pc_2": "Costs and who pays", "pc_3": "What it pays for", "pc_4": None}, said
