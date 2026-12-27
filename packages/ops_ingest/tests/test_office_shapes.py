"""Office files in the shapes people upload from forms and templates: words in content controls and text boxes, and
macro-enabled workbooks, documents and decks. Each file is built here so the shape under test is visible."""

from __future__ import annotations

import io
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation

from ops_ingest.parsers import UnsupportedFormatError, parse
from ops_ingest.reading import read

_TEXT_BOX = (
    '<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
    '<mc:Choice Requires="wps"><w:drawing><wps:txbx xmlns:wps="http://schemas.microsoft.com/office/word/2010/'
    'wordprocessingShape"><w:txbxContent><w:p><w:r><w:t>Residual risk rating: Medium</w:t></w:r></w:p>'
    "</w:txbxContent></wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict><v:textbox "
    'xmlns:v="urn:schemas-microsoft-com:vml"><w:txbxContent><w:p><w:r><w:t>Residual risk rating: Medium</w:t>'
    "</w:r></w:p></w:txbxContent></v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"
)
_FORM = (
    "<w:sdt><w:sdtPr/><w:sdtContent><w:p><w:r><w:t>Risk owner: Treasury operations</w:t></w:r></w:p>"
    '</w:sdtContent></w:sdt><w:p><w:r><w:t xml:space="preserve">Approved by </w:t></w:r><w:sdt><w:sdtPr/>'
    "<w:sdtContent><w:r><w:t>J. Okafor</w:t></w:r></w:sdtContent></w:sdt></w:p><w:tbl><w:tr><w:tc><w:p><w:r>"
    "<w:t>Control</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Status</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc>"
    "<w:p><w:r><w:t>Dual approval</w:t></w:r></w:p></w:tc><w:tc><w:sdt><w:sdtPr/><w:sdtContent><w:p><w:r>"
    "<w:t>Effective</w:t></w:r></w:p></w:sdtContent></w:sdt></w:tc></w:tr></w:tbl>"
)


FIXTURES = Path(__file__).parent / "fixtures"
MACRO_MARKER = b"MACRO-SOURCE-MUST-NOT-BE-READ"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MACRO_SAMPLES = {
    "escrow_memo.docm": ("word/vbaProject.bin", "application/vnd.ms-word.document.macroenabled.12", "second approver"),
    "rates.xlsm": ("xl/vbaProject.bin", "application/vnd.ms-excel.sheet.macroenabled.12", "Everyday chequing"),
    "pilot_deck.pptm": (
        "ppt/vbaProject.bin",
        "application/vnd.ms-powerpoint.presentation.macroenabled.12",
        "Go-live in the second quarter",
    ),
}


def _repack(data: bytes, edit: dict[str, tuple[bytes, bytes]]) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for item in src.infolist():
            body = src.read(item.filename)
            if item.filename in edit:
                old, new = edit[item.filename]
                body = re.sub(old, new, body, flags=re.S)
            z.writestr(item, body)
    return out.getvalue()


def _word(body: str) -> bytes:
    buf = io.BytesIO()
    Document().save(buf)
    return _repack(
        buf.getvalue(), {"word/document.xml": (rb"<w:body>.*<w:sectPr", f"<w:body>{body}<w:sectPr".encode())}
    )


def test_a_form_word_file_is_read_from_its_content_controls_and_text_boxes() -> None:
    doc = parse(_word(_FORM + _TEXT_BOX), filename="risk-assessment.docx")

    text = doc.plain_text()
    assert "Risk owner: Treasury operations" in text
    assert "Approved by J. Okafor" in text
    assert doc.tables[0].rows == [["Dual approval", "Effective"]]
    # Word writes every text box twice (a copy for old readers); it is read once.
    assert text.count("Residual risk rating: Medium") == 1


def test_a_macro_enabled_workbook_is_read_like_a_plain_one() -> None:
    wb = Workbook()
    sheet = wb.active
    assert sheet is not None
    sheet.append(["Product", "Rate"])
    sheet.append(["Everyday chequing", "0.01%"])
    buf = io.BytesIO()
    wb.save(buf)
    xlsm = _repack(
        buf.getvalue(),
        {
            "[Content_Types].xml": (
                rb"application/vnd\.openxmlformats-officedocument\.spreadsheetml\.sheet\.main\+xml",
                b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
            )
        },
    )

    for mime in ("application/vnd.ms-excel.sheet.macroenabled.12", None):
        doc = parse(xlsm, filename="Northwind Pilot Rates.xlsm", mime_type=mime)
        assert doc.tables[0].rows == [["Everyday chequing", "0.01%"]]


