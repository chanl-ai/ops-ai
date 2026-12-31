# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What a reading holds: the file's facts and, per page, how it was read, its text, blocks, words and form fields.

Boxes are `[x0, top, x1, bottom]` as fractions of the page from its top left, so a box means the same on a PDF page in
points, a scan in pixels and any resolution it is drawn at. Fields serialise in camelCase like the rest of the
package's models (`model_dump(by_alias=True)`).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.alias_generators import to_camel

#: Part of every stored reading's key. Raised whenever the output for the same bytes and settings changes, so an old
#: reading is read again rather than served.
READER_VERSION = "reading-7"
#: The version in which the reading of some file types last changed, with those types. A reading of one of them is
#: stored under that version when it is later than READER_VERSION, so only files of those types are read again and a
#: scan, whose reading did not change and costs money, keeps the reading it has.
CHANGED_IN: dict[str, frozenset[str]] = {
    "reading-8": frozenset({"text/html", "application/xhtml+xml", "text/markdown", "text/plain"}),
    # Letters drawn twice on a PDF page are read once, and a table with lines between its rows only is read as a table.
    "reading-12": frozenset({"application/pdf"}),
    # A deck that carries no properties is titled by its first heading.
    "reading-13": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "application/vnd.ms-powerpoint.presentation.macroenabled.12",
        }
    ),
    # An OpenDocument or rich text file attached to an email is read, not named as unread.
    "reading-14": frozenset({"message/rfc822"}),
    # A sheet that holds only a picture is a page of its own, for a model to describe.
    "reading-15": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-excel.sheet.macroenabled.12",
        }
    ),
    # A text box in the body of a Word file is text, not page furniture.
    "reading-16": frozenset(
        {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.ms-word.document.macroenabled.12",
        }
    ),
    # A table's header row in an OpenDocument file is read whichever pandoc is installed.
    "reading-17": frozenset({"application/vnd.oasis.opendocument.text"}),
    # A web page's drawn comparisons are tables, its folded answers are read, and its copy for phones is left out.
    "reading-19": frozenset({"text/html", "application/xhtml+xml"}),
}


def version_number(version: str) -> int | None:
    """The count at the end of a reader version; None for a version that carries none."""
    _, _, count = version.rpartition("-")
    return int(count) if count.isdecimal() else None


def version_of(mime_type: str | None, newest: str = READER_VERSION) -> str:
    """The reader version a file of this type is read and stored under: `newest`, or the later version that last
    changed how the type is read (CHANGED_IN)."""
    base = version_number(newest)
    if base is None:
        return newest
    later = [(n, v) for v, types in CHANGED_IN.items() if mime_type in types and (n := version_number(v)) and n > base]
    return max(later)[1] if later else newest


OcrMode = Literal["off", "auto", "always"]
#: How a page was read: its text layer, OCR of the whole page, its text layer plus OCR of its picture areas, a model
#: that can see describing a page that had no text (documents-service's picture reading), or not at all
#: (`unread_reason` says why).
PageSource = Literal["text", "ocr", "mixed", "model", "none"]
BlockKind = Literal["title", "heading", "paragraph", "table"]
#: Why a page was not read, for code to branch on; `unread_reason` is words for a person and may be rewritten.
#: `no_words`: the page's picture was read for words and holds none. `other`: any other reason, set where a note
#: takes the reason's place, so that a page read now never loses why it was not read without saying so.
UnreadCode = Literal["no_words", "other"]
NO_WORDS: UnreadCode = "no_words"
NOTHING_FOUND = "no text found, even by OCR"
#: Starts the reason, or the warning, of a page whose picture no model described.
NOT_DESCRIBED = "Not described: "
FieldKind = Literal["text", "checkbox", "choice", "signature"]
Box = list[float]

_LANGUAGE = re.compile(r"^[A-Za-z_]+(\+[A-Za-z_]+)*$")


