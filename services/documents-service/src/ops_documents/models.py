# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""documents-service's request and response shapes, the same the console and the workflow step read."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field, model_validator

from ops_ingest.reading import OcrMode
from ops_service_kit.http import Envelope, In, Json, JsonValue, ListResult, Out
from ops_service_kit.names import Name

# How a file is read for its fields. fast: the text layer and OCR words, no page image leaves the service. accurate:
# a vision model transcribes the pages, and the second reader and the judge see them, where the team's pageImages
# policy and the model alias allow it; otherwise the read runs fast and says why.
ReadingTier = Literal["fast", "accurate"]

# What a field may be: a leaf, a group of fields or a list of rows (nested to 3 levels, 150 leaves, 30 columns).
FIELDS_DESCRIPTION = (
    "Each field: key, label, type (text, number, money, rate, date, boolean, enum, group, list), required, "
    "description, "
    "options (enum), reviewBelow, alwaysReview, keyField (a key field: a review shows it first and requires it "
    "checked), and its rules: pattern, emptyWhen, clean. A group or list holds its own fields; nested to 3 levels, "
    "150 leaves, 30 columns."
)


class Reply(Out):
    """A reply model. Every field is sent, defaulted ones too (no route drops a None), so its schema lists each as
    required and a generated client reads it as present."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class ExtractionRequest(In):
    """`fields` follow the Extract from file step's schema (key, label, type, required, description, enum,
    reviewBelow, alwaysReview); `many` answers one record per thing the document names."""

    # The files-service file to read, as the caller's team.
    file_id: str = Field(min_length=1, max_length=64)
    # The fields to read, or a document type whose version holds them.
    fields: list[dict[str, Any]] | None = None
    many: bool = False
    # OCR where a page has no text layer (auto), as the reading route and the workflow step read a file; false reads
    # text layers only, so a scan has no words to box.
    ocr: bool = True
    review_below: float | None = Field(default=None, ge=0, le=1)
    document_type_id: str | None = None
    # The document type's version; the newest when not given, and the answer names the one read.
    version: int | None = Field(default=None, ge=1)
    # Classify the file over the team's types first and read it with the kind found.
    detect: bool = False
    # What comes back: the fields asked for (today's read), or fields the model proposes from the first
    # `propose_pages` pages and then reads like any other. A file's full text is its reading (/v1/documents/readings).
    read: Literal["fields", "propose"] = "fields"
    # What the document is, in a few words, for a proposed read ("a supplier invoice").
    hint: str | None = Field(default=None, max_length=200)
    propose_pages: int | None = Field(default=None, ge=1, le=20)
    # Read only the first pages; every page when not given.
    max_pages: int | None = Field(default=None, ge=1)
    # A ceiling on the page text sent to the model (about 4 characters a token): pages past it are not read, and the
    # answer says `partial`.
    max_tokens: int | None = Field(default=None, ge=1)
    # Read only these pages of the file (a notice inside a packet): a list of distinct page numbers from 1, applied
    # before maxPages, so no other page reaches the model. The answer names them in `pagesRead`; a page the file does
    # not have is refused with page_out_of_range. Every page when not given.
    pages: list[int] | None = None
    # Let the read show the model page images: a PDF or image is transcribed from its pages and the second reader and
    # the judge see them, where the team's pageImages policy and the model alias allow it. The images leave for the
    # model provider, so asking needs documents.manage, as turning it on for a document type does. The deprecated
    # alias of readingTier: true means accurate. Left out, the type version's tier, then the team's.
    page_images: bool | None = None
    # The tier this read asks for; it wins over the type version's and the team's. Accurate still needs the team's
    # pageImages policy and an alias cleared for images, else the read runs fast and `readingTier.reason` says why.
    reading_tier: ReadingTier | None = None


class CorrectionIn(In):
    value: Any
    # The record's position, for an extraction of several records.
    record: int | None = Field(default=None, ge=0)
    # The leaf under the URL's field: a group or list path such as line_items[2].amount; the field itself when left
    # out. In the body, so a path's brackets never need encoding in the URL.
    path: str | None = Field(default=None, min_length=1, max_length=256)
    # The extraction's revision the correction was made against; a newer one answers 409. Left out, no check.
    revision: int | None = Field(default=None, ge=0)


class TypedValue(In):
    field: str = Field(min_length=1, max_length=256)
    value: Any
    # The record's position, for an extraction of several records.
    record: int | None = Field(default=None, ge=0)


class CorrectionsIn(In):
    """Values a person typed over a read, saved together (POST /v1/documents/extractions/{id}/corrections)."""

    corrections: list[TypedValue] = Field(max_length=500)
    # Who typed the values, when a service saves them for a person (a workflow's Save typed values step). Taken only
    # from a service token holding documents:edit; a person is always recorded as themselves.
    entered_by: str | None = Field(default=None, min_length=3, max_length=320)
    # The person checked the whole read: no field waits for a person afterwards, typed or not.
    checked: bool = False


class ConfirmIn(In):
    """Leaves a person checked and found right, kept as they are."""

    paths: list[str] = Field(min_length=1, max_length=200)
    revision: int = Field(ge=0)
    record: int | None = Field(default=None, ge=0)


class RowAddIn(In):
    """A row a reader missed, put at `index` of the list (its length to add it last)."""

    list_path: str = Field(alias="list", min_length=1, max_length=256)
    index: int = Field(ge=0)
    cells: Json
    revision: int = Field(ge=0)
    record: int | None = Field(default=None, ge=0)


class RowRemoveIn(In):
    """A row that is not on the document, removed from the list; the removed row is kept as the correction's
    original."""

    list_path: str = Field(alias="list", min_length=1, max_length=256)
    index: int = Field(ge=0)
    revision: int = Field(ge=0)
    record: int | None = Field(default=None, ge=0)


class DocumentTypeRef(Out):
    id: str
    version: int
    # The type's name when it was read, so whatever records the read names it without asking again.
    name: str | None = None


class ExtractionError(Out):
    code: str | None
    message: str | None
    details: list[str] | None = None
    # Set only on the reason of a read no model reply answered (code incomplete_reply): the code that ended its last ask
    # (reply_cut_off, reply_empty, reply_declined, reply_filtered, or the refusal that came after an early end) and how
    # many asks were made.
    cause: str | None = None
    tries: int | None = None


class Classification(Out):
    """Which of the team's document types a file is: the model's choice and how sure it is, or none.
    `needsReview` when none fits or the confidence is under the floor."""

    type_id: str | None
    name: str | None
    confidence: float | None
    reason: str
    needs_review: bool
    floor: float


class TemplateMiss(Out):
    template_id: str
    score: float
    missing_anchors: list[str]


class ExtractionCorrection(Out):
    """A person's change to a read, with the value and confidence it replaced (`record` for a read of several).
    `field` is the leaf's path, or the row's (line_items[4]) for an added or removed row. set: `original` the value
    replaced; confirm: `original` and `corrected` the value kept; add_row: `original` null, `corrected` the row;
    remove_row: `original` the row, `corrected` null."""

    field: str
    action: Literal["set", "confirm", "add_row", "remove_row"] = "set"
    record: int | None
    original: JsonValue
    original_confidence: float
    corrected: JsonValue
    corrected_by: str
    corrected_at: datetime


class ImageCall(Out):
    """A model call that carried page images: its step, the pages shown, how many images and the alias."""

    step: str
    pages: list[int]
    images: int
    alias: str


class FieldReads(Out):
    """How one field was read: what each reader said, the judge's value when the field was in doubt, and why."""

    first: JsonValue = None
    second: JsonValue = None
    judge: JsonValue = None
    # Why the field went to the judge: the readers disagree, its value does not parse as its type, or it is not in the
    # document. Empty when the two readers agreed and the value checked out.
    doubts: list[str] = Field(default_factory=list[str])


