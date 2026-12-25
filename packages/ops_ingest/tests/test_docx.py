# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Word files through `parse`, by failure mode: a list loses its numbers and bullets; the text of a header, a footer
or a text box is never read. Every file is built here with python-docx, so each test shows the Word structure it
reads."""

from __future__ import annotations

import io

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml import parse_xml

from ops_ingest.models import Paragraph, ParsedDocument
from ops_ingest.parsers import parse

# ---------------------------------------------------------------------------------------------------------
# Lists, headers, footers and text boxes
# ---------------------------------------------------------------------------------------------------------

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
# A text box as Word saves it: the drawing for current readers and the same words again as a fallback picture for
# older ones, both inside one run of a body paragraph.
_TEXT_BOX = f"""
<mc:AlternateContent
    xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
    xmlns:w="{_W}"
    xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
    xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
    xmlns:v="urn:schemas-microsoft-com:vml">
  <mc:Choice Requires="wps">
    <w:drawing>
      <wp:inline distT="0" distB="0" distL="0" distR="0">
        <wp:extent cx="2400000" cy="400000"/>
        <wp:docPr id="1" name="Text Box 1"/>
        <a:graphic>
          <a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">
            <wps:wsp>
              <wps:cNvSpPr txBox="1"/>
              <wps:spPr/>
              <wps:txbx>
                <w:txbxContent><w:p><w:r><w:t>{{text}}</w:t></w:r></w:p></w:txbxContent>
              </wps:txbx>
              <wps:bodyPr/>
            </wps:wsp>
          </a:graphicData>
        </a:graphic>
      </wp:inline>
    </w:drawing>
  </mc:Choice>
  <mc:Fallback>
    <w:pict>
      <v:shape type="#_x0000_t202" style="width:189pt;height:31pt">
        <v:textbox>
          <w:txbxContent><w:p><w:r><w:t>{{text}}</w:t></w:r></w:p></w:txbxContent>
        </v:textbox>
      </v:shape>
    </w:pict>
  </mc:Fallback>
</mc:AlternateContent>
"""


def _saved(document: DocxDocument) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _paragraphs(doc: ParsedDocument) -> list[Paragraph]:
    return [b for s in doc.sections for b in s.blocks if isinstance(b, Paragraph)]


def test_a_word_numbered_list_keeps_its_numbers_and_bullets() -> None:
    """Word keeps "1." and the bullet in the list's numbering, not in the text, so a restart procedure read as plain
    lines no longer says which step comes second or which lines are the parts of it."""
    d = Document()
    d.add_paragraph("To restart the filling line after a jam, follow these steps in order.")
    d.add_paragraph("Stop the conveyor and lock out the power", style="List Number")
    d.add_paragraph("Clear the jam", style="List Number")
    d.add_paragraph("Remove broken glass with the brush, never by hand", style="List Bullet")
    d.add_paragraph("Check the guide rails for bent sections", style="List Bullet")
    d.add_paragraph("Reset the counter and restart at half speed", style="List Number")

    doc = parse(_saved(d), filename="line-restart.docx")

    assert [p.text for p in _paragraphs(doc)] == [
        "To restart the filling line after a jam, follow these steps in order.",
        "1. Stop the conveyor and lock out the power",
        "2. Clear the jam",
        "- Remove broken glass with the brush, never by hand",
        "- Check the guide rails for bent sections",
        "3. Reset the counter and restart at half speed",
    ], doc.sections


def test_word_header_footer_and_text_box_text_is_read_and_marked_furniture() -> None:
    """A policy's reference sits in the page header and its scope in a text box: unread, a search for either finds
    nothing; read as body text, they repeat inside passages, so each is read once and marked as furniture."""
    d = Document()
    d.sections[0].header.paragraphs[0].text = "Policy ref HR-12"
    d.sections[0].footer.paragraphs[0].text = "Uncontrolled when printed"
    d.add_paragraph("The night allowance is paid at one fifth of base pay for each hour worked.")
    box = "Applies to night shifts only"
    # The stubs type a run's children as runs; a drawing is a child of another element type.
    d.add_paragraph().add_run().element.append(parse_xml(_TEXT_BOX.format(text=box)))  # pyright: ignore[reportArgumentType]
    d.add_paragraph("Claims are made on the monthly timesheet and paid with the next salary.")

    doc = parse(_saved(d), filename="night-allowance.docx")

    marks: dict[str, list[bool]] = {}
    for p in _paragraphs(doc):
        marks.setdefault(p.text, []).append(p.furniture)
    assert {text: marks.get(text) for text in ("Policy ref HR-12", "Uncontrolled when printed", box)} == {
        "Policy ref HR-12": [True],
        "Uncontrolled when printed": [True],
        box: [True],
    }, doc.sections
    assert marks["The night allowance is paid at one fifth of base pay for each hour worked."] == [False]
    assert marks["Claims are made on the monthly timesheet and paid with the next salary."] == [False]
