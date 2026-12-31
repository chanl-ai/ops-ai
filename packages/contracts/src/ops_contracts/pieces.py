# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The pieces a written item (a document, a deck or a sheet) is made of, and the operations that edit one. A piece says
what it is in `kind`, an operation in `op`. The server gives every piece and element its `id`; one sent on a new piece
is not used. Text is kept exactly as given: it may hold Markdown's bold, italic and link marks, and whoever draws it
makes it safe."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, ClassVar, Literal, Self, get_args

from pydantic import (
    AfterValidator,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    TypeAdapter,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel

from ops_contracts.field_values import DATE_ORDERS, FIELD_TYPES
from ops_contracts.wire import ReplyShape, WireModel

ItemKind = Literal["document", "deck", "sheet"]
# The files a document can be turned into.
ExportFormat = Literal["docx", "pdf", "xlsx", "pptx"]
# The anchor that puts a piece first.
START = "start"

_NUMBER = StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)]
CellRef = Annotated[str, Field(pattern=r"^[A-Z]{1,3}[1-9][0-9]{0,6}$")]

# A quoted string (dropped before a formula is judged) or a quoted sheet name (kept).
_QUOTED = re.compile(r'"(?:[^"]|"")*"|(\'(?:[^\']|\'\')*\')')
# Functions that fetch from a network, open a link or run a program.
_REACHING = re.compile(
    r"(?<![A-Za-z0-9_.])(?:_xl[a-z]+\.)*"
    r"(WEBSERVICE|FILTERXML|IMPORTDATA|IMPORTXML|IMPORTHTML|IMPORTFEED|IMPORTRANGE|IMAGE|HYPERLINK|STOCKHISTORY"
    r"|RTD|DDE|CALL|REGISTER(?:\.ID)?|EXEC|CUBE[A-Z]*)\s*\(",
    re.IGNORECASE,
)
# Another file: "[Book.xlsx]Sheet1", a DDE "app|topic", a URL or a network path.
_ELSEWHERE = re.compile(r"\[|\||://|\\\\")


def _formula(value: object) -> object:
    """A cell value, refused when it is a formula that reaches the network or another file."""
    if isinstance(value, str) and value.startswith("="):
        bare = _QUOTED.sub(lambda m: m[1] or '""', value)
        if found := _REACHING.search(bare):
            raise ValueError(f"the formula uses {found[1].upper()}, which reaches outside this item")
        if _ELSEWHERE.search(bare):
            raise ValueError("the formula refers to another file or a network address; use this item's sheets only")
    return value


Cell = StrictStr | StrictBool | _NUMBER


_FILE_ID = r"^[A-Za-z0-9_-]{1,64}$"
_ONE_LINE = r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$"
Align = Literal["left", "center", "right"]


class Origin(ReplyShape):
    """Where a copied piece came from. The server sets it."""

    document_id: str
    piece_id: str
    version: int
    changed_since: bool


# A slide's layout, and a place in one.
_LAYOUT_NAME = r"^[a-z][A-Za-z0-9-]{0,63}$"
NOTES_MAX = 2000


def _unsaid(value: object) -> bool:
    return value is None


class _Piece(ReplyShape):
    id: str | None = None
    # Only a part that stands in a column has these: the columns part, and which of its columns from the left.
    parent: str | None = Field(default=None, exclude_if=_unsaid)
    column: int | None = Field(default=None, ge=0, le=2, exclude_if=_unsaid)
    # Only a part on a slide has this: which place of the slide's layout it stands in.
    slot: str | None = Field(default=None, pattern=_LAYOUT_NAME, exclude_if=_unsaid)
    # Words in the piece the person still has to confirm.
    to_confirm: list[str] | None = None
    origin: Origin | None = None


# Look settings, one set of keys per kind.
class HeadingAttrs(ReplyShape):
    align: Align | None = None


class TextAttrs(ReplyShape):
    style: Literal["quote", "callout"] | None = None
    align: Align | None = None


class ListAttrs(ReplyShape):
    # How far in each item sits, one number per item.
    levels: list[Annotated[int, Field(ge=0, le=5)]] | None = None


class TableAttrs(ReplyShape):
    # Percent of the table's width, one per column.
    column_widths: list[Annotated[int, Field(ge=1, le=100)]] | None = None
    align: list[Align] | None = None
    total_row: bool | None = None


