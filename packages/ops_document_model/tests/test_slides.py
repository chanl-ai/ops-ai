# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A document as slides. By failure mode: a number, a row or a point of the document is on no slide; a slide holds more
than its layout takes, so it cannot be saved or drawn; the note to the writer or a filled-in value lands on a slide; a
document with no headings, or with words alone, gives nothing."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from ops_contracts import pieces as p

LAYOUTS = Path(__file__).parents[1] / "slide-layouts.json"
SAMPLE = Path(__file__).parents[3] / "scripts" / "sample-team" / "templates"
YEARS = [str(2000 + n) for n in range(14)]


def _slides() -> Any:
    return importlib.import_module("ops_document_model.slides")


def _made(pieces: list[dict[str, Any]], title: str = "Kiln review") -> list[Any]:
    return _slides().slides_of(title, p.PIECES.validate_python(pieces))


def _words(slides: list[Any]) -> str:
    """Everything shown on the slides, speaker notes left out."""
    held = [[part.model_dump(mode="json", by_alias=True) for part in s.parts.values()] for s in slides]
    return json.dumps(held, ensure_ascii=False)


def _title(slide: Any) -> str:
    return slide.parts["title"].text


LONG: list[dict[str, Any]] = [
    {"kind": "heading", "level": 1, "text": "Output"},
    {
        "kind": "table",
        "title": "By month",
        "columns": ["Month", *[f"Kiln {n}" for n in range(1, 9)]],
        "rows": [[f"Month {r}", *[f"{r}{c:02}" for c in range(1, 9)]] for r in range(1, 13)] + [["Total", *"abcdefgh"]],
        "attrs": {"totalRow": True, "columnWidths": [20, 10, 10, 10, 10, 10, 10, 10, 10]},
    },
    {
        "kind": "chart",
        "type": "line",
        "title": "Fourteen years",
        "categories": YEARS,
        "series": [{"name": "Tiles", "values": [71000 + n for n in range(14)]}],
    },
    {"kind": "heading", "level": 2, "text": "Checks"},
    {"kind": "list", "ordered": True, "items": [f"Check number {n}." for n in range(1, 10)]},
    {"kind": "facts", "rows": [[f"Label {n}", f"Value {n}"] for n in range(1, 24)]},
]


def test_everything_shown_in_the_document_is_on_a_slide_that_can_hold_it() -> None:
    documents = [LONG]
    for name in ("loan-proposal", "monthly-report"):
        documents.append([part["piece"] for part in json.loads((SAMPLE / f"{name}.json").read_text())["parts"]])
    for pieces in documents:
        slides = _made(pieces)
        assert [_slides().problem(s.layout, s.parts) for s in slides] == [None] * len(slides)
        assert all(len(s.notes) <= 2000 for s in slides)
        shown = _words(slides)
        for piece in p.PIECES.validate_python(pieces):
            if isinstance(piece, p.Table | p.Facts):
                assert all(json.dumps(cell, ensure_ascii=False)[1:-1] in shown for row in piece.rows for cell in row)
            elif isinstance(piece, p.Bullets):
                assert all(json.dumps(item, ensure_ascii=False)[1:-1] in shown for item in piece.items)

    slides = _made(LONG)
    assert "71,013" in _words(slides), "a chart with too many points is shown as its numbers"
    tables = [s.parts["table"] for s in slides if _title(s).startswith("Output")]
    assert {t.columns[0] for t in tables} == {"Month"}, "a table cut across keeps its first column"
    assert [bool(t.attrs and t.attrs.total_row) for t in tables] == [t.rows[-1][0] == "Total" for t in tables]
    points = [s.parts["points"] for s in slides if "points" in s.parts]
    assert [x.items[0] for x in points] == ["Check number 1.", "6. Check number 6."], "the count goes on"


def test_a_slide_over_its_layout_is_named() -> None:
    problem = _slides().problem
    title = p.Heading(kind="heading", level=1, text="Terms")
    text = p.Text(kind="text", text="Fixed rate.")
    points = p.Bullets(kind="list", ordered=False, items=[str(n) for n in range(7)])
    assert problem("message", {"title": title}) is None, "a draft may be half filled"
    found = [
        problem("poster", {}),
        problem("message", {"title": title, "chart": text}),
        problem("message", {"title": title, "points": text}),
        problem("message", {"title": title, "points": points}),
    ]
    assert [x and x[0] for x in found] == ["layout", "chart", "points", "points"], found


def test_a_slide_says_the_document_s_words_and_none_meant_for_the_writer() -> None:
    note = importlib.import_module("ops_document_model.places").NOTE
    long = "We lend {client} the money. " + "It pays for ovens and mixers. " * 20
    slides = _made(
        [
            {"kind": "cover", "title": "Offer", "subtitle": "{client}", "facts": [["Date", "{offerDate}"]]},
            {"kind": "text", "text": note, "attrs": {"style": "callout"}},
            {"kind": "heading", "level": 1, "text": "Our offer"},
            {"kind": "text", "text": long},
            {
                "kind": "figures",
                "items": [{"value": "{amount}", "label": "Loan"}, {"value": "{rate}", "label": "Rate"}],
            },
            {"kind": "heading", "level": 1, "text": "Security"},
            {"kind": "text", "text": "Secured by [what secures it].", "toConfirm": ["[what secures it]"]},
            {"kind": "heading", "level": 1, "text": "Going ahead"},
            {"kind": "text", "text": "Sign to go ahead."},
            {"kind": "signature", "parties": [{"for": "{client}", "name": "", "role": ""}]},
        ]
    )
    assert [s.layout for s in slides] == ["title", "bigFigures", "message", "closing"]
    assert "starting point" not in _words(slides) + "".join(s.notes for s in slides)
    assert slides[0].parts["subtitle"].text == "{client}" and "{offerDate}" in slides[0].parts["details"].text
    lead = slides[1].parts["message"].text
    assert lead.startswith("We lend {client} the money.") and lead.endswith(".") and len(lead) <= 200
    assert slides[1].notes.count("ovens") == 20, "the notes keep the whole text"
    assert slides[2].parts["points"].to_confirm == ["[what secures it]"], "a place to fill in is still one"
    assert slides[3].parts["message"].text == "Sign to go ahead."


def test_a_document_of_words_alone_is_slides_too() -> None:
    slides = _made([{"kind": "text", "text": "The **kiln** is ready. It was tested twice."}])
    assert [(s.layout, _title(s)) for s in slides] == [("title", "Kiln review"), ("message", "Kiln review")]
    assert slides[1].parts["points"].items == ["The kiln is ready."]
    assert slides[1].notes == "The kiln is ready. It was tested twice."
    assert [s.layout for s in _made([])] == ["title"]


def test_the_layouts_the_console_tests_read_are_the_ones_the_server_answers() -> None:
    held = importlib.import_module("ops_document_model.slide_layouts").layouts().values()
    said = [one.model_dump(mode="json", by_alias=True, exclude_defaults=True) for one in held]
    assert said == json.loads(LAYOUTS.read_text(encoding="utf-8"))
