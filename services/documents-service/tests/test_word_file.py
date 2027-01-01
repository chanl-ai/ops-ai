# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The Word file and the marks read into it, from text a person typed."""

from __future__ import annotations

import asyncio
import base64
import importlib
import io
import json
import shutil
import subprocess
import time
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pypdfium2  # pyright: ignore[reportMissingTypeStubs]
import pytest
from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from openpyxl import load_workbook
from PIL import Image, ImageCms
from pptx import Presentation

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK
from ops_documents import word, word_process, word_running
from ops_documents.exports import Exports
from ops_documents.store.exports import ExportRow
from ops_files_client import FileNotFound
from ops_identity.acting_for import ACTING_FOR_KIND
from ops_store.jobs import Job


def _marks() -> Any:
    """The one reader of marks, in the package of document rules, where files-service reads it too."""
    return importlib.import_module("ops_document_model.marks")


def test_a_script_link_and_markup_in_the_text_do_no_harm_in_the_file() -> None:
    typed = '</w:t></w:r><w:p> & <c:v>"x"</c:v>'
    pieces = p.PIECES.validate_python(
        [
            {"kind": "text", "text": f"[open](javascript:alert) {typed}"},
            {"kind": "chart", "type": "bar", "categories": [typed], "series": [{"name": typed, "values": [1]}]},
        ]
    )
    data = word.build(word.Drawn(typed, 1, pieces, p.PageSettings(), {}))
    assert Document(io.BytesIO(data)).paragraphs[0].text == f"open {typed}"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        everything = "".join(z.read(n).decode() for n in z.namelist() if n.endswith((".xml", ".rels")))
    assert "javascript:" not in everything and "<c:v>&lt;/w:t&gt;" in everything

    # A character a Word file cannot hold is left out wherever words are written; a header or footer is one line
    # for each of its lines, so a tab or a line break there is a space.
    bad, png = "A\x0bB", io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(png, "PNG")
    picture = {"kind": "image", "fileId": "fil_p", "alt": bad}
    pieces = p.PIECES.validate_python(
        [
            {**picture, "attrs": {"caption": bad}},
            {"kind": "table", "columns": [bad], "rows": [[bad]], "title": bad, "sourceNote": bad},
            {"kind": "chart", "type": "bar", "categories": [bad], "series": [{"name": bad, "values": [1]}],
             "title": bad, "unit": bad, "sourceNote": bad, "target": {"value": 1, "label": bad}},
            {"kind": "signature", "parties": [{"for": bad, "name": bad, "role": bad}]},
        ]
    )  # fmt: skip
    words = [[{"kind": "text", "text": "Ref\x0b\t12\r\n3\n4"}]]
    shown = {**picture, "widthMm": 20}
    page = p.PageSettings.model_validate(
        {"header": {"left": words, "right": [[shown]]}, "firstHeader": {"center": words}}
        | {"footer": {"left": words, "right": [[{"kind": "field", "field": "title"}]]}}
        | {"differentFirstPage": True}
    )
    section = Document(
        io.BytesIO(word.build(word.Drawn(f"{bad}\nC", 1, pieces, page, {"fil_p": png.getvalue()})))
    ).sections[0]
    header = section.header.tables[0].rows[0].cells[0]
    said = [header.text, section.footer.paragraphs[0].text, section.first_page_header.paragraphs[0].text]
    # The title printed as a field is held to the same line.
    assert said == ["Ref 12 3 4", "Ref 12 3 4\tAB C", "\tRef 12 3 4"]