class ImageAttrs(ReplyShape):
    # Percent of the text's width.
    width: int | None = Field(default=None, ge=10, le=100)
    align: Align | None = None
    caption: str | None = Field(default=None, max_length=300)


class Heading(_Piece):
    kind: Literal["heading"]
    level: int = Field(ge=1, le=6)
    text: str
    attrs: HeadingAttrs | None = None


class Text(_Piece):
    kind: Literal["text"]
    text: str
    attrs: TextAttrs | None = None


class Bullets(_Piece):
    kind: Literal["list"]
    ordered: bool
    items: list[str]
    attrs: ListAttrs | None = None


class Table(_Piece):
    kind: Literal["table"]
    columns: list[str] = Field(min_length=1)
    rows: list[list[str]]
    attrs: TableAttrs | None = None
    # The line above the table and the one below it.
    title: str | None = Field(default=None, max_length=200)
    source_note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _whole_rows(self) -> Table:
        for n, row in enumerate(self.rows, 1):
            if len(row) != len(self.columns):
                raise ValueError(f"row {n} has {len(row)} cells and the table has {len(self.columns)} columns")
        return self


class Series(ReplyShape):
    name: str
    values: list[_NUMBER]


class ChartTarget(ReplyShape):
    value: _NUMBER
    label: str = Field(default="", max_length=80)


class ChartAttrs(ReplyShape):
    # Which values are written on the chart: all of them, or the first and the last.
    labels: StrictBool | Literal["ends"] | None = None
    # Percent of the chart's width.
    height: int | None = Field(default=None, ge=10, le=100)


class Chart(_Piece):
    kind: Literal["chart"]
    type: Literal["bar", "line", "pie"]
    categories: list[str]
    series: list[Series] = Field(min_length=1)
    # The lines above the chart and the one below it.
    title: str | None = Field(default=None, max_length=200)
    unit: str | None = Field(default=None, max_length=80)
    source_note: str | None = Field(default=None, max_length=300)
    # A value the others are read against, drawn as a dashed line.
    target: ChartTarget | None = None
    attrs: ChartAttrs | None = None

    @model_validator(mode="after")
    def _a_value_each(self) -> Chart:
        for s in self.series:
            if len(s.values) != len(self.categories):
                raise ValueError(
                    f'series "{s.name}" has {len(s.values)} values and the chart has {len(self.categories)} categories'
                )
        return self


class Image(_Piece):
    kind: Literal["image"]
    # A picture kept in Files, never a web address.
    file_id: str = Field(pattern=_FILE_ID)
    alt: str
    attrs: ImageAttrs | None = None


_Pair = Annotated[list[str], Field(min_length=2, max_length=2)]
# A name in braces is filled when the page is drawn, so its own length says nothing about the page.
_ONE_NAME = re.compile(r"\{[^{}\s]{1,40}\}")


def _short(what: str, text: str, limit: int, lines: int = 1) -> None:
    held = text.split("\n")
    if len(held) > lines or not all(re.fullmatch(_ONE_LINE, line) for line in held):
        raise ValueError(f"{what} is at most {lines} line{'s' if lines > 1 else ''}")
    if len(text) > limit and not _ONE_NAME.fullmatch(text):
        raise ValueError(f"{what} is at most {limit} characters")


class Cover(_Piece):
    """A document's first page, of its own: the first part, and the only one of its kind."""

    kind: Literal["cover"]
    title: str = Field(min_length=1, max_length=80, pattern=_ONE_LINE)
    label: str | None = Field(default=None, max_length=40, pattern=_ONE_LINE)
    subtitle: str | None = Field(default=None, max_length=120, pattern=_ONE_LINE)
    picture_file_id: str | None = Field(default=None, pattern=_FILE_ID)
    logo_file_id: str | None = Field(default=None, pattern=_FILE_ID)

    # Value then label.
    figures: list[_Pair] | None = Field(default=None, max_length=4)
    # Label then value.
    facts: list[_Pair] | None = Field(default=None, max_length=4)

    @model_validator(mode="after")
    def _within_the_page(self) -> Cover:
        for value, label in self.figures or []:
            _short("a figure's value", value, 12)
            _short("a figure's label", label, 30)
        for label, value in self.facts or []:
            _short("a fact's label", label, 30)
            _short("a fact's value", value, 80, lines=2)
        return self

    def pictures(self) -> list[str]:
        return [file_id for file_id in (self.picture_file_id, self.logo_file_id) if file_id]


class PageBreak(_Piece):
    kind: Literal["pageBreak"]