class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class ReadingSettings(_Model):
    """The settings that change what is read from the same bytes, and so are part of a stored reading's key."""

    ocr: OcrMode = "auto"
    #: A Tesseract language, or several joined by `+` (`eng+fra`).
    language: str = "eng"

    @field_validator("language")
    @classmethod
    def _language(cls, value: str) -> str:
        if not _LANGUAGE.match(value):
            raise ValueError(f"not a Tesseract language: {value!r}")
        return value

    @property
    def key(self) -> str:
        return f"{self.ocr}:{self.language}"


class Line(_Model):
    text: str
    box: Box | None = None


class Cell(_Model):
    id: str
    row: int
    col: int
    row_span: int = 1
    col_span: int = 1
    text: str
    box: Box | None = None
    #: The table's first row with any text, read as its header.
    header: bool = False


class Block(_Model):
    """One run of content in reading order. A paragraph keeps its lines (and their boxes) so the page's text can put
    each on its own line; a table keeps its cells."""

    id: str
    kind: BlockKind
    text: str
    box: Box | None = None
    #: Position in the page's reading order.
    order: int = 0
    #: For a title or heading: 1 is the largest size in the file.
    level: int | None = None
    lines: list[Line] = Field(default_factory=list[Line])
    cells: list[Cell] = Field(default_factory=list[Cell])
    caption: str | None = None
    #: The worksheet a spreadsheet table came from.
    sheet: str | None = None
    #: Whether the block came from the text layer, from OCR, or from a model describing the page's picture.
    read_by: Literal["text", "ocr", "model"] = "text"
    #: Page furniture (HTML navigation, banners and footers, a page's running number line, a slide's footer), or inside
    #: the main or article element. Kept in the reading so a cleaning change splits it again without reading it again.
    furniture: bool = False
    main: bool = False
    #: The file was drawn as pages and this block's words are on none of them: it keeps its place in the reading order
    #: beside the blocks of the page before it, and nothing may cite a page for it.
    unplaced: bool = False


#: A page number on its own: "Page 3", "Page 3 of 12", "- 3 -", "3 / 12".
_DASH = r"[-\u2013\u2014]"
_PAGE_NUMBER = re.compile(
    rf"(page\s+\d{{1,4}}|{_DASH}?\s*\d{{1,3}}(?=\s*({_DASH}|of|/|$)))(\s*(of|/)\s*\d{{1,4}})?\s*{_DASH}?",
    re.IGNORECASE,
)
#: How far into a page, as a share of its height, a running header or footer sits.
_MARGIN = 0.1


def page_number_line(box: Box | None, lines: list[Line]) -> bool:
    """Whether a text-layer or OCR paragraph is a page's running header or footer: a short line in the top or bottom
    margin holding the page number. Only that shape, because a source that cleans page furniture drops the block."""
    if box is None or not (box[1] >= 1 - _MARGIN or box[3] <= _MARGIN):
        return False
    if len(lines) > 2 or sum(len(line.text) for line in lines) > 80:
        return False
    return any(_PAGE_NUMBER.fullmatch(part.strip()) for line in lines for part in re.split(r"[|·•]", line.text))


class Word(_Model):
    text: str
    box: Box
    #: 1.0 from a text layer, Tesseract's confidence (0 to 1) from OCR.
    confidence: float


class FormField(_Model):
    """A field of a fillable PDF form, read from the form dictionary: values typed into a form are not in the text
    layer."""

    name: str
    value: str
    kind: FieldKind
    page: int
    box: Box | None = None


class OcrQuality(_Model):
    mean: float
    #: Share of the OCR'd words with a confidence below `LOW_CONFIDENCE`.
    low_share: float
    words: int


