# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The PowerPoint file. By failure mode: a program refuses to open it; a number, a fact's value or the speaker notes are
missing from it; something is drawn past the slide's edge, or a kind of part a layout takes cannot be drawn at all; what
a person typed breaks the file; what is left to fill in looks finished; a picture that cannot be read ends as a crash
instead of naming the picture."""

from __future__ import annotations

import importlib
import io
import zipfile
from typing import Any

import pytest
from lxml import etree
from PIL import Image
from pptx import Presentation

from ops_contracts import pieces as p
from ops_document_model.slide_layouts import layouts
from ops_document_model.slides import SlideDraft, slides_of

PICTURE = "fil_00000000000000000000000000000000"
BAD = "A\x0bB </a:t> & {x"


def _file() -> Any:
    return importlib.import_module("ops_office.slides_file")


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "green").save(out, "PNG")
    return out.getvalue()


def _opened(slides: list[SlideDraft], **more: Any) -> tuple[Any, bytes]:
    data = _file().build(_file().Deck(title="Offer", slides=slides, **more))
    return Presentation(io.BytesIO(data)), data


def _words(slide: Any) -> str:
    said: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            said.append(shape.text_frame.text)
        if shape.has_table:
            said += [cell.text for row in shape.table.rows for cell in row.cells]
        if shape.has_chart:
            said += [str(v) for plot in shape.chart.plots for s in plot.series for v in s.values]
            said += [str(c) for c in shape.chart.plots[0].categories]
    return "\n".join(said)


def _part(kind: str, words: str = "Words") -> p.Piece:
    known: dict[str, dict[str, Any]] = {
        "heading": {"level": 1, "text": words},
        "text": {"text": f"**{words}** and {words}", "attrs": {"style": "callout"}},
        "list": {"ordered": True, "items": [words, words, words], "attrs": {"levels": [0, 1, 0]}},
        "table": {"columns": [words, "2026"], "rows": [[words, "1"], ["Total", "2"]], "attrs": {"totalRow": True}},
        "chart": {
            "type": "bar",
            "title": words,
            "unit": words,
            "categories": [words, "b"],
            "series": [{"name": words, "values": [3, -1.5]}, {"name": "Other", "values": [2, 4]}],
            "target": {"value": 2, "label": words},
            "attrs": {"labels": True},
        },
        "image": {"fileId": PICTURE, "alt": words},
        "figures": {"items": [{"value": "1", "label": words, "note": words}, {"value": "2", "label": "b"}]},
        "facts": {"rows": [[words, words], ["b", "c"]]},
    }
    return p.PIECES.validate_python([{"kind": kind, **known[kind]}])[0]


def test_the_file_opens_and_holds_what_the_document_says() -> None:
    pieces = p.PIECES.validate_python(
        [
            {"kind": "cover", "title": "Offer", "subtitle": "{client}"},
            {"kind": "heading", "level": 1, "text": "Sales"},
            {"kind": "text", "text": "Sales of {client} grew."},
            {
                "kind": "chart",
                "type": "line",
                "categories": ["2024", "2025"],
                "series": [{"name": "Sales", "values": [1182, 1314]}],
            },
            {"kind": "table", "title": "By year", "columns": ["Year", "Sales"], "rows": [["2024", "$1,182"]]},
        ]
    )
    opened, data = _opened(slides_of("Offer", pieces), fields={"client": "Oak & Elm LLC"})
    title, sales, table = opened.slides
    assert "Oak & Elm LLC" in _words(title)
    assert [s.shapes.title.text_frame.text for s in opened.slides] == ["Offer", "Sales", "By year"]
    assert all(value in _words(sales) for value in ("1182.0", "1314.0", "2024"))
    assert "$1,182" in _words(table)
    # The opening slide alone lies on the cover's fine lines.
    assert [
        b"<a:blipFill" in etree.tostring(x._element.cSld.bg) if x._element.cSld.bg is not None else False
        for x in opened.slides
    ] == [True, False, False]
    assert sales.notes_slide.notes_text_frame.text == "Sales of Oak & Elm LLC grew."
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        # One program refuses the whole file when its notes master is not named here.
        assert b"notesMasterIdLst" in z.read("ppt/presentation.xml")


@pytest.mark.parametrize("words", ["Words", BAD])
def test_every_kind_a_layout_takes_is_drawn_inside_the_slide(words: str) -> None:
    slides: list[SlideDraft] = []
    for layout in layouts().values():
        for slot in layout.slots:
            for kind in slot.kinds:
                parts = {"title": _part("heading", words), slot.id: _part(kind, words)}
                slides.append(SlideDraft(layout.id, parts, words))
    opened, _ = _opened(slides, pictures={PICTURE: _png()})
    assert len(opened.slides) == len(slides) > 30
    for slide, draft in zip(opened.slides, slides, strict=True):
        shapes = list(slide.shapes)
        for shape in shapes:
            where = (draft.layout, list(draft.parts), shape.name)
            assert shape.left >= 0 and shape.top >= 0, where
            assert shape.left + shape.width <= opened.slide_width + 9, where
            assert shape.top + shape.height <= opened.slide_height + 9, where
        seen = _words(slide).count("Words" if words == "Words" else "AB </a:t> & {x")
        pictures = any(isinstance(part, p.Image) for part in draft.parts.values())
        assert seen >= 1 + (len(draft.parts) == 2 and not pictures), (draft.layout, list(draft.parts))


def test_what_is_left_to_fill_in_stands_out() -> None:
    piece = p.Text(kind="text", text="{client} pays [the fee] on [day] one.", to_confirm=["[the fee]"])
    parts = {"title": p.Heading(kind="heading", level=1, text="Fees"), "message": piece}
    opened, _ = _opened([SlideDraft("bigFigures", parts)], labels={"client": "Borrower"})
    runs = [
        (run.text, run._r.rPr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}highlight") is not None)
        for shape in opened.slides[0].shapes
        if shape.has_text_frame
        for paragraph in shape.text_frame.paragraphs
        for run in paragraph.runs
    ]
    assert [text for text, marked in runs if marked] == ["[Borrower]", "[the fee]"], runs
    assert "[Borrower] pays [the fee] on [day] one." in "".join(text for text, _ in runs), runs


def test_a_picture_that_cannot_be_read_is_named() -> None:
    slide = SlideDraft("picture", {"title": _part("heading"), "picture": _part("image")})
    for pictures in ({}, {PICTURE: b"not a picture"}):
        with pytest.raises(_file().BadPicture) as refused:
            _opened([slide], pictures=pictures)
        assert refused.value.args[0] == PICTURE
