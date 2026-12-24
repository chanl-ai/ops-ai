# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Word documents. Paragraphs and tables are read in body order so a table stays under its heading."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from typing import Any, cast

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph as DocxParagraph

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder, UnreadableFileError

_HEADING_STYLE = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)
# A numbered line such as "2. Open risks" or "3) Next steps".
_NUMBERED = re.compile(r"^\d{1,2}(\.\d{1,2})*[.)]?\s+\S")
# A line read as a heading in a file with no heading styles is at most this long and does not end like a sentence.
_INFERRED_MAX_CHARS = 80
_INFERRED_MAX_WORDS = 10
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_P, _TBL, _TR, _TC = qn("w:p"), qn("w:tbl"), qn("w:tr"), qn("w:tc")
_T, _TAB, _BR, _CR = qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")
_SDT, _SDT_CONTENT, _TXBX = qn("w:sdt"), qn("w:sdtContent"), qn("w:txbxContent")
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
_BOX = frozenset({_TXBX})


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
    Text boxes anchored in it are read as paragraphs of their own, so their words are left out here."""
    parts: list[str] = []
    for el in p.iter(_T, _TAB, _BR, _CR):
        if _under(el, p, _BOX):
            continue
        parts.append(el.text or "" if el.tag == _T else "\t" if el.tag == _TAB else "\n")
    return "".join(parts)


def _blocks(parent: Any) -> Iterator[Any]:
    """Paragraphs and tables in reading order. Content controls (w:sdt), which forms and templates put whole
    sections in, are opened rather than skipped, and each text box follows the paragraph it is anchored in.
    The Fallback copy Word writes of every text box for old readers is skipped, so each box is read once."""
    for child in parent.iterchildren():
        if child.tag == _SDT:
            content = child.find(_SDT_CONTENT)
            if content is not None:
                yield from _blocks(content)
        elif child.tag == _TBL:
            yield child
        elif child.tag == _P:
            yield child
            for box in child.iter(_TXBX):
                if not _under(box, child, _BOX | {_FALLBACK}):
                    yield from _blocks(box)


def _cell_text(tc: Any) -> str:
    lines = (_text(p) for p in tc.iter(_P) if not _under(p, tc, frozenset({_FALLBACK})))
    return "\n".join(line for line in lines if line.strip()).strip()


def _table_rows(tbl: Any) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in tbl.iter(_TR):
        if _under(tr, tbl, frozenset({_TBL})):
            continue  # a nested table's rows are read as text of the cell that holds it
        cells: list[str] = []
        for tc in tr.iter(_TC):
            if _under(tc, tr, frozenset({_TBL})):
                continue
            cells.append(_cell_text(tc))
        rows.append(cells)
    return rows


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

    body = document._body  # pyright: ignore[reportPrivateUsage]
    for el in _blocks(cast(Any, document.element).body):
        if el.tag == _TBL:
            rows = _table_rows(el)
            if rows:
                builder.table(rows[0], rows[1:], keep_as_table=parsing.tables)
            continue
        block = DocxParagraph(el, body)
        text = _text(el)
        level = _heading_level(block)
        if level is None and not styled and _inferred_heading(block, text):
            level = 1
        if level is not None:
            builder.heading(text, level)
        else:
            builder.paragraph(text)

    props = document.core_properties
    source = SourceMetadata(
        filename=filename,
        mime_type=DOCX_MIME,
        size_bytes=len(data),
        title=props.title or None,
        author=props.author or None,
        created=props.created.isoformat() if props.created else None,
        modified=props.modified.isoformat() if props.modified else None,
        fields=fields or {},
    )
    return builder.build(title=props.title or None, source=source)