class TierPage(Out):
    """Who read a page's text: the vision model, the file's text layer or OCR."""

    page: int
    reader: Literal["model", "text", "ocr"]
    # How the vision model ended on a page it was asked for and never transcribed (reply_cut_off, reply_declined, ...,
    # or page_limit past the pages it reads); the page was read from its text layer or OCR instead.
    missed: str | None = None


class ReadingTierUsed(Out):
    """The tier a read asked for, the one it ran with, why they differ, and who read each page."""

    asked: ReadingTier | None = None
    used: ReadingTier
    reason: str | None = None
    pages: list[TierPage] | None = None


class ExtractionSummary(Out):
    """The verdict's parts: how many leaves and cells have each status, the checks that failed and each list's rows."""

    counts: dict[str, int] = Field(default_factory=dict[str, int])
    checks_failed: list[str] = Field(default_factory=list[str])
    rows: dict[str, int] = Field(default_factory=dict[str, int])


class Extraction(Out):
    """An extraction's state, and its scored answer once done: what the Extract from file step's outputs carry."""

    id: str
    # Raised by every change to the answer; a correction names the one it saw and a newer one answers 409.
    revision: int = 0
    file_id: str
    status: Literal["queued", "running", "done", "failed", "unreadable"]
    outcome: Literal["ok", "review", "unreadable", "unknown"] | None = None
    # Each field's answer: value, extractedValue, confidence, needsReview and its citation, as the engine scores it.
    fields: dict[str, JsonValue] | None = None
    records: list[dict[str, JsonValue]] | None = None
    count: int | None = None
    # The field keys under review, or the record positions for a read of several.
    needs_review: list[str | int] | None = None
    floor: float | None = None
    # The field definitions the read asked for, as the type version or the request holds them.
    asked: list[dict[str, JsonValue]] | None = Field(default=None, alias="schema")
    # How many pages an unreadable file has; a full-text read's pages, each {number, text, tables}.
    pages: int | list[dict[str, JsonValue]] | None = None
    # Why an unreadable file could not be read: {code, message}, such as a broken PDF or a file with no text.
    reason: ExtractionError | None = None
    # A full-text read's text, page after page in reading order.
    text: str | None = None
    # A proposed read's fields in the document type's shape and a suggested name.
    proposal: dict[str, JsonValue] | None = None
    # True on a read with no saved document type when the caller reads masked values: the answer then holds only which
    # read it is, how it ended and the pages it read; no fields, proposal, count, outcome or summary.
    values_hidden: bool | None = None
    # The pages read when a limit applied, and whether the token ceiling left pages unread; `pages_read` names them
    # when the request named `pages`.
    read_pages: int | None = None
    pages_read: list[int] | None = None
    partial: bool | None = None
    error: ExtractionError | None = None
    corrections: list[ExtractionCorrection] | None = None
    document_type: DocumentTypeRef | None = None
    classification: Classification | None = None
    # How the read was made: from a layout template's zones, with its id, from the values typed into a fillable form
    # (every field filled, no model asked), or by the model, with the best template's score and missing anchors when
    # the type version has templates and none matched.
    path: Literal["template", "model", "form"] | None = None
    template_id: str | None = None
    template_miss: TemplateMiss | None = None
    # Per field, both readers' values, the judge's and why it was doubted (ops_documents.second_read).
    reads: dict[str, FieldReads] | None = None
    # Every model call that carried a page image: {step, pages, images, alias}; and why none was sent though
    # the version and the team allowed it (the alias is not cleared for images).
    image_calls: list[ImageCall] | None = None
    image_refused: str | None = None
    # The tokens a template read's re-read of failed fields spent, kept out of the test estimate's average.
    reread_tokens: dict[str, int] | None = None
    # The tier asked for and the one used, with the reason they differ; null on reads stored before tiers.
    reading_tier: ReadingTierUsed | None = None
    # Counts per status, checks failed and rows per list; null on answers stored before it.
    summary: ExtractionSummary | None = None
    # What a person should know about how the read was made, one sentence each: "Page N was read by OCR, ..." for each
    # page OCR read, which may hold misread characters. Left out when there is none.
    warnings: list[str] | None = None