@pytest.mark.parametrize("name", MACRO_SAMPLES)
def test_a_macro_in_a_file_is_never_run_or_returned(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    part, mime, words = MACRO_SAMPLES[name]
    data = (FIXTURES / name).read_bytes()
    macro = zipfile.ZipFile(io.BytesIO(data)).read(part)
    assert macro.startswith(OLE) and MACRO_MARKER in macro, "the sample has no macro part to leave alone"

    def ran(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"reading {name} started a program: {args}")

    monkeypatch.setattr(subprocess, "Popen", ran)

    parsed = parse(data, filename=name, mime_type=mime).model_dump_json()
    reading = read(data, filename=name, mime_type=mime).model_dump_json()

    for returned in (parsed, reading):
        assert words in returned
        assert MACRO_MARKER.decode() not in returned and "vbaProject" not in returned


@pytest.mark.parametrize("given", [True, False], ids=["type named", "type from the name"])
@pytest.mark.parametrize("name", MACRO_SAMPLES)
@pytest.mark.parametrize("reader", [parse, read], ids=["parse", "read"])
def test_a_macro_file_locked_with_a_password_says_so(reader: Any, name: str, given: bool) -> None:
    locked = (FIXTURES / "locked_office.bin").read_bytes()

    with pytest.raises(ValueError, match="saved with a password"):
        reader(locked, filename=name, mime_type=MACRO_SAMPLES[name][1] if given else None)


@pytest.mark.parametrize(
    ("name", "kind"),
    [("memo.docx", "a Word"), ("rates.xlsx", "an Excel"), ("deck.pptx", "a PowerPoint")],
)
@pytest.mark.parametrize("reader", [parse, read], ids=["parse", "read"])
def test_a_broken_office_file_is_refused_in_plain_words(reader: Any, name: str, kind: str) -> None:
    with pytest.raises(ValueError) as e:
        reader(b"PK\x03\x04 cut off part way through the upload", filename=name)

    assert str(e.value) == f"{name} is not {kind} file that can be opened"


def test_a_file_that_cannot_be_read_says_which_files_can() -> None:
    with pytest.raises(UnsupportedFormatError) as e:
        parse(b"PK", filename="model.numbers")

    assert "model.numbers is a type of file that cannot be read" in str(e.value)
    assert "Excel" in str(e.value)


def _without_properties(document: Any) -> bytes:
    """The file as a tool that writes no properties part leaves it."""
    saved, out = io.BytesIO(), io.BytesIO()
    document.save(saved)
    with zipfile.ZipFile(saved) as src, zipfile.ZipFile(out, "w") as z:
        for item in src.infolist():
            body = src.read(item.filename)
            if item.filename == "docProps/core.xml":
                continue
            if item.filename == "_rels/.rels":
                body = re.sub(rb"<Relationship [^>]*core-properties[^>]*/>", b"", body)
            if item.filename == "[Content_Types].xml":
                body = re.sub(rb"<Override [^>]*docProps/core[^>]*/>", b"", body)
            z.writestr(item.filename, body)
    return out.getvalue()


def test_an_office_file_without_properties_is_titled_by_its_first_heading_and_names_no_author_or_date() -> None:
    memo = Document()
    memo.add_heading("Escrow release memo", 1)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    assert slide.shapes.title is not None
    slide.shapes.title.text = "Branch pilot results"
    rates = Workbook()
    assert rates.active is not None
    rates.active.append(["Product", "Rate"])
    found = {
        name: parse(_without_properties(file), filename=name)
        for name, file in (("memo.docx", memo), ("deck.pptx", deck), ("rates.xlsx", rates))
    }
    assert found["memo.docx"].title == "Escrow release memo"
    assert found["deck.pptx"].title == "Branch pilot results"
    for name, doc in found.items():
        assert (doc.source.title, doc.source.author, doc.source.modified) == (None, None, None), (name, doc.source)