class Page(_Model):
    number: int
    #: In points for a PDF, pixels for an image file, none for formats without pages.
    width: float | None = None
    height: float | None = None
    source: PageSource
    #: Share of the page covered by pictures, recorded so the mixed-page threshold can be checked on real files.
    image_share: float = 0.0
    #: The page's text in reading order, one line per line read.
    text: str = ""
    blocks: list[Block] = Field(default_factory=list[Block])
    words: list[Word] = Field(default_factory=list[Word])
    form_fields: list[FormField] = Field(default_factory=list[FormField])
    ocr: OcrQuality | None = None
    #: The clockwise turn, in degrees, that shows the page upright as drawn, from OCR's orientation check; none when OCR
    #: did not read the whole page. A page image sent to a model is turned by it, so the page is checked once.
    turn: int | None = None
    #: The Markdown an extraction kept for the page. An answer carries it beside the reading, so it is accepted here and
    #: never written with the page: a stored reading holds only what the reader read.
    markdown: str | None = Field(default=None, exclude=True)
    unread_reason: str | None = None
    unread_code: UnreadCode | None = None
    warnings: list[str] = Field(default_factory=list[str])
    duration_ms: int = 0

    @model_validator(mode="after")
    def _code(self) -> Page:
        # Set here so that a reading stored without a code gets it too. A copy that changes the reason keeps the code.
        if self.source == "none" and self.unread_reason == NOTHING_FOUND:
            self.unread_code = NO_WORDS
        return self


class FileFacts(_Model):
    """What is known about a file before its pages are read."""

    filename: str
    mime_type: str
    size_bytes: int
    page_count: int
    title: str | None = None
    author: str | None = None
    created: str | None = None
    modified: str | None = None
    #: False for formats with no pages (DOCX, HTML, spreadsheets, text): all their content is stored as page 1, but a
    #: citation must not name a page.
    paged: bool = True
    #: Characters a parser dropped as page furniture.
    removed_chars: int = 0
    #: Blocks of a file drawn as pages that were found on no page (`Block.unplaced`).
    unplaced_blocks: int = 0
    warnings: list[str] = Field(default_factory=list[str])

    @model_validator(mode="after")
    def unpaged_without_pages(self) -> FileFacts:
        """A reading that counts no pages and says nothing of paging has none to cite."""
        if "paged" not in self.model_fields_set and not self.page_count:
            self.paged = False
        return self


class UnreadPage(_Model):
    page: int
    reason: str


class Reading(_Model):
    reader_version: str = READER_VERSION
    settings: ReadingSettings
    facts: FileFacts
    pages: list[Page]
    duration_ms: int = 0

    @property
    def ocr_pages(self) -> list[int]:
        return [p.number for p in self.pages if p.source in ("ocr", "mixed")]

    @property
    def unread(self) -> list[UnreadPage]:
        return [UnreadPage(page=p.number, reason=p.unread_reason or "") for p in self.pages if p.source == "none"]

    @property
    def form_fields(self) -> list[FormField]:
        return [f for p in self.pages for f in p.form_fields]


def page_text(blocks: list[Block]) -> str:
    """A page's text in reading order. A two-cell table row (a label and its value) puts each cell on its own line,
    because joined on one line a model copied the whole row into the value; a wider row is a record and stays on one
    line so its values stay together."""
    out: list[str] = []
    for block in blocks:
        if block.kind == "table":
            for row in sorted({c.row for c in block.cells}):
                texts = [c.text for c in sorted(block.cells, key=lambda c: c.col) if c.row == row and c.text]
                if len(texts) == 2:
                    out.extend(texts)
                elif texts:
                    out.append(" | ".join(texts))
        elif block.lines:
            out.extend(line.text for line in block.lines)
        elif block.text:
            out.append(block.text)
    return "\n".join(out)


ReadingErrorCode = Literal[
    "unsupported_format",
    "legacy_format",
    "too_large",
    "too_many_pages",
    "ocr_unavailable",
    "unreadable_file",
    "locked_file",
    "too_slow",
]


class ReadingError(ValueError):
    """A file that cannot be read at all, with a code the caller records as the reason. A page that cannot be read is
    not an error: it is listed with `source="none"` and its `unread_reason`."""

    def __init__(self, code: ReadingErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ReadingErrorCode = code