def test_marks_are_read_as_before_and_unclosed_ones_cost_no_more_than_text() -> None:
    runs = _marks().runs
    assert runs("a **b _c_** \\*d\\* [e](https://x.test/y) 2*3 f_g_h") == [
        ("a ", False, False, None),
        ("b ", True, False, None),
        ("c", True, True, None),
        (" ", False, False, None),
        ("*", False, False, None),
        ("d", False, False, None),
        ("*", False, False, None),
        (" ", False, False, None),
        ("e", False, False, "https://x.test/y"),
        (" 2*3 f_g_h", False, False, None),
    ]
    for opener in ("*", "_", "[", "**a ", "*a ", " _a", "[a](", "{a", "{a_"):
        text = opener * (200_000 // len(opener))
        started = time.monotonic()
        assert "".join(words for words, *_ in runs(text)) == text
        assert time.monotonic() - started < 5, opener


_FIELD_CASES = Path(__file__).parents[3] / "packages/contracts/field-cases.json"


def test_fields_are_read_as_the_cases_the_screen_also_runs_say() -> None:
    runs, Field = _marks().runs, _marks().Field  # noqa: N806
    for case in json.loads(_FIELD_CASES.read_text())["cases"]:
        read: list[dict[str, Any]] = []
        for words, bold, italic, link in runs(case["text"], fields=case["fields"]):
            run: dict[str, Any] = {"text": str(words)}
            run |= {k: v for k, v in (("bold", bold), ("italic", italic), ("link", link)) if v}
            if isinstance(words, Field):
                run |= {"field": words.name, **({"missing": True} if words.missing else {})}
            elif read and "field" not in read[-1] and {**read[-1], "text": ""} == {**run, "text": ""}:
                read[-1]["text"] += run["text"]
                continue
            read.append(run)
        assert read == case["runs"], case["name"]
    for day in json.loads(_FIELD_CASES.read_text())["days"]:
        said = word_running.values("Plan", 1, date.fromisoformat(day["day"]), day["size"])
        assert said["date"] == day["says"], day


def _marked(paragraph: Any) -> str:
    return "".join(r.text for r in paragraph.runs if r.font.highlight_color == WD_COLOR_INDEX.YELLOW)


def test_a_place_and_an_empty_chart_are_marked_in_the_file() -> None:
    secures, signs, why, costs = "[Say what secures the loan.]", "[Name who signs.]", "[Say why.]", "[amount]"
    pieces = p.PIECES.validate_python(
        [
            # A place beside words of the person's own in brackets, which no entry names.
            {"kind": "text", "text": f"Security. {secures} More in [see annex 2].", "toConfirm": [secures]},
            # Partly in bold, and stored with escaped brackets after an asterisk was typed beside it.
            {"kind": "text", "text": "[Name **who** signs.]", "toConfirm": [signs]},
            {"kind": "text", "text": "2\\*3\\*4 \\[Say why.\\]", "toConfirm": [why]},
            # Typed over: the entry is still stored, and nothing it names stands.
            {"kind": "text", "text": "We hold a charge on the ovens.", "toConfirm": [secures]},
            {
                "kind": "table",
                "columns": ["Item", "Cost"],
                "rows": [["Ovens", costs], ["Fit-out", costs]],
                "toConfirm": [costs],
            },
            {
                "kind": "chart",
                "type": "bar",
                "title": "Sales by year",
                "categories": [],
                "series": [{"name": "Sales", "values": []}],
            },
        ]
    )
    data = word.build(word.Drawn("Offer", 1, pieces, p.PageSettings(), {}))
    document = Document(io.BytesIO(data))
    lines = {x.text: _marked(x) for x in document.paragraphs if x.text}
    assert lines[f"Security. {secures} More in [see annex 2]."] == secures
    assert lines["[Name who signs.]"] == signs, "a place partly in bold keeps its whole mark"
    assert lines["2*3*4 [Say why.]"] == why
    assert lines["We hold a charge on the ovens."] == ""
    cells = [c.paragraphs[0] for row in document.tables[0].rows[1:] for c in row.cells]
    assert [_marked(c) for c in cells] == ["", costs, "", costs]
    # A chart with no figures is its plain title and one marked line, and no chart is drawn for it.
    assert (lines["Sales by year"], lines["[No figures yet]"]) == ("", "[No figures yet]")
    assert "A chart could not be put in this file." not in lines
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert not [n for n in z.namelist() if n.startswith("word/charts/")]


def test_words_both_bold_and_italic_come_out_of_the_word_maker_so_with_no_asterisk() -> None:
    pieces = p.PIECES.validate_python(
        [
            {"kind": "text", "text": "***one***"},
            {"kind": "table", "columns": ["Note"], "rows": [["***two\nlines***"]]},
            {"kind": "facts", "rows": [["Rate", "***fixed***"]]},
        ]
    )
    made = Document(io.BytesIO(word.build(word.Drawn("Note", 1, pieces, p.PageSettings(), {}))))
    cells = [c for table in made.tables for row in table.rows for c in row.cells]
    paragraphs = [*made.paragraphs, *(x for c in cells for x in c.paragraphs)]
    marked = [(r.text, r.bold, r.italic) for x in paragraphs for r in x.runs if r.italic]
    assert marked == [("one", True, True), ("two\nlines", True, True), ("fixed", True, True)]
    assert not any("*" in x.text for x in paragraphs)


def test_a_chart_carries_its_workbook_and_one_that_cannot_be_drawn_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = p.PIECES.validate_python(
        [{"kind": "chart", "type": "bar", "categories": ["=1+1"], "series": [{"name": "Cash", "values": [7]}]}]
    )
    drawn = word.Drawn("Chart", 1, pieces, p.PageSettings(), {})
    with zipfile.ZipFile(io.BytesIO(word.build(drawn))) as z:
        held = load_workbook(io.BytesIO(z.read("word/embeddings/Microsoft_Excel_Worksheet1.xlsx")))
        chart = z.read("word/charts/chart1.xml").decode()
    assert [[c.value for c in row] for row in held["Sheet1"].rows] == [[None, "Cash"], ["=1+1", 7]]
    assert held["Sheet1"]["A2"].data_type == "s" and "<c:f>Sheet1!$B$2:$B$2</c:f>" in chart

    def broken(*_: object) -> None:
        raise ValueError("no chart")

    monkeypatch.setattr(word, "add_chart", broken)
    said = [x.text for x in Document(io.BytesIO(word.build(drawn))).paragraphs]
    assert said == ["A chart could not be put in this file."]


def test_a_charts_words_target_labels_and_height_are_drawn() -> None:
    bar: dict[str, Any] = {"kind": "chart", "type": "bar", "categories": ["2025", "2026"]}
    bar["series"] = [{"name": "Sales", "values": [3000, 4000]}]
    drawn_with = {
        **bar,
        "title": "Sales passed 4",
        "unit": "Thousands",
        "sourceNote": "From the accounts",
        "target": {"value": 9000, "label": "Plan"},
        "attrs": {"labels": "ends", "height": 40},
    }
    # A new chart is saved before anything is typed in it.
    empty = {**bar, "title": "", "unit": "", "sourceNote": "", "target": {"value": 1, "label": ""}}
    pieces = p.PIECES.validate_python([drawn_with, empty])
    data = word.build(word.Drawn("Chart", 1, pieces, p.PageSettings(), {}))
    document = Document(io.BytesIO(data))
    said = [x.text for x in document.paragraphs if x.text]
    # The target is said under its chart as the screen says it, so no label lies on a bar.
    target = "Dashed line: Plan, 9,000"
    assert said == ["Sales passed 4", "Thousands", target, "From the accounts", "Dashed line: target, 1"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        held = load_workbook(io.BytesIO(z.read("word/embeddings/Microsoft_Excel_Worksheet1.xlsx")))
        chart, unnamed = (z.read(f"word/charts/chart{n}.xml").decode() for n in (1, 2))
    rows = [[c.value for c in row] for row in held["Sheet1"].rows]
    assert rows[:2] == [[None, "Sales", "Plan: 9,000"], ["2025", 3000, 9000]]
    # The target is a dashed line under its own name, the axis reaches it, and the two end values are written.
    assert 'prstDash val="dash"' in chart and '<c:max val="10000"/>' in chart
    assert chart.count("<c:dLbl>") == 2 and "<c:legend>" not in chart
    assert 'formatCode="#,##0"' in chart
    # With no title the legend names the series, and never the target.
    assert "<c:legend>" in unnamed and unnamed.count('<c:delete val="1"/>') == 1
    assert document.inline_shapes[1].height == document.inline_shapes[1].width * 34 // 100
    first = document.inline_shapes[0]
    assert first.height == first.width * 40 // 100


def test_figures_facts_a_signature_and_a_titled_table_are_in_the_file() -> None:
    pieces = p.PIECES.validate_python(
        [
            {
                "kind": "figures",
                "items": [
                    {"value": "7.25%", "label": "Rate", "note": "Fixed"},
                    {"value": "", "label": "", "note": ""},
                ],
            },
            {"kind": "facts", "rows": [["Borrower", "**Marigold** Bakery"], ["", ""]]},
            {
                "kind": "table",
                "columns": ["Item", "Cost"],
                "rows": [["Ovens", "186"]],
                "title": "Project costs",
                "sourceNote": "From the quotes",
                "attrs": {"columnWidths": [3, 1]},
            },
            {"kind": "text", "text": "Sign by Friday.", "attrs": {"style": "callout"}},
            {
                "kind": "signature",
                "parties": [
                    {"for": "Marigold Bakery", "name": "Ana Ruiz", "role": "Owner"},
                    {"for": "", "name": "", "role": ""},
                    {"for": "The bank", "name": "Sam Hale", "role": "Lending"},
                ],
            },
        ]
    )
    document = Document(io.BytesIO(word.build(word.Drawn("Offer", 1, pieces, p.PageSettings(), {}))))
    said = [x.text for x in document.paragraphs if x.text]
    assert said == ["Project costs", "From the quotes", "Sign by Friday."]
    # A callout is a tinted box with an accent edge, its words as the others are.
    box = cast(Any, next(x for x in document.paragraphs if x.text == "Sign by Friday."))
    drawn = box._p.pPr
    assert drawn.find(qn("w:shd")).get(qn("w:fill")) == "F1F5F3" and box.style.name == "Normal"
    assert cast(Any, document.styles["Normal"]).paragraph_format.widow_control is True
    assert drawn.find(f"{qn('w:pBdr')}/{qn('w:left')}").get(qn("w:color")) == "C98412"
    assert not any(r.bold or r.italic for r in box.runs)
    # Some readers take the column widths from the table's grid and not from its cells.
    grid = [int(c.get(qn("w:w"))) for c in cast(Any, document.tables[2])._tbl.tblGrid]
    assert abs(grid[0] - 3 * grid[1]) <= 3, grid
    tables = [[[c.text for c in row.cells] for row in t.rows] for t in document.tables]
    figures, facts, costs, signature = tables
    # A narrow empty cell stands between two tiles.
    assert figures == [["Rate\n7.25%\nFixed", "", "\n\n"]]
    assert facts == [["Borrower", "Marigold Bakery"], ["", ""]]
    assert costs == [["Item", "Cost"], ["Ovens", "186"]]
    # The heading row is filled as the screen draws it, with its words light on it.
    head = cast(Any, document.tables[2].rows[0].cells[0])
    assert head._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) == "143F33"
    assert str(head.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"
    # A table's last two rows stay together, so a total never stands alone under a repeated heading.
    before_last = cast(Any, document.tables[2].rows[-2])
    kept = [c.paragraphs[0].paragraph_format.keep_with_next for c in before_last.cells]
    assert kept == [True, True]
    # Every table's left edge is on the text's.
    for table in document.tables:
        settings = cast(Any, table)._tbl.tblPr
        left = settings.find(f"{qn('w:tblCellMar')}/{qn('w:left')}").get(qn("w:w"))
        assert settings.find(qn("w:tblInd")).get(qn("w:w")) == left
    # One flat table, two parties to a row of it.
    words = [x for row in signature for x in row]
    assert not [x for x in words if x.strip() == "For"]
    assert len(signature) == 8 and not any(c.tables for t in document.tables for row in t.rows for c in row.cells)
    assert {"For Marigold Bakery", "Signature", "Date", "Ana Ruiz\nOwner", "For The bank", "Sam Hale\nLending"} <= set(
        words
    )


_CONVERTER = "ops-ai/converter:dev"


def _faked_exports(picture: bytes, alt: str = "Logo") -> tuple[Exports, list[tuple[str, ...]]]:
    """The download jobs over stand-ins for the table, Files and the tokens, for a document of six pictures, and how
    each job ended."""
    now = datetime.now(UTC)
    row = ExportRow(
        id="exp_1", team="team_ops", item_id="fil_1", requested_by="usr_1", requester_email="james@bank.test",
        format="docx", version=1, status="preparing", progress=0, error_code=None, error_message=None,
        key_hash="k", created_at=now, updated_at=now,
    )  # fmt: skip
    claims = {
        "kind": ACTING_FOR_KIND, "act": {"sub": "service:documents"}, "tenant_id": "t1", "team_id": "team_ops",
        "sub": "usr_1", "email": "james@bank.test",
    }  # fmt: skip
    token = f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()}.s"
    ended: list[tuple[str, ...]] = []

    class Store:
        async def get(self, _: str) -> ExportRow:
            return row

        async def move(self, _: str, *, to: str, error: tuple[str, str], **__: object) -> None:
            ended.append((to, *error))

    class Files:
        async def read_written(self, *_: object, **__: object) -> SimpleNamespace:
            pieces = [{"id": f"pc_{n}", "kind": "image", "fileId": f"fil_p{n}", "alt": alt} for n in range(6)]
            return SimpleNamespace(
                title="Six pictures", page={}, pieces=pieces, updated_at=None, fields={}, field_info={}, theme=None
            )

        async def get(self, *_: object) -> None:
            raise FileNotFound(404, "not_found", "private")

        async def read_picture(self, *_: object, **__: object) -> bytes:
            return picture

    class Tokens:
        async def token(self, **_: object) -> str:
            return token

    async def finish(*_: object) -> None:
        return None

    jobs = SimpleNamespace(jobs=SimpleNamespace(finish=finish))
    exports = Exports(cast(Any, Store()), cast(Any, Files()), cast(Any, Tokens), cast(Any, lambda: jobs))
    return exports, ended


def _jpeg(kind: str, shape: tuple[int, int] = (24, 12)) -> bytes:
    """A valid JPEG whose first segment is not the usual one: an Adobe mark, a colour profile or a bare table."""
    made = io.BytesIO()
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes() if kind == "profile" else None  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    Image.new("RGB", shape, (11, 61, 92)).save(made, "JPEG", **({"icc_profile": profile} if profile else {}))
    data, at, kept = made.getvalue(), 2, list[bytes]()
    while data[at + 1] != 0xDA:
        size = int.from_bytes(data[at + 2 : at + 4], "big")
        if data[at + 1] != 0xE0:
            kept.append(data[at : at + 2 + size])
        at += 2 + size
    if kind == "adobe":
        kept.insert(0, b"\xff\xee\x00\x0eAdobe\x00d\x00\x00\x00\x00\x01")
    return data[:2] + b"".join(kept) + data[at:]


def _shown(picture: bytes) -> word.Drawn:
    """One picture in every place a file draws one: on a cover, alone, in a column and in the header."""
    image = {"kind": "image", "fileId": "fil_p", "alt": "Logo"}
    pieces = p.PIECES.validate_python(
        [
            {"kind": "cover", "title": "Review", "pictureFileId": "fil_p", "logoFileId": "fil_p"},
            {**image, "id": "pc_a"},
            {"kind": "columns", "id": "pc_c", "attrs": {"widths": [50, 50]}},
            {**image, "id": "pc_b", "parent": "pc_c", "column": 0},
            {"kind": "text", "id": "pc_t", "text": "Beside it.", "parent": "pc_c", "column": 1},
        ]
    )
    page = p.PageSettings.model_validate({"header": {"left": [[{**image, "widthMm": 20}]]}})
    return word.Drawn("Review", 1, pieces, page, {"fil_p": picture})


@pytest.mark.parametrize("kind", ["adobe", "profile", "table"])
def test_a_jpeg_the_word_library_cannot_read_is_still_put_in_the_file(kind: str) -> None:
    data = word.build(_shown(_jpeg(kind)))
    assert len(Document(io.BytesIO(data)).inline_shapes) >= 2


def test_a_picture_that_cannot_be_drawn_is_named_wherever_it_stands() -> None:
    broken = b"\xff\xd8\xff\xdb broken"
    in_a_column = _shown(broken)
    in_a_column = replace(in_a_column, pieces=in_a_column.pieces[2:], page=p.PageSettings())
    with pytest.raises(word.BadPicture) as refused:
        word.build(in_a_column)
    assert refused.value.args == ("fil_p",)
    exports, ended = _faked_exports(broken)
    asyncio.run(exports.run(_job(1)))
    assert ended == [("failed", "bad_picture", 'The picture "Logo" cannot be put in a Word file.')]


@pytest.mark.parametrize("face", ["Arial", "Georgia"])
def test_a_cover_whose_figures_have_no_value_yet_is_drawn(face: str) -> None:
    colors = dict.fromkeys(("brand", "accent", "text", "muted", "line", "tint", "onBrand"), "222222")
    theme: dict[str, Any] = {
        "headingFont": face,
        "textFont": face,
        "textSize": 11,
        "colors": colors,
        "chart": ["222222"],
    }
    cover = {"kind": "cover", "title": "Review", "figures": [["", ""]]}
    drawn = word.Drawn("Review", 1, p.PIECES.validate_python([cover]), p.PageSettings(), {}, theme=theme)
    assert "Review" in Document(io.BytesIO(word.build(drawn))).tables[0].cell(0, 0).text


def test_each_numbered_list_has_a_numbering_of_its_own_with_levels_1_a_i() -> None:
    """Read from the file itself, so it runs where no converter is. Word restarts a level of one numbering under every
    item above it, and counts each numbering on its own."""
    lists = [(["Payment", "Due date", "Term"], [0, 1, 0]), (["Security", "Home", "Title"], [0, 1, 2])]
    pieces = [{"kind": "list", "ordered": True, "items": items, "attrs": {"levels": lv}} for items, lv in lists]
    data = word.build(word.Drawn("Terms", 1, p.PIECES.validate_python(pieces), p.PageSettings(), {}))
    document = Document(io.BytesIO(data))
    numbering: Any = cast(Any, document.part).numbering_part.element
    seen = list[tuple[list[str], list[str]]]()
    for items, levels in lists:
        ids = set[str]()
        for item, level in zip(items, levels, strict=True):
            paragraph: Any = next(x for x in document.paragraphs if x.text == item)
            numbered: Any = paragraph._p.pPr.numPr
            assert numbered.ilvl is not None and numbered.ilvl.val == level, item
            ids.add(str(numbered.numId.val))
        assert len(ids) == 1
        number: Any = numbering.num_having_numId(int(next(iter(ids))))
        abstract = str(number.abstractNumId.val)
        found = numbering.xpath(f'./w:abstractNum[@w:abstractNumId="{abstract}"]/w:lvl/w:numFmt/@w:val')
        seen.append((list(ids), [str(x) for x in found[:3]]))
        assert not numbering.xpath(f'./w:abstractNum[@w:abstractNumId="{abstract}"]/w:lvl/w:lvlRestart')
    assert seen[0][0] != seen[1][0]
    assert [formats for _, formats in seen] == [["decimal", "lowerLetter", "lowerRoman"]] * 2


def _has_converter() -> bool:
    docker = shutil.which("docker")
    if not docker:
        return False
    return subprocess.run([docker, "image", "inspect", _CONVERTER], capture_output=True, check=False).returncode == 0


@pytest.mark.skipif(not _has_converter(), reason=f"needs docker and the {_CONVERTER} image")
def test_every_numbered_list_and_every_parent_counts_from_its_own_first_number(tmp_path: Path) -> None:
    lists = [
        (["Payment", "Due date", "Late fee", "Term"], [0, 1, 1, 0]),
        (["Notice", "In writing", "By post", "Ending"], [0, 1, 1, 0]),
        (["Parties", "Lender", "Loan", "Amount"], [0, 1, 0, 1]),
        (["Security", "Home", "Title", "Survey", "Car", "Logbook"], [0, 1, 2, 2, 1, 2]),
    ]
    pieces = [{"kind": "list", "ordered": True, "items": items, "attrs": {"levels": lv}} for items, lv in lists]
    data = word.build(word.Drawn("Terms", 1, p.PIECES.validate_python(pieces), p.PageSettings(), {}))
    tmp_path.chmod(0o777)
    (tmp_path / "terms.docx").write_bytes(data)
    run = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", "-e", "HOME=/tmp"]
    # Copied out after: soffice writing straight into a folder shared from a Mac can leave an empty PDF.
    script = "soffice --headless --convert-to pdf --outdir /tmp/out /work/terms.docx && cp /tmp/out/terms.pdf /work/"
    run += ["-v", f"{tmp_path}:/work", _CONVERTER, "-c", script]
    subprocess.run(run, capture_output=True, check=True, timeout=90)
    page = cast(Any, pypdfium2.PdfDocument(tmp_path / "terms.pdf"))[0]
    seen = [line.strip() for line in page.get_textpage().get_text_range().splitlines() if line.strip()]
    assert seen == [
        "1. Payment", "a. Due date", "b. Late fee", "2. Term",
        "1. Notice", "a. In writing", "b. By post", "2. Ending",
        "1. Parties", "a. Lender", "2. Loan", "a. Amount",
        "1. Security", "a. Home", "i. Title", "ii. Survey", "b. Car", "i. Logbook",
    ]  # fmt: skip


def test_a_picture_too_large_to_save_again_is_named_and_not_over_the_memory_limit() -> None:
    with pytest.raises(word.BadPicture):
        word.build(_shown(_jpeg("adobe", (5200, 3900))))
    exports, ended = _faked_exports(b"\xff\xd8\xff\xdb broken", alt="")
    asyncio.run(exports.run(_job(1)))
    assert ended == [("failed", "bad_picture", "A picture in the document cannot be put in a Word file.")]


def _job(number: int) -> Job:
    return Job(number, "team_ops", "exp_1", 1, 0, 1, "t1", "export")


def test_pictures_past_the_total_end_the_download_before_anything_is_drawn(monkeypatch: pytest.MonkeyPatch) -> None:
    drawn: list[object] = []

    async def draw(*given: object, **_: object) -> bytes:
        drawn.append(given)
        return b""

    monkeypatch.setattr(word_process, "draw", draw)
    exports, ended = _faked_exports(bytes(10 * 1024 * 1024))
    asyncio.run(exports.run(_job(1)))
    assert ([e[:2] for e in ended], drawn) == ([("failed", "item_too_large")], [])


def test_two_downloads_asked_together_are_drawn_one_after_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    drawing, seen = 0, list[int]()

    async def draw(*_: object, **__: object) -> bytes:
        nonlocal drawing
        drawing += 1
        seen.append(drawing)
        await asyncio.sleep(0.05)
        drawing -= 1
        raise word_process.OverLimit

    monkeypatch.setattr(word_process, "draw", draw)
    exports, ended = _faked_exports(b"a picture")

    async def both() -> None:
        await asyncio.gather(exports.run(_job(1)), exports.run(_job(2)))

    asyncio.run(both())
    assert (seen, len(ended)) == ([1, 1], 2)


def test_a_drawing_past_its_memory_is_stopped_and_is_given_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", "postgresql://secret")
    given: dict[str, Any] = {}
    real = asyncio.create_subprocess_exec

    async def spy(*argv: Any, **kwargs: Any) -> Any:
        given.update(kwargs.get("env") or {"inherited": "everything"})
        return await real(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    drawn = word.Drawn("Big", 1, p.PIECES.validate_python([{"kind": "text", "text": "a"}]), p.PageSettings(), {})
    with pytest.raises(word_process.OverLimit):
        asyncio.run(word_process.draw(drawn, seconds=60, memory=1024 * 1024))
    assert "PATH" in given and "OPS_DATABASE_URL" not in given and "inherited" not in given

    async def killed_from_outside(*argv: Any, **kwargs: Any) -> Any:
        process = await real(*argv, **kwargs)
        process.kill()
        return process

    # A process the machine ends for its memory is over the limit, not a passing fault to try again.
    monkeypatch.setattr(asyncio, "create_subprocess_exec", killed_from_outside)
    with pytest.raises(word_process.OverLimit):
        asyncio.run(word_process.draw(drawn, seconds=60, memory=1 << 30))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", real)

    # A process that fails says why, so the log names the cause: the kind of error and where, never the words.
    whole = word_process._head  # pyright: ignore[reportPrivateUsage]

    def cut(*given: Any) -> bytes:
        return whole(*given).replace(b'"saved"', b'"gone"')

    monkeypatch.setattr(word_process, "_head", cut)
    with pytest.raises(RuntimeError, match=r"ended with 1: drawing failed: KeyError at word_process\.py:\d+$"):
        asyncio.run(word_process.draw(drawn, seconds=60, memory=1 << 30))
    monkeypatch.setattr(word_process, "_head", whole)

    def no_memory(*_: object) -> None:
        raise MemoryError

    monkeypatch.setattr(word, "add_chart", no_memory)
    chart = {"kind": "chart", "type": "bar", "categories": ["a"], "series": [{"name": "s", "values": [1]}]}
    with pytest.raises(MemoryError):
        word.build(word.Drawn("Big", 1, p.PIECES.validate_python([chart]), p.PageSettings(), {}))


def test_a_look_with_settings_this_version_does_not_know_is_still_drawn() -> None:
    """While a new version is rolled out, the service that stores documents may already answer more of a look."""
    look = DEFAULT_LOOK.model_dump(mode="json", by_alias=True)
    newer = {**look, "headingFont": "Georgia", "sheen": "matte", "colors": {**look["colors"], "glow": "101820"}}
    words = p.PIECES.validate_python([{"id": "pc_1", "kind": "heading", "level": 1, "text": "Terms"}])
    drawn = word.Drawn("Offer", 1, words, p.PageSettings(), {}, theme=newer)
    for made, part in (("docx", "word/styles.xml"), ("pptx", "ppt/slides/slide1.xml")):
        data = asyncio.run(word_process.draw(drawn, seconds=60, memory=1 << 30, file_format=made))
        with zipfile.ZipFile(io.BytesIO(data)) as held:
            assert b"Georgia" in held.read(part), f"{made}: what is known is drawn"


def test_a_slide_this_version_has_no_layout_for_is_drawn_by_what_it_holds() -> None:
    """A newer version stored it: in a layout, or in a place of a layout, that this one does not have."""
    title = {"kind": "heading", "level": 1, "text": "Prices", "slot": "title"}
    plans = {"kind": "list", "ordered": False, "items": ["Starter", "Team"], "slot": "plans"}
    price = {"kind": "figures", "items": [{"value": "$40", "label": "Seat"}, {"value": "$9", "label": "Guest"}]}
    held = [title, plans, {**price, "slot": "price"}, {"kind": "text", "text": "Billed monthly.", "slot": "term"}]
    for layout in ("poster", "message"):
        deck = [{"kind": "slide", "layout": layout, "elements": held, "notes": "Ask for their team size."}]
        drawn = word.Drawn("Offer", 1, p.PIECES.validate_python(deck), p.PageSettings(), {})
        file = asyncio.run(word_process.draw(drawn, seconds=60, memory=1 << 30, file_format="pptx"))
        slides: list[Any] = list(Presentation(io.BytesIO(file)).slides)
        said = " ".join(s.text_frame.text for one in slides for s in one.shapes if s.has_text_frame)
        missing = [x for x in ("Prices", "Starter", "Team", "$40", "Guest", "Billed monthly.") if x not in said]
        assert not missing, (layout, missing, said)
        assert "Ask for their team size." in slides[0].notes_slide.notes_text_frame.text, layout


def test_a_first_page_of_its_own_is_empty_until_typed_and_kept_out_while_off() -> None:
    pieces = p.PIECES.validate_python([{"kind": "text", "text": "Dear Ana,"}])
    words = {"left": [[{"kind": "text", "text": "Every page"}]]}
    first = {"center": [[{"kind": "text", "text": "Cover"}]]}
    settings = {"header": words, "footer": words, "firstFooter": first, "differentFirstPage": True}

    def drawn(**more: Any) -> Any:
        page = p.PageSettings.model_validate({**settings, **more})
        return Document(io.BytesIO(word.build(word.Drawn("Offer", 1, pieces, page, {})))).sections[0]

    section = drawn()
    assert section.different_first_page_header_footer
    assert not section.first_page_header.is_linked_to_previous
    assert [x.text for x in section.first_page_header.paragraphs] == [""]
    assert [x.text for x in section.first_page_footer.paragraphs] == ["\tCover"]
    assert [x.text for x in section.header.paragraphs] == ["Every page"]

    # At least 3.2 mm stays between a header or footer and the text, however tall it is. Its thin line and the 4pt
    # to it lie in that room; one with no words has no line.
    def ruled(paragraph: Any, side: str) -> Any:
        line = paragraph._p.pPr.find(f"{qn('w:pBdr')}/{qn('w:' + side)}")
        return 0 if line is None else Pt(int(line.get(qn("w:space"))) + int(line.get(qn("w:sz"))) / 8)

    head, foot = section.header.paragraphs[-1], section.footer.paragraphs[0]
    assert ruled(head, "bottom") and ruled(foot, "top") and not ruled(section.first_page_header.paragraphs[0], "bottom")
    assert head.paragraph_format.space_after + ruled(head, "bottom") >= Mm(3.19)
    assert foot.paragraph_format.space_before + ruled(foot, "top") >= Mm(3.19)
    # A picture that would make a header more than a third of the page is scaled down, and keeps its shape.
    drawing = io.BytesIO()
    Image.new("RGB", (10, 400), "green").save(drawing, "PNG")
    tall = {"kind": "image", "fileId": "fil_tall", "widthMm": 80, "alt": "Mast"}
    page = p.PageSettings.model_validate({"header": {"left": [[tall]]}})
    data = word.build(word.Drawn("Offer", 1, pieces, page, {"fil_tall": drawing.getvalue()}))
    made = Document(io.BytesIO(data)).sections[0]
    # With a picture the three places are the cells of a table, so their words stand at its top, and the one line
    # Word wants under a table is empty.
    assert len(made.header.tables) == 1 and [x.text for x in made.header.paragraphs] == [""]
    drawn_as = cast(Any, made.header)._element.xpath(".//wp:extent")[0]
    wide, high = int(drawn_as.get("cx")), int(drawn_as.get("cy"))
    third = cast(int, made.page_height) // 3
    assert third - Mm(1) < high <= third and abs(high - 40 * wide) <= 40
    assert abs(cast(int, made.header_distance) - Mm(5)) <= Mm(0.01)
    off = drawn(differentFirstPage=False)
    assert not off.different_first_page_header_footer
    assert off.first_page_footer.is_linked_to_previous


def test_a_character_a_word_file_cannot_hold_is_left_out_of_every_text_in_it() -> None:
    bad, png = "A\ufffeB", io.BytesIO()
    Image.new("RGB", (40, 20), "green").save(png, "PNG")
    words = [[{"kind": "text", "text": bad}]]
    pieces = p.PIECES.validate_python(
        [
            {"kind": "cover", "title": bad, "label": bad, "subtitle": bad, "figures": [[bad, bad]],
             "facts": [[bad, bad]],
             "logoFileId": "fil_p"},
            {"kind": "heading", "level": 1, "text": f"{bad} {{client}} {{loan}}"},
            {"kind": "list", "ordered": False, "items": [bad]},
            {"id": "pc_c", "kind": "columns", "attrs": {"widths": [50, 50]}},
            {"kind": "text", "text": "{client}", "parent": "pc_c", "column": 0},
            {"kind": "text", "text": bad, "parent": "pc_c", "column": 1},
            {"kind": "chart", "type": "pie", "categories": [bad], "series": [{"name": bad, "values": [1]}],
             "title": bad},
            {"kind": "figures", "items": [{"value": bad, "label": bad, "note": bad}] * 2},
            {"kind": "facts", "rows": [[bad, bad]]},
            {"kind": "image", "fileId": "fil_p", "alt": bad},
        ]
    )  # fmt: skip
    page = p.PageSettings.model_validate(
        {"header": {"left": words}, "footer": {"center": [[{"kind": "text", "text": "{client}"}]]}}
    )
    data = word.build(
        word.Drawn(bad, 1, pieces, page, {"fil_p": png.getvalue()}, fields={"loan": bad}, labels={"client": bad})
    )
    Document(io.BytesIO(data))
    held: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for name in z.namelist():
            if name.endswith((".xml", ".rels")):
                held[name] = z.read(name).decode()
            elif name.endswith(".xlsx"):
                with zipfile.ZipFile(io.BytesIO(z.read(name))) as book:
                    held |= {f"{name}/{n}": book.read(n).decode() for n in book.namelist() if n.endswith(".xml")}
    assert [name for name, xml in held.items() if "\ufffe" in xml or "&#65534;" in xml] == []
    assert "[AB]" in held["word/document.xml"]


def test_the_file_has_the_lines_titles_and_marks_the_screen_draws() -> None:
    pieces = p.PIECES.validate_python(
        [
            {"kind": "cover", "title": "Offer"},
            {"kind": "heading", "level": 1, "text": "Costs"},
            {"kind": "table", "columns": ["Item", "Cost"], "rows": [["Ovens", "186"], ["Paint", "4"]]},
            {"kind": "text", "text": "**What we need**\nTwo signatures", "attrs": {"style": "callout"}},
            {"kind": "text", "text": "**All bold, and no more**", "attrs": {"style": "callout"}},
            {
                "kind": "chart",
                "type": "line",
                "categories": ["2025", "2026"],
                "series": [{"name": "Sales", "values": [3, 4]}],
                "attrs": {"labels": True},
            },
        ]
    )
    first = {"left": [[{"kind": "text", "text": "Draft"}]]}
    page = p.PageSettings.model_validate({"differentFirstPage": True, "firstHeader": first})
    data = word.build(word.Drawn("Offer", 1, pieces, page, {}))
    document = cast(Any, Document(io.BytesIO(data)))
    # A cover without a picture has the fine lines, one in the accent, and its own header no line under it.
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shown: list[Any] = [Image.open(io.BytesIO(z.read(x))).convert("RGB") for x in z.namelist() if "/media/" in x]
        chart = z.read("word/charts/chart1.xml").decode()
    (cover,) = shown
    colors = cast(list[tuple[int, tuple[int, int, int]]], cover.getcolors(1 << 20))
    assert cover.width > 1000 and any(color[0] > color[2] + 60 for _, color in colors)
    assert not list(document.sections[0].first_page_header._element.iter(qn("w:pBdr")))
    # A page's title stands well over the text. A box's first line is its title when more follows.
    assert document.styles["Heading 1"].font.size == Pt(21)
    colored = [r.text for x in document.paragraphs for r in x.runs if str(r.font.color.rgb) == "143F33"]
    assert colored == ["What we need"]
    # A table has lines between its rows and none between its columns.
    lines = {x.tag.split("}")[1] for x in document.styles["Table Grid"].element.iter(qn("w:tblBorders")) for x in x}
    assert lines == {"insideH", "bottom"}
    # A dot on each point of a line, and its number in bold.
    assert '<c:symbol val="circle"/>' in chart and 'b="1"' in chart
