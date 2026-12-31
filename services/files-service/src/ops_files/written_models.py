# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What /v1/files/written takes and answers. The pieces and edit operations themselves are ops_contracts.pieces."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal, cast

from pydantic import BaseModel, BeforeValidator, Field, JsonValue, field_validator, model_validator

from ops_contracts.pieces import (
    ExportFormat,
    ItemKind,
    Orientation,
    PageSettings,
    PageSize,
    Part,
    Piece,
    ThemeLook,
    Zone,
)
from ops_document_model.places import ToFill
from ops_document_model.templates import TypedValue
from ops_files.models import MAX_NUMBER, NO_CONTROL, RecordId, Reply, ScanStatus
from ops_service_kit.http import ErrorBody, ErrorEnvelope, In, ListResult, Out
from ops_service_kit.listing import ListParams
from ops_service_kit.names import Name, clean_name

# The most items one chat call reads, and the most text it fills in.
CONTEXT_ITEMS = 20
CONTEXT_BUDGET = 100_000
# The most parts one item holds, and so the most one create or one edit sends: a paste is saved and undone as one.
MAX_PARTS = 5000

PieceIds = Annotated[list[RecordId], Field(min_length=1, max_length=200)]
Revision = Annotated[int, Field(ge=1, le=MAX_NUMBER)]


def _without_nul(sent: object) -> object:
    """Pasted text with its NUL characters taken out. No database, file or page can show one, and the databases do
    not treat it alike."""
    if isinstance(sent, str):
        return sent.replace("\x00", "")
    if isinstance(sent, list):
        return [_without_nul(x) for x in cast("list[object]", sent)]
    if isinstance(sent, dict):
        return {_without_nul(k): _without_nul(v) for k, v in cast("dict[object, object]", sent).items()}
    return sent


def without_nul(params: ListParams) -> ListParams:
    """What a list is asked for, as a database takes it."""
    return params.model_copy(update={x: _without_nul(getattr(params, x)) for x in ("search", "ids")})


class Allowed(Reply):
    """Whether the reader may do one thing with an item, and why not."""

    ok: bool
    code: str | None = None
    reason: str | None = None


class ListCan(Reply):
    create: Allowed


class _Source(BaseModel):
    """Where one fact came from: an app's record, a knowledge item or a file."""

    id: str = Field(min_length=1, max_length=64, pattern=NO_CONTROL)
    kind: Literal["app", "knowledge", "file"]
    label: str | None = Field(default=None, max_length=300)
    quote: str | None = Field(default=None, max_length=2000)
    page: int | None = Field(default=None, ge=1)
    section: str | None = Field(default=None, max_length=300)
    file_id: str | None = Field(default=None, max_length=64, pattern=NO_CONTROL)
    item_id: str | None = Field(default=None, max_length=128, pattern=NO_CONTROL)
    version: int | None = Field(default=None, ge=1)
    app: str | None = Field(default=None, max_length=120, pattern=NO_CONTROL)
    tool: str | None = Field(default=None, max_length=120, pattern=NO_CONTROL)
    record_id: str | None = Field(default=None, max_length=200, pattern=NO_CONTROL)
    call_key: str | None = Field(default=None, max_length=200, pattern=NO_CONTROL)
    signed_in_as: str | None = Field(default=None, max_length=320, pattern=NO_CONTROL)
    read_at: datetime | None = None

    @field_validator("label", "quote", "section", mode="before")
    @classmethod
    def _words(cls, sent: object) -> object:
        return _without_nul(sent)


class WrittenSourceIn(_Source, In):
    @model_validator(mode="after")
    def _names_its_record(self) -> WrittenSourceIn:
        if self.kind == "file" and not self.file_id:
            raise ValueError("a file source names its fileId")
        return self


class WrittenSource(_Source, Out):
    # The pieces this source was given for; none when the call that gave it wrote none.
    pieces: list[str] = Field(default_factory=list[str])
    # Why the reader cannot open the source, when they cannot.
    unavailable: str | None = None


# A piece or an operation as sent: checked against ops_contracts.pieces by the use case, so a bad one is 422 naming it.
RawJson = dict[str, JsonValue]