class ClassifyIn(In):
    file_id: str = Field(min_length=1, max_length=64)
    ocr: bool = False


class FieldsFrom(In):
    """Fields made from a JSON Schema: objects become groups, arrays of objects lists, and every keyword the fields
    cannot hold (oneOf, patternProperties, $ref and the like) is refused by its JSON pointer."""

    json_schema: Json


class TierCost(Out):
    """What reading one page costs at a tier: a fixed estimate from budgets.toml, not a measure of the team's reads."""

    tier: ReadingTier
    # A decimal amount in dollars, as a string so no float rounding reaches the console.
    per_page: str
    label: Literal["Estimate"] = "Estimate"


class ReadingCost(Out):
    """Cost per page at each tier, the one owner of that number: the team setting, the type editor and the Extract
    dialog read it here."""

    tiers: list[TierCost]
    # The tier a read that names none, by a type that names none, runs at for the team now.
    team_default: ReadingTier


class DocumentTypeIn(In):
    """A new document type and its version 1. `id` is the caller's (lowercase, e.g. levy_notice) or generated."""

    id: str | None = Field(default=None, max_length=64)
    name: Name
    description: str | None = Field(default=None, max_length=1000)
    # The fields, or `fieldsFrom` to make them from a JSON Schema; one of the two.
    fields: list[dict[str, Any]] | None = Field(default=None, min_length=1, description=FIELDS_DESCRIPTION)
    fields_from: FieldsFrom | None = None
    many: bool = False
    review_below: float | None = Field(default=None, ge=0, le=1)
    # How a numeric date reads: MDY (03/04/2026 is March 4, US documents) or DMY (4 March); MDY when not given.
    date_order: Literal["MDY", "DMY"] = "MDY"
    # Layout templates for version 1, as on DocumentTypeVersionIn.
    templates: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]], max_length=20)
    # Checks across fields for version 1, as on DocumentTypeVersionIn.
    checks: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    # The deprecated alias of readingTier, as on DocumentTypeVersionIn.
    page_images: bool | None = None
    # The tier reads of the type ask for, as on DocumentTypeVersionIn; the team's when not given.
    reading_tier: ReadingTier | None = None
    instructions: str | None = Field(default=None, max_length=4000)
    # How many checked reads of one layout offer a template, as on DocumentTypeVersionIn; 5 when not given.
    offer_at: int | None = Field(default=None, ge=2, le=1000)
    note: str | None = Field(default=None, max_length=500)
    # The file a proposed read was made from, kept as the type's first sample.
    sample_file_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _one_source(self) -> DocumentTypeIn:
        if (self.fields is None) == (self.fields_from is None):
            raise ValueError("give fields or fieldsFrom, one of the two")
        return self