class Shape(_Piece):
    kind: Literal["shape"]
    shape: Literal["rectangle", "ellipse", "arrow", "line"]
    text: str = ""


# A new tile, row or party is saved before anything is typed in it, so its words may be empty.
class Figure(ReplyShape):
    value: str = Field(max_length=40)
    label: str = Field(max_length=80)
    note: str = Field(default="", max_length=200)


class Figures(_Piece):
    """Key figures side by side."""

    kind: Literal["figures"]
    items: list[Figure] = Field(min_length=2, max_length=4)


_FactRow = Annotated[list[Annotated[str, Field(max_length=1000)]], Field(min_length=2, max_length=2)]


class Facts(_Piece):
    """Label and value rows with no heading row."""

    kind: Literal["facts"]
    rows: list[_FactRow] = Field(min_length=1, max_length=50)


class Party(ReplyShape):
    for_: str = Field(alias="for", max_length=200)
    name: str = Field(max_length=200)
    role: str = Field(max_length=200)


class Signature(_Piece):
    """A place to sign and date for each party."""

    kind: Literal["signature"]
    parties: list[Party] = Field(min_length=1, max_length=4)


Element = Annotated[
    Heading | Text | Bullets | Table | Chart | Image | Shape | Figures | Facts, Field(discriminator="kind")
]


class Slide(_Piece):
    kind: Literal["slide"]
    layout: str = Field(pattern=_LAYOUT_NAME)
    elements: list[Element]
    # What the speaker says, shown to nobody else.
    notes: str | None = Field(default=None, max_length=NOTES_MAX, exclude_if=_unsaid)


# What may stand in a column, how many of them, and how narrow a column may be as a percent.
COLUMN_KINDS = frozenset({"heading", "text", "list", "chart", "image"})
COLUMN_PARTS_MAX, COLUMN_MIN_WIDTH = 10, 20
ColumnPart = Annotated[Heading | Text | Bullets | Chart | Image, Field(discriminator="kind")]


class ColumnsAttrs(ReplyShape):
    # Percent of the text's width, one per column.
    widths: list[Annotated[int, Field(ge=COLUMN_MIN_WIDTH)]] = Field(min_length=2, max_length=3)

    @field_validator("widths")
    @classmethod
    def _whole_page(cls, widths: list[int]) -> list[int]:
        if sum(widths) != 100:
            raise ValueError(f"the widths add to {sum(widths)} and must add to 100")
        return widths


class Columns(_Piece):
    """Two or three columns side by side. What stands in them is read as parts of the item, each naming this one as
    its `parent` and its `column`; `parts`, one list a column, is how they are sent when the columns are made."""

    kind: Literal["columns"]
    attrs: ColumnsAttrs | None = None
    parts: list[Annotated[list[ColumnPart], Field(max_length=COLUMN_PARTS_MAX)]] | None = Field(
        default=None, min_length=2, max_length=3, exclude_if=_unsaid
    )

    @model_validator(mode="after")
    def _a_count(self) -> Self:
        if self.attrs is None and self.parts is None:
            raise ValueError("columns are given as parts, one list a column, or as attrs.widths")
        if self.attrs is not None and self.parts is not None and len(self.attrs.widths) != len(self.parts):
            raise ValueError("attrs.widths has one width for each list of parts")
        return self


def _formulas[C: Mapping[str, Cell | None]](cells: C) -> C:
    for ref, value in cells.items():
        try:
            _formula(value)
        except ValueError as e:
            raise ValueError(f"cell {ref}: {e}") from None
    return cells


class Sheet(_Piece):
    kind: Literal["sheet"]
    # A name a formula can refer to, as the spreadsheet programs take it.
    name: str = Field(min_length=1, max_length=31, pattern=r"^[^\[\]:*?/\\\x00-\x1f]+$")
    cells: dict[CellRef, Cell]
    # A number format code per cell, such as "0.00".
    formats: dict[CellRef, Annotated[str, Field(max_length=64)]] | None = None
    charts: list[Chart] | None = None

    @field_validator("cells")
    @classmethod
    def _inside(cls, cells: dict[str, Cell]) -> dict[str, Cell]:
        return _formulas(cells)


Piece = Annotated[
    Heading
    | Text
    | Bullets
    | Table
    | Chart
    | Image
    | Cover
    | PageBreak
    | Figures
    | Facts
    | Signature
    | Columns
    | Shape
    | Slide
    | Sheet,
    Field(discriminator="kind"),
]

