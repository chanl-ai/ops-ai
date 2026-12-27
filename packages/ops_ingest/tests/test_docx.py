# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Word files through `parse`, by failure mode: a list loses its numbers and bullets; the text of a header, a footer
or a text box is never read; a merged cell moves the values after it under the wrong column; a table inside a cell is
lost or read twice. Every file is built here with python-docx, so each test shows the Word structure it reads."""

from __future__ import annotations

import io

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml import parse_xml

from ops_ingest.models import Paragraph, ParsedDocument, Table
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


# One list definition (a `w:abstractNum`) and the lists made from it (each a `w:num`). A list that starts again, or
# starts at a number of its own, says so with a `w:startOverride`; one without it carries on the count.
_STEPS_DEFINITION = f"""
<w:abstractNum xmlns:w="{_W}" w:abstractNumId="90">
  <w:multiLevelType w:val="singleLevel"/>
  <w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>
</w:abstractNum>
"""
_LIST = f'<w:num xmlns:w="{_W}" w:numId="{{list_id}}"><w:abstractNumId w:val="90"/>{{start}}</w:num>'
_STARTS_AT = '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="{number}"/></w:lvlOverride>'
_IN_LIST = f'<w:numPr xmlns:w="{_W}"><w:ilvl w:val="0"/><w:numId w:val="{{list_id}}"/></w:numPr>'


def _with_lists(lists: dict[int, int | None]) -> DocxDocument:
    """A document holding the steps definition and one list per id, each with the number it starts at or None for a
    list that does not say."""
    d = Document()
    numbering = d.part.numbering_part.element
    first_list = numbering.find(f"{{{_W}}}num")
    assert first_list is not None
    first_list.addprevious(parse_xml(_STEPS_DEFINITION))
    for list_id, start in lists.items():
        numbering.append(
            parse_xml(_LIST.format(list_id=list_id, start=_STARTS_AT.format(number=start) if start else ""))
        )
    return d


def _step(d: DocxDocument, text: str, list_id: int) -> None:
    properties = d.add_paragraph(text)._p.get_or_add_pPr()  # pyright: ignore[reportPrivateUsage]
    # The stubs type a paragraph's properties as holding only more of themselves.
    properties.append(parse_xml(_IN_LIST.format(list_id=list_id)))  # pyright: ignore[reportArgumentType]


def test_a_second_word_list_that_starts_again_is_numbered_from_one() -> None:
    """Two procedures share one list definition and the second restarts its numbering: counted per definition, its
    first step reads "3." and an instruction to "repeat step 1" points at the wrong procedure."""
    d = _with_lists({91: None, 92: 1})
    d.add_paragraph("Before loading:")
    _step(d, "Check the trailer seals", 91)
    _step(d, "Weigh each pallet", 91)
    d.add_paragraph("After loading:")
    _step(d, "Close and seal the doors", 92)
    _step(d, "Sign the manifest", 92)

    doc = parse(_saved(d), filename="loading-steps.docx")

    assert [p.text for p in _paragraphs(doc)] == [
        "Before loading:",
        "1. Check the trailer seals",
        "2. Weigh each pallet",
        "After loading:",
        "1. Close and seal the doors",
        "2. Sign the manifest",
    ], doc.sections


def test_a_word_list_that_starts_at_a_number_of_its_own_is_numbered_from_it() -> None:
    """A page of a longer procedure starts at step 5: read from the definition's own start, it says step 1."""
    d = _with_lists({93: 5})
    _step(d, "Release the handbrake", 93)
    _step(d, "Report the departure time", 93)

    doc = parse(_saved(d), filename="departure-steps.docx")

    assert [p.text for p in _paragraphs(doc)] == ["5. Release the handbrake", "6. Report the departure time"]


