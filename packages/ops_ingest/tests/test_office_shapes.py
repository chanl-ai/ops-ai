"""Office files in the shapes people upload from forms and templates: words in content controls and text boxes, and
macro-enabled workbooks, documents and decks. Each file is built here so the shape under test is visible."""

from __future__ import annotations

import io
import re
import zipfile

import pytest
from docx import Document
from openpyxl import Workbook

from ops_ingest.parsers import UnsupportedFormatError, parse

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
        doc = parse(xlsm, filename="TD Helix US Pilot CRA.xlsm", mime_type=mime)
        assert doc.tables[0].rows == [["Everyday chequing", "0.01%"]]


def test_a_file_that_cannot_be_read_says_which_files_can() -> None:
    with pytest.raises(UnsupportedFormatError) as e:
        parse(b"PK", filename="model.numbers")

    assert "model.numbers is a type of file that cannot be read" in str(e.value)
    assert "Excel" in str(e.value)