PageSize = Literal["A4", "Letter", "Legal"]
Orientation = Literal["portrait", "landscape"]
# Millimetres, and characters of a running line.
MARGIN_MIN, MARGIN_MAX, MARGIN_DEFAULT = 5, 50, 20
RUNNING_TEXT_MAX = 200

_Margin = Annotated[int, Field(ge=MARGIN_MIN, le=MARGIN_MAX)]


class Margins(ReplyShape):
    top: _Margin = MARGIN_DEFAULT
    right: _Margin = MARGIN_DEFAULT
    bottom: _Margin = MARGIN_DEFAULT
    left: _Margin = MARGIN_DEFAULT


# What the running head or foot may hold on one side, and how wide its picture is printed.
ZONE_LINES_MAX, LINE_RUNS_MAX = 3, 10
ZONE_PICTURE_MIN_MM, ZONE_PICTURE_MAX_MM = 5, 80
# A value Word or the server fills in: `date` is the day the version was saved.
ZoneField = Literal["pageNumber", "pageCount", "date", "title", "version"]


class ZoneText(ReplyShape):
    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=RUNNING_TEXT_MAX)
    bold: bool = False
    italic: bool = False


class ZoneValue(ReplyShape):
    kind: Literal["field"]
    field: ZoneField


class ZonePicture(ReplyShape):
    kind: Literal["image"]
    # A picture kept in Files, never a web address.
    file_id: str = Field(pattern=_FILE_ID)
    width_mm: float = Field(ge=ZONE_PICTURE_MIN_MM, le=ZONE_PICTURE_MAX_MM, allow_inf_nan=False)
    alt: str = Field(min_length=1, max_length=RUNNING_TEXT_MAX)


ZoneRun = Annotated[ZoneText | ZoneValue | ZonePicture, Field(discriminator="kind")]
_ZoneLines = Annotated[
    list[Annotated[list[ZoneRun], Field(max_length=LINE_RUNS_MAX)]], Field(max_length=ZONE_LINES_MAX)
]


class Zone(ReplyShape):
    """One running head or foot: the lines on its left, in its middle and on its right."""

    left: _ZoneLines = Field(default_factory=list[list[ZoneRun]])
    center: _ZoneLines = Field(default_factory=list[list[ZoneRun]])
    right: _ZoneLines = Field(default_factory=list[list[ZoneRun]])

    @model_validator(mode="after")
    def _one_picture(self) -> Self:
        if len(self.pictures()) > 1:
            raise ValueError("a header or footer holds one picture")
        return self

    def pictures(self) -> list[str]:
        sides = (*self.left, *self.center, *self.right)
        return [run.file_id for line in sides for run in line if isinstance(run, ZonePicture)]


class PageSettings(ReplyShape):
    """A document's paper, margins and running lines."""

    size: PageSize = "A4"
    orientation: Orientation = "portrait"
    margins: Margins = Field(default_factory=Margins)
    header: Zone = Field(default_factory=Zone)
    footer: Zone = Field(default_factory=Zone)
    # The first page's own, while `different_first_page` is on. Typed ones are kept while it is off.
    first_header: Zone | None = None
    first_footer: Zone | None = None
    different_first_page: bool = False


# The kinds an item holds in its own list, by the item's kind, and the kinds a slide holds.
TOP_KINDS: dict[ItemKind, frozenset[str]] = {
    "document": frozenset(
        {"heading", "text", "list", "table", "chart", "image", "cover", "pageBreak", "figures", "facts", "signature"}
        | {"columns"}
    ),
    "deck": frozenset({"slide"}),
    "sheet": frozenset({"sheet"}),
}
SLIDE_KINDS = frozenset({"heading", "text", "list", "table", "chart", "image", "shape", "figures", "facts"})


class Insert(WireModel):
    """A new piece after `after`: `start`, a piece, or an element on a slide (the new one joins that slide). After a
    part in a column it joins that column; with `start`, `parent` and `column` put it first in a column.

    `ref` is a name of the caller's for the columns this inserts, which a later operation of the same save gives as
    its `parent`: the block and the parts moved into it are saved together. It is not kept."""

    op: Literal["insert"]
    after: str
    piece: Piece
    parent: str | None = None
    column: int | None = Field(default=None, ge=0, le=2)
    # No underscore, so it is never taken for a part's id.
    ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,32}$")