class DocumentTypeVersionIn(In):
    # The fields, or `fieldsFrom` to make them from a JSON Schema; one of the two.
    fields: list[dict[str, Any]] | None = Field(default=None, min_length=1, description=FIELDS_DESCRIPTION)
    fields_from: FieldsFrom | None = None
    # Several records a document; left out, the latest version's choice carries forward.
    many: bool | None = None
    # Values read with less confidence than this go to review; null clears it, and left out, the latest version's
    # carries forward.
    review_below: float | None = Field(default=None, ge=0, le=1)
    # How a numeric date reads: MDY (03/04/2026 is March 4, US documents) or DMY (3 April); left out, the latest
    # version's order carries forward.
    date_order: Literal["MDY", "DMY"] | None = None
    # Layout templates: {id, pages: [{page, anchors: [{text, box, required?}], zones: [{field, box}]}]}, boxes
    # as [x0, top, x1, bottom] fractions of the page. A file printed from one is read from its zones with no model call.
    # Left out, the latest version's templates are carried forward, each flagged needsRebuild when a field it reads is
    # gone; given (even empty), they replace them.
    templates: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    # Checks across fields, naming leaves by path (`lines[*].amount`): sum, before, rows_sum, running_balance, format,
    # required_if or ordered, each with an optional onFail (judge, review or reject); ops_extract.rules holds the
    # shapes.
    # Left out on a new version, the latest version's carry forward (dropping one naming a field the version lacks).
    checks: list[dict[str, Any]] | None = Field(default=None, max_length=20)
    # The deprecated alias of readingTier: true means accurate, false fast.
    page_images: bool | None = None
    # The tier reads of the version ask for: accurate shows the model the pages where the team's pageImages policy and
    # the model alias allow it, and asking for it needs documents.manage. Null reads the team's default; left out,
    # the latest version's carries forward.
    reading_tier: ReadingTier | None = None
    # What every reader of this kind of document is told ("the department is the name in the export title"); left
    # out, the latest version's carry forward.
    instructions: str | None = Field(default=None, max_length=4000)
    # How many checked reads sharing one layout offer a template: 5 unless set; left out, the latest carries.
    offer_at: int | None = Field(default=None, ge=2, le=1000)
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _one_source(self) -> DocumentTypeVersionIn:
        if (self.fields is None) == (self.fields_from is None):
            raise ValueError("give fields or fieldsFrom, one of the two")
        return self

    def asked(self) -> Json:
        """The version as `DocumentTypes` takes it: `reviewBelow` and `readingTier` only when sent, since null clears
        them."""
        unsent = {"review_below", "reading_tier"} - self.model_fields_set
        return self.model_dump(mode="json", by_alias=True, exclude=unsent)


class DocumentTypeVersion(Out):
    """A saved version. Its field definitions, layout templates and checks are the documents the builder wrote, held
    as JSON: the engine (`ops_extract`) reads them and DocumentTypeVersionIn bounds what is saved."""

    version: int
    fields: list[dict[str, JsonValue]]
    many: bool
    review_below: float | None
    date_order: Literal["MDY", "DMY"]
    templates: list[dict[str, JsonValue]]
    checks: list[dict[str, JsonValue]]
    # The deprecated alias of readingTier: true when the version reads accurate.
    page_images: bool = False
    # Null when the version reads the team's default.
    reading_tier: ReadingTier | None = None
    instructions: str | None = None
    offer_at: int
    note: str | None
    created_by: str
    created_at: datetime


