# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Word documents. Paragraphs and tables are read in body order so a table stays under its heading.

A list item reads with the marker Word shows beside it ("2.", "b)", or "-" for a bullet): the marker is kept in the
list's numbering, never in the paragraph's text. Headers and footers are read once each and marked as page furniture, so
a reference printed in a header is found and cleaning can still leave it out. A text box in the body is text: its lines
are paragraphs after the paragraph or table it hangs on. `page_furniture` names all three apart, for the Markdown an
extraction reads."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from typing import Any, Literal, cast

from docx import Document
from docx.document import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder, UnreadableFileError, package_properties

_HEADING_STYLE = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)
# A numbered line such as "2. Open risks" or "3) Next steps".
_NUMBERED = re.compile(r"^\d{1,2}(\.\d{1,2})*[.)]?\s+\S")
# A line read as a heading in a file with no heading styles is at most this long and does not end like a sentence.
_INFERRED_MAX_CHARS = 80
_INFERRED_MAX_WORDS = 10
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_P, _TBL = qn("w:p"), qn("w:tbl")
_T, _TAB, _BR, _CR = qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")
_SDT, _SDT_CONTENT, _TXBX = qn("w:sdt"), qn("w:sdtContent"), qn("w:txbxContent")
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_BOX = frozenset({_TXBX})
#: What a bullet reads as, whatever glyph the list draws.
BULLET = "-"
_LEVEL_REFERENCE = re.compile(r"%(\d)")

Region = Literal["header", "footer", "box"]


def _val(element: Any, child: str) -> str | None:
    found = element.find(f"{_W}{child}") if element is not None else None
    return found.get(f"{_W}val") if found is not None else None


def _letters(n: int) -> str:
    """1 is a, 26 is z, 27 is aa, as Word counts lettered items."""
    out = ""
    while n > 0:
        n, rest = divmod(n - 1, 26)
        out = chr(ord("a") + rest) + out
    return out


def _roman(n: int) -> str:
    out = ""
    for value, mark in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"),
                        (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):  # fmt: skip
        while n >= value:
            out, n = out + mark, n - value
    return out


def _counted(n: int, fmt: str) -> str:
    match fmt:
        case "lowerLetter":
            return _letters(n)
        case "upperLetter":
            return _letters(n).upper()
        case "lowerRoman":
            return _roman(n)
        case "upperRoman":
            return _roman(n).upper()
        case _:
            return str(n)


class _Lists:
    """The marker of each list item, counted as the items are read in body order. A paragraph is in a list through
    its own numbering or through its style's (List Number, List Bullet). Lists made from one definition share its
    count, as in Word, until one says where it starts: from its first item on, that list counts from there."""

    def __init__(self, document: DocxDocument) -> None:
        self._levels: dict[str, dict[int, tuple[str, str, int]]] = {}
        self._lists: dict[str, str] = {}
        self._counts: dict[str, dict[int, int]] = {}
        #: Per list, the number each level starts at when the list says so itself.
        self._starts: dict[str, dict[int, int]] = {}
        self._started: set[tuple[str, int]] = set()
        try:
            root: Any = document.part.numbering_part.element
        except (KeyError, NotImplementedError):
            return
        for abstract in root.iter(f"{_W}abstractNum"):
            levels: dict[int, tuple[str, str, int]] = {}
            for level in abstract.iter(f"{_W}lvl"):
                start = _val(level, "start")
                fmt, text = _val(level, "numFmt") or "decimal", _val(level, "lvlText") or ""
                levels[int(level.get(f"{_W}ilvl") or 0)] = (fmt, text, int(start) if start else 1)
            self._levels[str(abstract.get(f"{_W}abstractNumId"))] = levels
        for num in root.iter(f"{_W}num"):
            abstract_id = _val(num, "abstractNumId")
            if abstract_id is None:
                continue
            list_id = str(num.get(f"{_W}numId"))
            self._lists[list_id] = abstract_id
            for override in num.iter(f"{_W}lvlOverride"):
                start = _val(override, "startOverride")
                if start is not None and start.lstrip("-").isdigit():
                    self._starts.setdefault(list_id, {})[int(override.get(f"{_W}ilvl") or 0)] = int(start)

    @staticmethod
    def _numbering(paragraph: DocxParagraph) -> tuple[str, int] | None:
        """The list and level the paragraph is numbered in, from itself or the nearest style that says."""
        found: Any = None
        properties: Any = paragraph._p.pPr  # pyright: ignore[reportPrivateUsage]
        style: Any = paragraph.style
        while True:
            found = properties.find(f"{_W}numPr") if properties is not None else None
            if found is not None or style is None:
                break
            properties, style = style.element.pPr, style.base_style
        list_id = _val(found, "numId")
        if list_id is None or list_id == "0":
            return None
        return list_id, int(_val(found, "ilvl") or 0)

    def marker(self, paragraph: DocxParagraph) -> str:
        """What Word shows before the paragraph, or nothing when it is not a list item."""
        numbering = self._numbering(paragraph)
        abstract = self._lists.get(numbering[0]) if numbering else None
        if numbering is None or abstract is None or numbering[1] not in self._levels.get(abstract, {}):
            return ""
        level = numbering[1]
        levels = self._levels[abstract]
        counts = self._counts.setdefault(abstract, {})
        own_start = self._starts.get(numbering[0], {}).get(level)
        if own_start is not None and (numbering[0], level) not in self._started:
            self._started.add((numbering[0], level))
            counts[level] = own_start - 1
        counts[level] = counts.get(level, levels[level][2] - 1) + 1
        # A new item starts the levels under it again.
        for deeper in [k for k in counts if k > level]:
            del counts[deeper]
        fmt, text, _ = levels[level]
        if fmt == "bullet":
            return BULLET
        if fmt == "none":
            return ""

        def counted(match: re.Match[str]) -> str:
            at = int(match.group(1)) - 1
            return _counted(counts.get(at, levels.get(at, levels[level])[2]), levels.get(at, levels[level])[0])

        return _LEVEL_REFERENCE.sub(counted, text).strip()