class Replace(WireModel):
    """The piece or element `id` as `piece`; it keeps its id."""

    op: Literal["replace"]
    id: str
    piece: Piece


class Delete(WireModel):
    op: Literal["delete"]
    id: str


class Move(WireModel):
    op: Literal["move"]
    id: str
    after: str
    parent: str | None = None
    column: int | None = Field(default=None, ge=0, le=2)


class ReplaceText(WireModel):
    """In a piece that holds text, the one place `find` stands becomes `with`."""

    op: Literal["replaceText"]
    id: str
    find: str = Field(min_length=1)
    with_: str = Field(alias="with")


class SetCells(WireModel):
    """Cells of the sheet `id`; null empties a cell, and cells not named stay."""

    op: Literal["setCells"]
    id: str
    cells: dict[CellRef, Cell | None] = Field(min_length=1)

    @field_validator("cells")
    @classmethod
    def _inside(cls, cells: dict[str, Cell | None]) -> dict[str, Cell | None]:
        return _formulas(cells)


class SetAttrs(WireModel):
    """Changes a piece's look settings, what is left to confirm, or a slide's layout or notes, and nothing else. A key
    of `attrs` given as null is cleared, and a key not named stays. Empty `notes` take a slide's notes away."""

    op: Literal["set"]
    id: str
    attrs: dict[str, JsonValue] | None = None
    to_confirm: list[str] | None = None
    layout: str | None = Field(default=None, pattern=_LAYOUT_NAME)
    notes: str | None = Field(default=None, max_length=NOTES_MAX)


class SetTitle(WireModel):
    """A new title, held to the rule a title is created under: one line of 1 to 200 characters."""

    op: Literal["setTitle"]
    title: str = Field(min_length=1, max_length=200)


class _Change(WireModel):
    """Settings to change: a field not sent stays as it is, and null is refused except where it clears."""

    _clears: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _no_empty_values(self) -> Self:
        for name in self.model_fields_set - self._clears:
            if getattr(self, name) is None:
                raise ValueError(f"{to_camel(name)}: leave it out to keep it as it is")
        return self

    @model_serializer(mode="wrap")
    def _only_sent(self, handler: SerializerFunctionWrapHandler) -> dict[str, JsonValue]:
        fields = type(self).model_fields
        unsent = {name for name in fields if name not in self.model_fields_set}
        unsent |= {to_camel(name) for name in unsent}
        return {key: value for key, value in handler(self).items() if key not in unsent}

    def wire(self) -> dict[str, JsonValue]:
        """The fields sent, a null that clears among them."""
        return self.model_dump(mode="json", by_alias=True)


class MarginsChange(_Change):
    top: _Margin | None = None
    right: _Margin | None = None
    bottom: _Margin | None = None
    left: _Margin | None = None


class PageChange(_Change):
    """A zone sent replaces that zone whole, and an empty one clears it."""

    _clears: ClassVar[frozenset[str]] = frozenset({"first_header", "first_footer"})

    size: PageSize | None = None
    orientation: Orientation | None = None
    margins: MarginsChange | None = None
    header: Zone | None = None
    footer: Zone | None = None
    first_header: Zone | None = None
    first_footer: Zone | None = None
    different_first_page: bool | None = None


# A fact is a named value of the item, which its text shows as `{name}`.
FACT_NAME = r"[a-z][A-Za-z0-9_]{0,39}"
FACT_VALUE_MAX, FACT_LABEL_MAX, FACT_HINT_MAX = 500, 80, 200
FACT_OPTIONS_MAX, FACTS_MAX = 50, 50
# One line with no control characters, which a header, a file and the screen can all hold.
_FactType = Annotated[str, Field(pattern=f"^({'|'.join(FIELD_TYPES)})$")]
_DateOrder = Annotated[str, Field(pattern=f"^({'|'.join(DATE_ORDERS)})$")]
_Label = Annotated[str, Field(min_length=1, max_length=FACT_LABEL_MAX, pattern=_ONE_LINE)]


class Fact(ReplyShape):
    """A fact as an item keeps it, under its name."""

    value: str = ""
    label: str | None = None
    type: str = "text"
    required: bool = False
    hint: str | None = None
    options: list[str] | None = None
    date_order: str | None = None