class DocumentTypePrompt(Out):
    """What a document type's version asks the model that reads a document first, with a marker where the document's
    pages go. The second reader and the judge, asked only about fields in doubt, are not in it."""

    type_id: str
    version: int
    system: str
    user: str
    # The JSON Schema the answer must match.
    answer_schema: dict[str, JsonValue]
    # How many corrections people made on earlier reads are in it.
    examples: int
    # Those left out because the caller may not read the file they were made on; a read is still given them.
    hidden_examples: int


class DocumentTypeTryIn(In):
    """A version to try, given as a new version is, and the files to read with it."""

    version: DocumentTypeVersionIn
    file_ids: list[str] = Field(min_length=1, max_length=5)


class TryEstimate(Out):
    """What a try spends, counted and priced as a test of the type is (`TestEstimate`)."""

    reading_tier: Literal["fast", "accurate"]
    calls: int
    max_calls: int
    alias: str
    estimated_cost: str | None
    max_cost: str | None = None
    basis: Literal["type", "tenant", "default"] = "default"


class TriedField(Out):
    """A field's value as tried, and the one the file's newest read of the type holds. A file with no such read has
    `stored` and `changed` null."""

    value: JsonValue
    stored: JsonValue
    changed: bool | None


class TriedRecord(Out):
    fields: dict[str, TriedField]


class TryError(Out):
    code: str
    message: str | None


class TriedFile(Out):
    file_id: str
    name: str
    status: Literal["queued", "done", "failed", "unreadable"]
    error: TryError | None
    # The newest read the values stand beside; null when the file has none.
    extraction_id: str | None
    # How many values differ from that read's; null when there is none, no value was read yet, or values are hidden.
    changed_values: int | None
    # One record, or as many as a type reading several found; empty until the file is read.
    records: list[TriedRecord]


class TryCounts(Out):
    """The files of a try the caller may read, counted. The last three are null when values are hidden."""

    files: int
    read: int
    not_read: int
    # Read by the type for the first time, so with nothing stored to compare.
    first_reads: int | None
    changed_files: int | None
    changed_values: int | None


class ReadFile(Out):
    file_id: str
    name: str
    # The file's newest read of the whole file as the type, which a try's values stand beside, and when it ended.
    extraction_id: str
    read_at: datetime


class ReadFiles(Out):
    """Files the type has read, the one read last first."""

    files: list[ReadFile]


class DocumentTypeTry(Out):
    """A try of a version that is not saved."""

    id: str
    type_id: str
    status: Literal["running", "done"]
    files: list[TriedFile]
    counts: TryCounts
    # Files asked for that the caller may not read, or that were deleted since.
    hidden_files: int
    # True for a person whose team hides personal data from them: every file's records are left out.
    values_hidden: bool
    asked_by: str
    asked_at: datetime
    finished_at: datetime | None
    # Only on the answer that starts the try.
    estimate: TryEstimate | None = None


class TemplateSuggestIn(In):
    """The team's finished reads of the type a suggestion is drawn from."""

    extraction_ids: list[str] = Field(min_length=1, max_length=20)


class TemplateSuggestion(Out):
    """A draft template, saved by nobody until a builder posts it as a new version, and how it reads each read it came
    from: matched or the anchors it missed, and per field the read's value against the template's."""

    # A layout template as a version holds it (anchors, zones), and per source read what it matched and missed.
    template: dict[str, JsonValue]
    checks: list[dict[str, JsonValue]]
    # True when the caller reads masked values: anchor texts and compared values are hidden, the structure kept.
    values_hidden: bool | None = None


class TemplateOffer(Out):
    """Checked model reads of the type that share one layout no current template reads."""

    fingerprint: str
    extraction_ids: list[str]
    count: int


class SampleIn(In):
    file_id: str
    # {field: value}, or a list of them in order for a type reading several records.
    expected: Any


class DocumentTypeExample(Out):
    """A correction a person made on a read of the type, which later reads of it are given. `line` is where the
    value was printed, masked as the team masks personal data; `record` is the record's position, for several."""

    id: str
    field: str
    line: str | None
    value: JsonValue
    extraction_id: str
    record: int | None
    corrected_by: str
    created_at: datetime