def _boxes(element: Any) -> list[list[str]]:
    """The lines of each text box anchored in `element`. Word saves a box twice, as a drawing and as a fallback
    picture of the same words, so a box whose lines were already read is left out."""
    found: list[list[str]] = []
    for box in element.iter(f"{_W}txbxContent"):
        lines = ["".join(str(t.text or "") for t in p.iter(f"{_W}t")) for p in box.iter(f"{_W}p")]
        lines = [line.strip() for line in lines if line.strip()]
        if lines and lines not in found:
            found.append(lines)
    return found


def _edges(document: DocxDocument, region: Literal["header", "footer"]) -> list[list[str]]:
    """Each section's header or footer as its lines, one that repeats the section before left out."""
    found: list[list[str]] = []
    for section in document.sections:
        part = section.header if region == "header" else section.footer
        lines = [p.text.strip() for p in part.paragraphs if p.text.strip()]
        lines += [" | ".join(c.text for c in row.cells) for t in part.tables for row in t.rows]
        if lines and lines not in found:
            found.append(lines)
    return found


def page_furniture(document: DocxDocument) -> Iterator[tuple[Region, list[str]]]:
    """What a Word file prints around its body: each header and footer, then each text box, as its lines."""
    for region in ("header", "footer"):
        for lines in _edges(document, region):
            yield region, lines
    root: Any = document.element
    for lines in _boxes(root.body):
        yield "box", lines


def _heading_level(paragraph: DocxParagraph) -> int | None:
    style = paragraph.style
    name = (style.name or "") if style is not None else ""
    if name.lower() == "title":
        return 1
    match = _HEADING_STYLE.match(name)
    return int(match.group(1)) if match else None


def _bold(paragraph: DocxParagraph) -> bool:
    """Every run with text is bold, set on the run or on its character or paragraph style."""
    runs = [r for r in paragraph.runs if r.text.strip()]
    if not runs:
        return False
    style_bold = bool(paragraph.style is not None and paragraph.style.font.bold)
    return all(r.bold or (r.bold is None and (style_bold or bool(r.style.font.bold))) for r in runs)


def _inferred_heading(paragraph: DocxParagraph, words: str) -> bool:
    """A short line written as a heading without a heading style: all bold, or numbered, and not ending like a
    sentence. Used only in a file that has no heading styles at all, so a styled file keeps exactly its own headings."""
    text = " ".join(words.split())
    if not text or len(text) > _INFERRED_MAX_CHARS or len(text.split()) > _INFERRED_MAX_WORDS:
        return False
    if text[-1] in ".,;:!?":
        return False
    return _bold(paragraph) or bool(_NUMBERED.match(text))


def _under(el: Any, top: Any, tags: frozenset[str]) -> bool:
    """Whether `el` sits inside one of `tags` below `top`."""
    for parent in el.iterancestors():
        if parent is top:
            return False
        if parent.tag in tags:
            return True
    return False