class SetField(_Change):
    """Sets a fact. Only the keys sent change; `value` given as null removes the fact, and an empty one keeps it with
    no value."""

    _clears: ClassVar[frozenset[str]] = frozenset({"value"})

    op: Literal["setField"]
    name: str = Field(pattern=f"^{FACT_NAME}$")
    value: str | None = Field(default=None, max_length=FACT_VALUE_MAX, pattern=_ONE_LINE)
    label: _Label | None = None
    type: _FactType | None = None
    required: bool | None = None
    hint: str | None = Field(default=None, max_length=FACT_HINT_MAX, pattern=_ONE_LINE)
    options: list[_Label] | None = Field(default=None, max_length=FACT_OPTIONS_MAX)
    date_order: _DateOrder | None = None

    @field_validator("name")
    @classmethod
    def _not_filled_already(cls, name: str) -> str:
        if name in get_args(ZoneField):
            raise ValueError(f"a header or footer fills {name} itself; use another name")
        return name


# What a document's look may be set to: faces the screen, Word and the converter all have, a few sizes, and colours as
# six hex digits. No other style is taken.
ThemeFont = Literal["Calibri", "Cambria", "Arial", "Georgia", "Times New Roman"]
ThemeSize = Literal[9, 10, 11, 12]
THEME_CHART_MAX = 6
_Hex = Annotated[str, Field(pattern=r"^[0-9A-Fa-f]{6}$"), AfterValidator(str.upper)]


class ThemeColors(ReplyShape):
    brand: str
    accent: str
    text: str
    # Worked out from brand and text.
    muted: str
    line: str
    tint: str
    on_brand: str


class ThemeLook(ReplyShape):
    """An item's look, whole: what was set, and the default for what was not."""

    heading_font: str
    text_font: str
    text_size: int
    colors: ThemeColors
    # A chart's series colours, in order.
    chart: list[str]


class ThemeColorsChange(_Change):
    brand: _Hex | None = None
    accent: _Hex | None = None
    text: _Hex | None = None


class ThemeChange(_Change):
    """Settings of the look to change; one not sent stays."""

    heading_font: ThemeFont | None = None
    text_font: ThemeFont | None = None
    text_size: ThemeSize | None = None
    colors: ThemeColorsChange | None = None
    chart: list[_Hex] | None = Field(default=None, min_length=1, max_length=THEME_CHART_MAX)


class SetTheme(WireModel):
    """Changes the look's settings sent and no others; `theme` given as null takes the item's look away."""

    op: Literal["setTheme"]
    theme: ThemeChange | None

    def wire(self) -> dict[str, JsonValue]:
        return {"op": self.op, "theme": None if self.theme is None else self.theme.wire()}


class SetPage(WireModel):
    """Changes the page settings sent and no others."""

    op: Literal["setPage"]
    page: PageChange

    def wire(self) -> dict[str, JsonValue]:
        return {"op": self.op, "page": self.page.wire()}


Operation = Annotated[
    Insert | Replace | Delete | Move | ReplaceText | SetCells | SetAttrs | SetTitle | SetPage | SetField | SetTheme,
    Field(discriminator="op"),
]


class TitlePart(ReplyShape):
    """The title, as a reply lists it among the parts that were written. Its id is reserved."""

    id: Literal["title"]
    kind: Literal["title"]
    title: str


class PagePart(ReplyShape):
    """The page settings, as a reply lists them among the parts that were written. Its id is reserved."""

    id: Literal["page"]
    kind: Literal["page"]
    page: PageSettings


class ThemePart(ReplyShape):
    """The look, as a reply lists it among the parts that were written. Its id is reserved."""

    id: Literal["theme"]
    kind: Literal["theme"]
    theme: ThemeLook


class FieldPart(ReplyShape):
    """A fact, as a reply lists it among the parts that were written. Its id is `field.<name>`."""

    id: str
    kind: Literal["field"]
    value: str
    label: str
    type: str


# What a reply about changes holds: pieces, and the title, page settings or facts when they were written.
Part = Annotated[
    Heading
    | Text
    | Bullets
    | Table
    | Chart
    | Image
    | Cover
    | PageBreak
    | Figures
    | Facts
    | Signature
    | Columns
    | Shape
    | Slide
    | Sheet
    | TitlePart
    | ThemePart
    | PagePart
    | FieldPart,
    Field(discriminator="kind"),
]

PIECE: TypeAdapter[Piece] = TypeAdapter(Piece)
PIECES: TypeAdapter[list[Piece]] = TypeAdapter(list[Piece])
OPERATION: TypeAdapter[Operation] = TypeAdapter(Operation)