class DocumentTypeExamples(Envelope[list[DocumentTypeExample]]):
    """The examples reply: the shared envelope, with the count of examples left out of `data` because they came from
    reads of files the caller may not read, beside it so `data` stays the list callers read."""

    hidden_examples: int


class Sample(Out):
    id: str
    file_id: str
    name: str
    # {field: value}, or a list of them in order for a type reading several records.
    expected: JsonValue
    added_by: str
    added_at: datetime


class DocumentTypeRow(Out):
    id: str
    name: str
    description: str | None
    latest_version: int


class DocumentTypeList(ListResult[DocumentTypeRow]):
    """A page of the team's types on the shared list contract."""

    # Whether the caller may add a type in the team, so the console never decides it from a role.
    can_create: bool


class DocumentType(DocumentTypeRow):
    team: str
    created_by: str
    created_at: datetime
    versions: list[DocumentTypeVersion]
    samples: list[Sample]
    # Samples left out of `samples` because their file is one the caller may not read.
    hidden_samples: int
    # Whether the caller may add versions and samples and run tests on this type.
    can_edit: bool


class TestEstimate(Out):
    """What testing a version spends, before it runs. `calls` is a read whose readers agree, `maxCalls` the most a read
    asks; `accurate` adds one call a page to both. The cost is what the type's reads at that level measured, the
    tenant's when the type has none yet, else a fixed guess (`basis` says which); null when no accurate read is
    measured yet, or the model has no price."""

    reading_tier: Literal["fast", "accurate"]
    samples: int
    calls: int
    max_calls: int
    alias: str
    capped: int
    estimated_cost: str | None
    max_cost: str | None = None
    basis: Literal["type", "tenant", "default"] = "default"


class LayoutIn(In):
    file_id: str = Field(min_length=1, max_length=64)
    # Read a page with no text layer through OCR; a layout read with OCR is cached apart from one read without.
    ocr: bool = False


class LayoutPage(Out):
    number: int
    # Points; None for formats with no pages (DOCX, HTML).
    width: float | None
    height: float | None
    source: Literal["text", "ocr", "mixed", "model", "none"]
    # The clockwise turn, in degrees, that shows the page upright as drawn; null when OCR did not read the whole page.
    turn: int | None = None
    # Why the page was not read; absent on a page that was read, and on one that was looked at and holds no words.
    unread_reason: str | None = None


class LayoutCell(Out):
    id: str
    row: int
    col: int
    row_span: int
    col_span: int
    text: str
    # [x0, y0, x1, y1] as fractions of the page from the top left; None without a page.
    box: list[float] | None


class LayoutBlock(Out):
    id: str
    page: int
    kind: Literal["title", "heading", "line", "paragraph", "table"]
    text: str
    box: list[float] | None
    order: int
    cells: list[LayoutCell] | None = None


class LayoutWord(Out):
    page: int
    text: str
    box: list[float]
    # 1.0 on a text layer; Tesseract's recognition confidence on an OCR'd page.
    conf: float


class Layout(Out):
    """A file's layout: pages, blocks in reading order with their table cells, and words."""

    engine: str
    pages: list[LayoutPage]
    blocks: list[LayoutBlock]
    words: list[LayoutWord]


class FieldScore(Out):
    """How a version read one field across the samples."""

    matches: int
    misses: int
    accuracy: float | None


class SampleComparison(Out):
    expected: JsonValue
    got: JsonValue
    match: bool


class SampleResult(Out):
    """One sample's read in a test: its extraction, how it was read and each field against what it should be."""

    sample_id: str
    name: str
    extraction_id: str | None
    status: str | None
    path: Literal["template", "model", "form"] | None = None
    template_id: str | None = None
    fields: dict[str, list[SampleComparison]]


class TestResult(Out):
    accuracy: float | None
    fields: dict[str, FieldScore]
    samples: list[SampleResult]


class TestRun(Out):
    id: str
    type_id: str
    version: int
    status: Literal["queued", "running", "done", "failed"]
    samples: int
    asked_by: str
    asked_at: datetime
    # Sample results left out of `result.samples` because their file is one the caller may not read.
    hidden_samples: int
    result: TestResult | None = None
    # A failed run's code and its fixed words, the same for every viewer; neither quotes a file or a model's reply.
    error: str | None = None
    error_message: str | None = None


PictureSensitivity = Literal["public", "internal", "confidential", "restricted"]