def _text(p: Any) -> str:
    """A paragraph's own words: its runs, including those inside inline content controls, hyperlinks and fields.
    Text boxes anchored in it are read apart (`_boxes`), so their words are left out here."""
    parts: list[str] = []
    for el in p.iter(_T, _TAB, _BR, _CR):
        if _under(el, p, _BOX):
            continue
        parts.append(el.text or "" if el.tag == _T else "\t" if el.tag == _TAB else "\n")
    return "".join(parts)


def _blocks(parent: Any) -> Iterator[Any]:
    """Paragraphs and tables in reading order. Content controls (w:sdt), which forms and templates put whole
    sections in, are opened rather than skipped."""
    for child in parent.iterchildren():
        if child.tag == _SDT:
            content = child.find(_SDT_CONTENT)
            if content is not None:
                yield from _blocks(content)
        elif child.tag in (_P, _TBL):
            yield child


def _cell_text(tc: Any) -> str:
    """A cell's own words, with those inside its content controls. A table inside the cell is read as a table of its
    own (`_inner_tables`), and a text box's fallback copy is left out."""
    apart = frozenset({_TBL, _FALLBACK, _TXBX})
    lines = (_text(p) for p in tc.iter(_P) if not _under(p, tc, apart))
    return "\n".join(line for line in lines if line.strip()).strip()


def _table_rows(table: DocxTable) -> list[list[str]]:
    """The table's rows, each with one text per column of the grid. Word gives a merged cell once for every column or
    row it covers: across, its text stays under its first column and the columns it covers are left empty, so the
    values after it keep their headings; down, it is repeated on each row, so every row says which group it is in."""
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        previous: object = None
        for cell in row.cells:
            cells.append("" if cell._tc is previous else _cell_text(cell._tc))  # pyright: ignore[reportPrivateUsage]
            previous = cell._tc  # pyright: ignore[reportPrivateUsage]
        rows.append(cells)
    return rows


def _inner_tables(table: DocxTable) -> Iterator[DocxTable]:
    """The tables inside the table's cells, and the tables inside those, each once: a cell's own text does not hold
    them, and a merged cell is given once per column or row it covers."""
    seen: list[object] = []
    for row in table.rows:
        for cell in row.cells:
            for inner in cell.tables:
                if any(inner._tbl is known for known in seen):  # pyright: ignore[reportPrivateUsage]
                    continue
                seen.append(inner._tbl)  # pyright: ignore[reportPrivateUsage]
                yield inner
                yield from _inner_tables(inner)


def parse_docx(
    data: bytes,
    *,
    filename: str,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
) -> ParsedDocument:
    parsing = parsing or ParsingSettings()
    try:
        document = Document(io.BytesIO(data))
    except (zipfile.BadZipFile, PackageNotFoundError, KeyError) as exc:
        raise UnreadableFileError(filename, "a Word") from exc
    builder = DocumentBuilder()
    styled = any(_heading_level(p) is not None for p in document.paragraphs)
    lists = _Lists(document)

    def furniture(groups: list[list[str]]) -> None:
        for line in (line for lines in groups for line in lines):
            builder.paragraph(line, furniture=True)

    furniture(_edges(document, "header"))
    body = document._body  # pyright: ignore[reportPrivateUsage]
    for el in _blocks(cast(Any, document.element).body):
        if el.tag == _P:
            block = DocxParagraph(el, body)
            text = _text(el)
            level = _heading_level(block)
            if level is None and not styled and _inferred_heading(block, text):
                level = 1
            if level is not None:
                builder.heading(text, level)
            else:
                marker = lists.marker(block) if text.strip() else ""
                builder.paragraph(f"{marker} {text.strip()}" if marker else text)
        else:
            outer = DocxTable(el, body)
            for table in (outer, *_inner_tables(outer)):
                rows = _table_rows(table)
                if rows:
                    builder.table(rows[0], rows[1:], keep_as_table=parsing.tables)
        for line in (line for lines in _boxes(el) for line in lines):
            builder.paragraph(line)
    furniture(_edges(document, "footer"))

    props = package_properties(document.part.package)
    title = (props.title or None) if props else None
    source = SourceMetadata(
        filename=filename,
        mime_type=DOCX_MIME,
        size_bytes=len(data),
        title=title,
        author=(props.author or None) if props else None,
        created=props.created.isoformat() if props and props.created else None,
        modified=props.modified.isoformat() if props and props.modified else None,
        fields=fields or {},
    )
    return builder.build(title=title, source=source)