def test_word_headers_and_footers_are_marked_furniture_and_a_text_box_is_text_where_it_hangs() -> None:
    """A policy's reference sits in the page header and its scope in a text box. The header repeats on every page, so
    it is marked and cleaning can leave it out; the box says something once, so a search finds its words. A box inside
    a header belongs to the header."""
    d = Document()
    header = d.sections[0].header.paragraphs[0]
    header.text = "Policy ref HR-12"
    d.sections[0].footer.paragraphs[0].text = "Uncontrolled when printed"
    d.add_paragraph("The night allowance is paid at one fifth of base pay for each hour worked.")
    box, stamp = "Applies to night shifts only", "Draft 4"
    # The stubs type a run's children as runs; a drawing is a child of another element type.
    d.add_paragraph().add_run().element.append(parse_xml(_TEXT_BOX.format(text=box)))  # pyright: ignore[reportArgumentType]
    header.add_run().element.append(parse_xml(_TEXT_BOX.format(text=stamp)))  # pyright: ignore[reportArgumentType]
    d.add_paragraph("Claims are made on the monthly timesheet and paid with the next salary.")

    doc = parse(_saved(d), filename="night-allowance.docx")

    assert [p.text for p in _paragraphs(doc) if not p.furniture] == [
        "The night allowance is paid at one fifth of base pay for each hour worked.",
        box,
        "Claims are made on the monthly timesheet and paid with the next salary.",
    ], doc.sections
    assert [p.text for p in _paragraphs(doc) if p.furniture] == ["Policy ref HR-12", "Uncontrolled when printed"]


# ---------------------------------------------------------------------------------------------------------
# Tables: merged cells and a table inside a cell
# ---------------------------------------------------------------------------------------------------------


def _ward_rota() -> bytes:
    """A rota by ward and shift: each ward's cell is merged down over its shifts, and one row's shift and hours are
    merged across into a single note."""
    d = Document()
    grid = [
        ["Ward", "Shift", "Hours", "Bleep"],
        ["Cardiology", "Early", "07:00 to 15:00", "4410"],
        ["", "Late", "15:00 to 23:00", "4411"],
        ["", "Night", "23:00 to 07:00", "4412"],
        ["Maternity", "Early", "07:00 to 15:00", "5520"],
        ["", "Closed for deep clean", "", "5500"],
    ]
    table = d.add_table(rows=len(grid), cols=4)
    for r, values in enumerate(grid):
        for c, value in enumerate(values):
            table.cell(r, c).text = value
    table.cell(1, 0).merge(table.cell(3, 0))
    table.cell(4, 0).merge(table.cell(5, 0))
    table.cell(5, 1).merge(table.cell(5, 2))
    return _saved(d)


def _cover_with_limits() -> bytes:
    """A cover summary whose second cell holds a table of its own: the limit for each kind of item."""
    d = Document()
    outer = d.add_table(rows=2, cols=2)
    outer.cell(0, 0).text = "Policy section"
    outer.cell(0, 1).text = "What is covered"
    outer.cell(1, 0).text = "Contents"
    covered = outer.cell(1, 1)
    covered.text = "Belongings kept at the insured address"
    inner = covered.add_table(rows=3, cols=2)
    for r, values in enumerate([["Item", "Limit"], ["Jewellery", "2,500 dollars"], ["Bicycles", "1,000 dollars"]]):
        for c, value in enumerate(values):
            inner.cell(r, c).text = value
    return _saved(d)


def test_a_word_table_with_cells_merged_down_keeps_each_value_under_its_column() -> None:
    """A merged cell is one cell in the file, so a row with one has fewer: read as they come, the values after it
    move left and a bleep number is indexed as the hours of a shift."""
    [table] = parse(_ward_rota(), filename="ward-rota.docx").tables

    assert table.headers == ["Ward", "Shift", "Hours", "Bleep"]
    assert [len(r) for r in table.rows] == [4, 4, 4, 4, 4], table.rows
    assert [r[3] for r in table.rows] == ["4410", "4411", "4412", "5520", "5500"], table.rows


def test_a_word_table_inside_a_cell_is_read_once() -> None:
    """A table inside a cell is not in the document's own list of tables: its limits are lost, or, once the cell's
    whole text is read, they sit both in the outer cell and in their own table and are found twice."""
    tables = parse(_cover_with_limits(), filename="home-cover.docx").tables

    assert [t.headers for t in tables if t.headers == ["Item", "Limit"]] == [["Item", "Limit"]], tables
    assert len(tables) == 2, tables
    [inner] = [t for t in tables if t.headers == ["Item", "Limit"]]
    [outer] = [t for t in tables if t is not inner]
    assert isinstance(inner, Table) and inner.rows == [["Jewellery", "2,500 dollars"], ["Bicycles", "1,000 dollars"]]
    outer_text = " ".join([*outer.headers, *(cell for row in outer.rows for cell in row)])
    for value in ("Item", "Limit", "Jewellery", "2,500 dollars", "Bicycles", "1,000 dollars"):
        assert value not in outer_text, outer.rows