class ReadingIn(In):
    file_id: str = Field(min_length=1, max_length=64)
    # off: text layers only; auto: scans and the picture parts of mixed pages; always: every page, for a bad text layer.
    ocr: OcrMode = "auto"
    # A Tesseract language, or several joined by + (eng+fra).
    language: str = Field("eng", min_length=2, max_length=64, pattern=r"^[A-Za-z_]+(\+[A-Za-z_]+)*$")
    # A knowledge read's sensitivity: pages with no text may be shown to a model cleared for it, when the team's
    # pageImages policy allows. Left out, nothing leaves the service.
    picture_sensitivity: PictureSensitivity | None = None


class ReadingSettingsOut(Out):
    ocr: OcrMode
    language: str


class ReadingError(Out):
    code: str
    message: str


# What a person reads for each reason a file cannot be read. The reader's own text carries the uploaded file's name
# and the parsing library's wording, so it stays in the log and never reaches a run page or an answer.
READING_WORDS: dict[str, str] = {
    "unsupported_format": "No reader handles this kind of file.",
    "legacy_format": "This is an old file format no reader handles. Save it in a current format and upload it again.",
    "too_large": "The file is larger than the reader accepts.",
    "too_many_pages": "The file has more pages than the reader accepts.",
    "ocr_unavailable": (
        "Some pages have no text that could be read. Send a PDF with selectable text, or the original document."
    ),
    "unreadable_file": "The file could not be opened as a PDF or image.",
    "locked_file": "The file is locked with a password. Send a copy saved without a password.",
    "too_slow": "The file took too long to read. Split it into smaller files.",
}


def reading_words(code: str) -> str:
    return READING_WORDS.get(code, "The file could not be read.")


# A reading's parts as this service answers them: the same fields as ops_ingest's reading models, owned here so the
# reply is an `Out` (frozen, extra forbidden) and the contract does not move when the reader's models do.
Box = list[float]


class ReadingLine(Out):
    text: str
    box: Box | None = None


class ReadingCell(Out):
    id: str
    row: int
    col: int
    row_span: int = 1
    col_span: int = 1
    text: str
    box: Box | None = None
    header: bool = False


class ReadingBlock(Out):
    id: str
    kind: Literal["title", "heading", "paragraph", "table"]
    text: str
    box: Box | None = None
    order: int = 0
    level: int | None = None
    lines: list[ReadingLine] = Field(default_factory=list[ReadingLine])
    cells: list[ReadingCell] = Field(default_factory=list[ReadingCell])
    caption: str | None = None
    sheet: str | None = None
    read_by: Literal["text", "ocr", "model"] = "text"
    furniture: bool = False
    main: bool = False
    # True for a block of a drawn Word file whose words are on no drawn page: it is listed where it reads, beside the
    # blocks of the page before it, with no box, and a citation of it names no page.
    unplaced: bool = False


class ReadingWord(Out):
    text: str
    box: Box
    confidence: float


class ReadingFormField(Out):
    name: str
    value: str
    kind: Literal["text", "checkbox", "choice", "signature"]
    page: int
    box: Box | None = None


class ReadingOcrQuality(Out):
    mean: float
    low_share: float
    words: int


class ReadingPage(Out):
    number: int
    width: float | None = None
    height: float | None = None
    source: Literal["text", "ocr", "mixed", "model", "none"]
    image_share: float = 0.0
    text: str = ""
    blocks: list[ReadingBlock] = Field(default_factory=list[ReadingBlock])
    words: list[ReadingWord] = Field(default_factory=list[ReadingWord])
    form_fields: list[ReadingFormField] = Field(default_factory=list[ReadingFormField])
    ocr: ReadingOcrQuality | None = None
    # The clockwise turn, in degrees, that shows the page upright as drawn; null when OCR did not read the whole page.
    turn: int | None = None
    # The page as the Markdown an extraction kept for these bytes; absent until an extraction has read the file.
    markdown: str | None = None
    unread_reason: str | None = None
    # A stable code for why the page was not read, for callers to branch on; null when no code names the reason.
    unread_code: str | None = None
    warnings: list[str] = Field(default_factory=list[str])
    duration_ms: int = 0


class FileFacts(Out):
    filename: str
    mime_type: str
    size_bytes: int
    page_count: int
    title: str | None = None
    author: str | None = None
    created: str | None = None
    modified: str | None = None
    paged: bool = True
    removed_chars: int = 0
    # How many blocks of a drawn Word file were found on no drawn page (`unplaced` on each).
    unplaced_blocks: int = 0
    warnings: list[str] = Field(default_factory=list[str])