class WrittenIn(In):
    """A new item. `pieces` are read as ops_contracts.pieces says, each with its `kind`."""

    kind: ItemKind
    title: Name
    pieces: list[RawJson] = Field(default_factory=list[RawJson], max_length=MAX_PARTS)
    sources: list[WrittenSourceIn] = Field(default_factory=list[WrittenSourceIn], max_length=100)
    thread_id: RecordId | None = None
    # The turn that writes: every write naming it shows people one version. Left out, a person is making it.
    turn_id: RecordId | None = None
    run_id: RecordId | None = None
    type_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=NO_CONTROL)
    type_version: int | None = Field(default=None, ge=1, le=MAX_NUMBER)
    # The page, the look and the facts the item starts with: setPage, setTheme and setField only. Left out of the
    # request's hash when not sent, so a create repeated across a release still matches its Idempotency-Key.
    ops: list[RawJson] | None = Field(default=None, max_length=60, exclude_if=lambda x: x is None)
    # The caller's document a deck starts from: its facts and look are copied, and without `pieces` its slides are
    # made from the document too.
    fields_from: RecordId | None = Field(default=None, exclude_if=lambda x: x is None)

    @field_validator("pieces", "ops", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        return _without_nul(sent)


def _name_or_none(sent: object) -> object:
    return "" if sent == "" else clean_name(sent)


# Empty for a brand with no name; any other name is held to the rules of `Name`.
BrandName = Annotated[str, BeforeValidator(_name_or_none), Field(max_length=200)]


class BrandSave(In):
    """A team's brand, whole, over the version last read. A setting left out is the standard look's."""

    base_version: Revision | None
    name: BrandName = ""
    colors: RawJson = Field(default_factory=dict[str, JsonValue])
    chart: list[str] | None = None
    heading_font: str | None = None
    text_font: str | None = None
    text_size: int | None = None
    logo_file_id: str | None = None
    logo_on_brand_file_id: str | None = None
    header: RawJson | None = None
    footer: RawJson | None = None

    @field_validator("header", "footer", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        return _without_nul(sent)


class BrandCan(Reply):
    edit: bool


class BrandColorsOut(Reply):
    brand: str
    accent: str
    text: str


class BrandOut(Out):
    """The team's brand. `version` is null while none is saved, and then it is the standard look, with no `savedBy`
    and no `savedAt`."""

    version: int | None
    name: str
    colors: BrandColorsOut
    chart: list[str]
    heading_font: str
    text_font: str
    text_size: int
    logo_file_id: str | None
    logo_on_brand_file_id: str | None
    header: Zone | None
    footer: Zone | None
    saved_by: str | None = Field(default=None, exclude_if=lambda x: x is None)
    saved_at: datetime | None = Field(default=None, exclude_if=lambda x: x is None)
    can: BrandCan


class TemplateCan(Reply):
    edit: Allowed
    delete: Allowed


class TemplateSummary(Reply):
    """One row of the templates a team has. `preview`, `fieldLabels` and `theme` draw its small first page."""

    id: str
    version: int
    kind: ItemKind
    name: str
    description: str
    preview: list[Piece]
    field_labels: dict[str, str]
    theme: ThemeLook | None
    updated_at: datetime
    can: TemplateCan


class TemplateList(ListResult[TemplateSummary]):
    can: ListCan


class TemplateNeed(Reply):
    """A fact a document made from the template asks for."""

    name: str
    label: str
    type: str
    required: bool
    hint: str | None
    options: list[str] | None = None
    date_order: str | None = None


class TemplateOption(Reply):
    """A passage that may be left out; `on` says whether it is kept when nothing is chosen."""

    id: str
    label: str
    hint: str | None
    on: bool


class TemplateOne(Reply):
    """A template, to show before a document is made from it."""

    id: str
    version: int
    kind: ItemKind
    name: str
    description: str
    needs: list[TemplateNeed]
    options: list[TemplateOption]
    page: PageSettings
    theme: ThemeLook | None
    # The parts as a read of a document gives them, the note among them with the id `note`. A part of a passage that
    # may be left out also names it in `option`.
    pieces: list[RawJson]


class ComposeIn(In):
    """What was chosen for a new document. Every key may be left out."""

    # The version that was shown; refused when the template has moved on. Left out, the newest.
    version: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    title: Name | None = None
    fields: dict[str, str] = Field(default_factory=dict[str, str], max_length=50)
    # Every passage to keep; left out, each keeps what its `on` says.
    options: list[str] | None = Field(default=None, max_length=100)


class Composed(Reply):
    """The body to send to make the document. Nothing is saved."""

    kind: ItemKind
    title: str
    type_id: str
    type_version: int
    pieces: list[RawJson]
    ops: list[RawJson]


class TemplateWrite(In):
    """What a template says. `parts` are named pieces (`key`, `piece`), `needs` the facts a document asks for, and
    `options` the passages a person may leave out, each naming its parts by key."""

    kind: ItemKind
    name: Name
    description: str = Field(default="", max_length=1000)
    # One less than a document holds, for the note a document starts with.
    parts: list[RawJson] = Field(min_length=1, max_length=MAX_PARTS - 1)
    page: RawJson | None = None
    theme: RawJson | None = None
    needs: list[RawJson] = Field(default_factory=list[RawJson], max_length=50)
    options: list[RawJson] = Field(default_factory=list[RawJson], max_length=100)

    @field_validator("description", "parts", "page", "needs", "options", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        return _without_nul(sent)


class TemplateOver(In):
    """The template to write over, at the version last read."""

    id: str = Field(max_length=64, pattern=NO_CONTROL)
    base_version: int = Field(ge=0, le=MAX_NUMBER)


class SaveAsTemplate(In):
    """What a document is saved as a template under."""

    name: Name
    # Left out, a new template has none and one that is replaced keeps its own.
    description: str | None = Field(default=None, max_length=1000)
    # The team's template this one takes the place of; left out, it is a new one.
    replaces: TemplateOver | None = None
    # Saves it although values of its facts are still typed in it, which the first call names.
    confirm: bool = False

    @field_validator("description", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        return _without_nul(sent)


class TemplateReplace(TemplateWrite):
    """The whole template as it should read, over the version last read: `baseVersion`, or the `version` its source
    came with, so that a source is sent back with only its words changed."""

    id: str | None = Field(default=None, max_length=64)
    version: int | None = Field(default=None, ge=0, le=MAX_NUMBER)
    base_version: int | None = Field(default=None, ge=0, le=MAX_NUMBER)

    @model_validator(mode="after")
    def _over_one_version(self) -> TemplateReplace:
        if len({self.version, self.base_version} - {None}) != 1:
            raise ValueError("name the version last read, as baseVersion or as version")
        return self

    @property
    def over(self) -> int:
        return next(x for x in (self.base_version, self.version) if x is not None)


class TemplateChange(In):
    """A new name, a new description or both, over the version last read. What is left out stays."""

    base_version: int = Field(ge=0, le=MAX_NUMBER)
    name: Name | None = None
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("description", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        return _without_nul(sent)

    @model_validator(mode="after")
    def _changes_something(self) -> TemplateChange:
        if self.name is None and self.description is None:
            raise ValueError("send a name or a description")
        return self


class TemplateFile(TemplateWrite):
    """A template with its own id and version, as `GET /v1/files/written/templates/{id}/source` answers one."""

    id: str = Field(pattern=r"^tpl_[A-Za-z0-9_-]{1,60}$")
    version: int = Field(ge=1, le=MAX_NUMBER)


class TemplatesImport(In):
    templates: list[TemplateFile] = Field(min_length=1, max_length=100)


class TemplateSource(Reply):
    """A template as it is stored: what an import and a replace take, and without `id` and `version` what a create
    takes."""

    id: str
    version: int
    kind: ItemKind
    name: str
    description: str
    parts: list[RawJson]
    page: RawJson | None
    theme: RawJson | None
    needs: list[RawJson]
    options: list[RawJson]


class TemplateDeleted(Reply):
    id: str


class TemplatesImported(Reply):
    added: list[str]
    updated: list[str]
    kept: list[str]
    # Not added because the team has another template of that name.
    name_taken: list[str]


class WrittenEditIn(In):
    """Operations on an item, applied together or not at all."""

    # The revision the editor last read; a later write of the same pieces refuses the call.
    base_revision: Revision
    ops: list[RawJson] = Field(min_length=1, max_length=MAX_PARTS)
    # Left out, each piece keeps the sources it had; given, they become the sources of the pieces this call writes.
    sources: list[WrittenSourceIn] | None = Field(default=None, max_length=100)
    # An agent's chat reply, or a person's sitting of typing: each is one version, and an edit names one of the two, so
    # that the same edit sent again is told apart from a second one.
    turn_id: RecordId | None = None
    sitting_id: RecordId | None = None
    run_id: RecordId | None = None
    thread_id: RecordId | None = None
    # The limit of a reply about a chosen part: the save is refused when it goes outside. Either only narrows.
    only_pieces: PieceIds | None = None
    only_after: RecordId | None = None

    @field_validator("ops", mode="before")
    @classmethod
    def _text(cls, sent: object) -> object:
        # A new title is refused for such a character, as a title is when an item is made.
        if not isinstance(sent, list):
            return sent
        ops = cast("list[dict[str, object]]", sent)
        return [x if isinstance(cast(object, x), dict) and x.get("op") == "setTitle" else _without_nul(x) for x in ops]

    @model_validator(mode="after")
    def _one_writer(self) -> WrittenEditIn:
        if (self.turn_id is None) == (self.sitting_id is None):
            raise ValueError("name a turnId or a sittingId, one of the two")
        return self


class TurnAllowed(Allowed):
    """Whether a reply may be undone or redone."""

    # Set when only later replies are in the way, each still one that can be undone: the newest of them.
    later_turn_id: str | None = None


class WrittenCan(Reply):
    edit: Allowed
    ask: Allowed
    rename: Allowed
    restore: Allowed
    download: Allowed
    delete: Allowed
    save_as_template: Allowed


class Span(Reply):
    min: int
    max: int


class PageChoices(Reply):
    """The page settings that may be chosen."""

    sizes: list[PageSize]
    orientations: list[Orientation]
    margins: Span
    text_max: int
    defaults: PageSettings


class OutlineEntry(Reply):
    id: str
    kind: str
    level: int | None = None
    # The piece's first words.
    starts: str
    length: int


class FieldInfo(Reply):
    """What is known of one fact, or of a name the text uses that no fact has."""

    label: str
    type: str
    required: bool
    hint: str | None = None
    options: list[str] | None = None
    date_order: str | None = None
    # No value, though the text names it or it is required: a mark stands where it is named.
    missing: bool
    # A value its type cannot read, kept as typed.
    unread: bool


class WrittenItem(Reply):
    """An item at one revision. `revision` moves on every stored write; `version` is the number people see, one for
    all the writes of a turn or a sitting."""

    id: str
    kind: ItemKind
    title: str
    revision: int
    version: int
    thread_id: str | None = None
    latest_thread_id: str | None = None
    updated_at: datetime
    # When the retention rules remove it; null when they keep it.
    remove_after: date | None = None
    # How many days a deleted item can still be brought back.
    restore_days: int
    may_edit: bool
    can: WrittenCan
    page: PageSettings
    page_choices: PageChoices
    pieces: list[Piece]
    # The facts that have a value, by name: what stands where the text says `{name}`.
    fields: dict[str, str]
    # Every fact, and every name the text uses.
    field_info: dict[str, FieldInfo]
    # The item's look, whole, once any of it was set; null draws as the default.
    theme: ThemeLook | None = None
    # Given in place of the pieces when `outline` was asked for.
    outline: list[OutlineEntry] | None = None
    sources: list[WrittenSource]
    # Every empty fact, place to write, empty chart and the note, once each, in the order of the page.
    to_fill: ToFill


class WrittenSaved(Reply):
    """What a write answers."""

    revision: int
    version: int
    # When the revision answered was saved, as the changes answer says it.
    updated_at: datetime
    # The ids of the parts this call wrote or removed, in the order of its operations.
    changed: list[str]
    # The ids of the parts other saves wrote or removed after `baseRevision`.
    others: list[str]
    # Every piece's id, in order.
    ids: list[str]
    # The parts of `changed` and `others` still in the item, as they read now.
    pieces: list[Part]
    # What is left to fill in the item as it is now.
    to_fill: ToFill


class Leftover(Reply):
    """Words a change replaced that still stand in another item of the chat."""

    document_id: str
    piece_id: str
    text: str


class WrittenEdited(WrittenSaved):
    # Null: not looked for, which is not the same as none found.
    leftovers: list[Leftover] | None


class WrittenUndone(WrittenSaved):
    undone: bool


class WrittenRestored(WrittenSaved):
    previous_version: int


class WrittenSummary(Reply):
    """One row of a list: no content beyond the preview."""

    id: str
    kind: ItemKind
    title: str = Field(
        description="The item's title. In the list of deleted items it is the real one, as only the owner reads that "
        "list. Empty where a chat still shows an item that was deleted."
    )
    revision: int
    version: int
    # The item's place among a chat's items; null outside a chat's list.
    number: int | None = None
    updated_at: datetime
    remove_after: date | None = None
    # In the list of deleted items, the last day it can be brought back.
    restorable_until: datetime | None = None
    unavailable: Literal["deleted"] | None = None
    # The top of the first page, cut short, to draw a small copy of it. Null when none was kept.
    preview: list[Piece] | None = None
    # The values of the facts the preview names, and no others.
    fields: dict[str, str] = Field(default_factory=dict[str, str])
    # The label of every fact the preview names, with a value or not; the name itself where it has none.
    field_labels: dict[str, str] = Field(default_factory=dict[str, str])
    # The item's look, to draw the preview in.
    theme: ThemeLook | None = None
    can: WrittenCan


class WrittenList(ListResult[WrittenSummary]):
    can: ListCan


class StaleDetails(Reply):
    """The details of a 409 `stale_piece`, as a write answers them: the newest revision, what other saves wrote since
    `baseRevision`, every id in order, and the parts the call named or others wrote, as they are now. A removed part is
    not among `pieces`."""

    revision: int
    others: list[str]
    ids: list[str]
    pieces: list[Part]


class ChangedDetails(StaleDetails):
    """The details of a 409 `changed_since`, which refuses an Undo or a restore."""

    reason: Literal["edited", "later_change"] | None = None


class PieceDetails(Reply):
    """The details of a 422 `invalid_piece`: where, why, and for the title or a page setting which `field`."""

    piece: str
    reason: str
    field: str | None = None


class StaleError(ErrorBody):
    # Null on a 409 that is about no part of the item.
    details: StaleDetails | None = None


class StaleRefusal(ErrorEnvelope):
    error: StaleError  # pyright: ignore[reportIncompatibleVariableOverride]


class ChangedError(ErrorBody):
    details: ChangedDetails | None = None


class ChangedRefusal(ErrorEnvelope):
    error: ChangedError  # pyright: ignore[reportIncompatibleVariableOverride]


class PieceError(ErrorBody):
    # Null on a refusal that is about no one piece, such as `item_too_large`.
    details: PieceDetails | None = None


class TypedValues(Reply):
    """The details of a 422 `literal_values`: where the values of the document's facts are still typed, in page
    order."""

    places: list[TypedValue]


class SaveAsError(ErrorBody):
    details: TypedValues | PieceDetails | None = None


class SaveAsRefusal(ErrorEnvelope):
    error: SaveAsError  # pyright: ignore[reportIncompatibleVariableOverride]


class TemplateNow(Reply):
    """The details of a 409 `template_changed` or `name_taken`: the template that moved on, or that has the name."""

    id: str
    version: int
    kind: ItemKind
    name: str


class TemplateError(ErrorBody):
    # Null when the template that had the name is gone again.
    details: TemplateNow | None = None


class TemplateConflict(ErrorEnvelope):
    error: TemplateError  # pyright: ignore[reportIncompatibleVariableOverride]


class PieceRefusal(ErrorEnvelope):
    error: PieceError  # pyright: ignore[reportIncompatibleVariableOverride]


# What the routes declare, so the published file names what each refusal carries.
STALE = {"model": StaleRefusal, "description": "Written since it was read (`stale_piece`)"}
CHANGED = {"model": ChangedRefusal, "description": "Changed since (`changed_since`)"}
INVALID = {"model": PieceRefusal, "description": "Refused by a rule, naming the piece"}
TEMPLATE_HELD = {
    "model": TemplateConflict,
    "description": "Changed since it was read (`template_changed`), or another has the name (`name_taken`)",
}
TYPED = {
    "model": SaveAsRefusal,
    "description": "Values are still typed in it (`literal_values`), or it cannot be a template",
}


class WrittenChanges(Reply):
    """What moved since a revision. With `changed` false nothing else is filled in."""

    revision: int
    changed: bool
    version: int | None = None
    updated_at: datetime | None = None
    title: str | None = None
    page: PageSettings | None = None
    ids: list[str] | None = None
    pieces: list[Part] | None = None
    # The ids written or removed since; one that is not in `pieces` is gone.
    others: list[str] | None = None
    field_info: dict[str, FieldInfo] | None = None
    sources: list[WrittenSource] | None = None
    can: WrittenCan | None = None
    to_fill: ToFill | None = None


class ChosenPieces(In):
    document_id: RecordId
    pieces: PieceIds


class ContextIn(In):
    """A chat's items, read in one call."""

    thread_id: RecordId
    ids: list[RecordId] = Field(min_length=1, max_length=CONTEXT_ITEMS)
    open: RecordId | None = None
    chosen: ChosenPieces | None = None
    # The revision of each item the assistant last read.
    last_read: dict[str, Revision] = Field(default_factory=dict[str, int], max_length=CONTEXT_ITEMS)
    budget_chars: int = Field(ge=0, le=CONTEXT_BUDGET)


class ContextItem(Reply):
    number: int
    id: str
    kind: ItemKind
    title: str
    version: int
    revision: int
    open: bool
    changed_by_person: list[str]
    content: Literal["full", "chosen", "outline", "head"]
    pieces: list[Piece] | None = None
    outline: list[OutlineEntry] | None = None


class WrittenContext(Reply):
    items: list[ContextItem]
    budget_used: int


class TurnItem(Reply):
    """What one reply did to one item, without the old and new words."""

    document_id: str
    number: int
    kind: ItemKind
    title: str = Field(
        description="Empty on a deleted item: a chat does not show its name. The list of deleted items does."
    )
    unavailable: Literal["deleted"] | None = None
    version: int
    made: bool
    line: str
    undo: TurnAllowed
    redo: TurnAllowed = Field(description="Whether an Undo of this reply can be taken back.")
    undone: bool
    leftovers: list[Leftover]


class Turn(Reply):
    turn_id: str
    items: list[TurnItem]


class WrittenTurns(Reply):
    turns: list[Turn]


ChangeKind = Literal["same", "changed", "added", "removed", "moved"]


class PartChange(Reply):
    piece_id: str
    change: ChangeKind
    before: Part | None = None
    after: Part | None = None


class TurnChanges(Reply):
    version: int
    changes: list[PartChange]
    undo: TurnAllowed
    redo: TurnAllowed


class WrittenBase(In):
    base_revision: Revision


class RestoreIn(In):
    version: Revision
    base_revision: Revision


class VersionRow(Reply):
    version: int
    at: datetime
    by: Literal["you", "assistant"]
    turn_id: str | None = None
    thread_id: str | None = None
    line: str
    also_by_you: bool
    current: bool


class Comparison(Reply):
    from_version: int = Field(alias="from")
    to: int
    current: int
    # The parts that differ.
    count: int
    parts: list[PartChange]


class WrittenDeleted(Reply):
    # Null when the item cannot be brought back.
    restorable_until: datetime | None


class WrittenUndeleted(Reply):
    id: str
    revision: int
    version: int


class ChatNumber(Reply):
    number: int


class KeptExport(Reply):
    file_id: str
    size: int
    digest: str
    scan_status: ScanStatus


class ExportScan(Reply):
    export_id: str
    file_id: str
    format: ExportFormat
    version: int
    size: int
    scan_status: ScanStatus


class ClosedVersion(Reply):
    version: int


class ExportScans(ListResult[ExportScan]):
    # The item's version now.
    version: int