class ReadAgain(Out):
    """Where the file's reading by today's reader stands, on a reading an older reader kept: never asked for, waiting,
    or failed with the reason."""

    status: Literal["none", "queued", "reading", "failed"]
    error: ReadingError | None = None


class FileReading(Out):
    """A file's reading: queued, reading or none (never asked) with its progress, failed with the reason, or done with
    the file's facts and its pages (all of them, or the one asked for). Keyed by the file's bytes and settings, so every
    caller that reads the same file gets this one reading."""

    file_id: str
    digest: str
    status: Literal["none", "queued", "reading", "done", "failed"]
    reader_version: str
    settings: ReadingSettingsOut
    pages_total: int | None
    pages_done: int
    error: ReadingError | None = None
    facts: FileFacts | None = None
    duration_ms: int | None = None
    pages: list[ReadingPage] | None = None
    # On a reading an older reader kept, shown until the file is read again; absent on today's reading.
    read_again: ReadAgain | None = None
    # The tier the kept Markdown was made at and who read each page (`asked` and `reason` are an extraction's); absent
    # until an extraction has read the file.
    reading_tier: ReadingTierUsed | None = None
    # Why the pages carry no `markdown` for a person in a team that masks personal data; absent otherwise. It speaks of
    # the Markdown only: each page's `text`, blocks, words and form field values are served masked (masking.py).
    markdown_withheld: str | None = None
    # The PDF a Word file or deck was drawn into for the document view (a files-service file of the team); None when
    # it is not drawn: another format, the converter off, or the drawing failed.
    rendition_id: str | None = None


class PurgeIn(In):
    file_id: str = Field(min_length=1, max_length=64)


class Purged(Out):
    """What was removed for a deleted file: its extractions (with their corrections), the samples naming it, and the
    readings of its bytes once no other file of the workspace holds them."""

    extractions: int
    samples: int
    readings: int = 0


# A packet is split into at most this many documents; the partition a person saves is held to it too.
MAX_SEGMENTS = 500


class SplitIn(In):
    """Split a file into the documents it holds, each with a team document type and its pages."""

    file_id: str = Field(min_length=1, max_length=64)
    # The team types the split may name; every type of the team when left out.
    type_ids: list[str] | None = Field(default=None, min_length=1, max_length=50)


class SegmentIn(In):
    """One document of a partition: its type (null for pages that fit no type) and every page it holds."""

    type_id: str | None = Field(default=None, max_length=64)
    pages: list[int] = Field(min_length=1, max_length=2000)


class SplitMoveIn(In):
    """The whole new partition, every page in exactly one document, and the split's revision it was made against."""

    revision: int = Field(ge=0)
    segments: list[SegmentIn] = Field(min_length=1, max_length=MAX_SEGMENTS)


class SplitSegment(Reply):
    """One document found in the file. `confidence` is how sure the split is of its first page (high: its quote is
    on that page exactly, medium: after folding, low: not found, so it waits for a person). `extractionId` names the
    finished read shown for it; a new read keeps the earlier one shown until it finishes."""

    id: str
    type_id: str | None
    pages: list[int]
    confidence: Literal["high", "medium", "low"]
    quote: str | None
    read_state: Literal["not_read", "queued", "review", "done", "failed"]
    extraction_id: str | None


class SplitError(Out):
    code: str | None
    message: str | None


class Split(Reply):
    """A file split into its documents: its state, the revision a saved partition raises, and each document. `current`
    is false once the file has a newer version; the split can then be read and no longer changed."""

    id: str
    file_id: str
    status: Literal["queued", "running", "done", "failed"]
    current: bool
    revision: int
    page_count: int | None
    segments: list[SplitSegment]
    asked_by: str
    asked_at: datetime
    finished_at: datetime | None
    error: SplitError | None


class SplitValue(Reply):
    """One document's value of a field, and the page it was read from (null when a person typed it, or the
    page cited is not one of the document's)."""

    segment_id: str
    type_id: str | None
    page: int | None
    value: JsonValue


class SplitDifference(Reply):
    """A field two or more documents of the file do not agree on. `masked`: the caller's team sees one of the values
    masked, so every value is null and only the documents and pages are named."""

    field: str
    label: str
    masked: bool
    values: list[SplitValue]


class SplitDifferences(Reply):
    """The values that differ between a split's documents. `documentsRead` counts the finished reads compared."""

    split_id: str
    revision: int
    current: bool
    documents_read: int
    differences: list[SplitDifference]
