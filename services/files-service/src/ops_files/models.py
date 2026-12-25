# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Files domain types. They mirror `apps/console/src/lib/types/files.ts` in snake_case and accept the
console's camelCase JSON unchanged."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ops_service_kit.http import In, ListResult, Out
from ops_service_kit.names import FileName, Name

FilePurpose = Literal[
    "knowledge_source",
    "chat_attachment",
    "case_attachment",
    # A file a document type is tested against: seeded with the type or added from Files.
    "document_type_sample",
    # An email's text, stored by the Email received trigger so a workflow reads it like an attachment.
    "email_body",
    # One version of an item a knowledge source fetched (a web page, a connector's page or record), stored before it
    # is read so a rebuild never fetches it again and a citation opens the exact copy used.
    "knowledge_snapshot",
    # A Word file or deck drawn as a PDF by documents-service, once per content digest, for the document view.
    "knowledge_rendition",
    # A file from a watched folder: one entry per source file, found by its source key (never by its bytes), with a
    # version per change at the source.
    "source_file",
    "test_import",
    "evidence_bundle",
    "export",
    "tool_spec",
    "avatar",
    # A document written section by section (a client letter), stored as Markdown. Made only by /v1/files/written.
    "written_document",
]
ScanStatus = Literal["pending", "clean", "infected", "failed"]
FileSensitivity = Literal["public", "internal", "confidential", "restricted"]
# `local` is the development backend; the console's `StorageBackend` has only the two cloud values.
StorageBackendName = Literal["s3", "azure_blob", "local"]
StorageEnvironment = Literal["dev", "test", "prod"]
FileReferenceType = Literal["source", "case", "chat", "eval_set", "test_set", "evidence", "export", "tool_module"]
FileStatus = Literal["uploading", "available", "rejected"]


class Reply(Out):
    """A reply model. Every field is sent, defaulted ones too (no route drops a None), so its schema lists each as
    required and a generated client reads it as present."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class StorageLocation(Reply):
    backend: StorageBackendName
    environment: StorageEnvironment
    container: str
    key: str
    region: str = ""
    encryption: str = ""
    locked: bool = False


class FileReference(Reply):
    type: FileReferenceType
    id: str
    name: str
    href: str | None = None
    added_at: datetime
    blocked: str | None = None


class FileVersion(Out):
    version: int
    digest: str
    size: int
    uploaded_by: str
    uploaded_at: datetime
    current: bool


class FileScan(Reply):
    status: ScanStatus = "pending"
    engine: str | None = None
    at: datetime | None = None
    detail: str | None = None


class FileRetention(Reply):
    class_id: str
    class_name: str
    delete_after: date | None = None


class LegalHold(Out):
    by: str
    at: datetime
    reason: str


class FileDataIn(In):
    """What was read from the file, as the extract workflow records it: the document type and version it was
    read as, whether a template, the values typed into a fillable form or the model read it, how many fields wait for a
    person, and the extraction. A file read with Detect whose kind is none of the team's types has no type and no
    version: it was not recognised."""

    type_id: str | None = Field(default=None, min_length=1, max_length=64)
    # The type's display name when it was read, so the list shows it without asking documents-service per row.
    type_name: str | None = Field(default=None, max_length=200)
    version: int | None = Field(default=None, ge=1)
    path: Literal["template", "model", "form"]
    template_id: str | None = Field(default=None, max_length=64)
    fields_to_check: int = Field(ge=0)
    extraction_id: str = Field(min_length=1, max_length=64)
    read_at: datetime


class FileData(Reply):
    """What was recorded from a file, as FileDataIn took it."""

    type_id: str | None = None
    type_name: str | None = None
    version: int | None = None
    path: Literal["template", "model", "form"]
    template_id: str | None = None
    fields_to_check: int
    extraction_id: str
    read_at: datetime


class ReadRequestIn(In):
    """Read the file with a team's document type, the newest version when none is named; with no type, the file
    is classified over the team's types and read with the one found (Detect)."""

    document_type_id: str | None = Field(default=None, min_length=1, max_length=64)
    version: int | None = Field(default=None, ge=1)
    type_name: str | None = Field(default=None, max_length=200)
    # Fields the model proposes instead of a type's, with what the person said the file is; the first pages
    # only when `max_pages` is given. The full text is read on the file page from its layout, not through a request.
    read: Literal["fields", "propose"] | None = None
    hint: str | None = Field(default=None, max_length=200)
    max_pages: int | None = Field(default=None, ge=1)


class ReadRequest(Out):
    """A read request and the system extract run it started, once the event was delivered."""

    key: str
    file_id: str
    document_type_id: str | None
    version: int | None
    status: Literal["queued", "started", "unhandled"]
    run_id: str | None
    requested_by: str
    requested_at: datetime


class FileRecord(Reply):
    id: str
    name: str
    mime: str
    size: int
    digest: str = ""
    purpose: FilePurpose
    team: str
    uploaded_by: str
    uploaded_at: datetime
    scan: FileScan = Field(default_factory=FileScan)
    sensitivity: FileSensitivity = "internal"
    sensitivity_suggested: bool = True
    retention: FileRetention
    legal_hold: LegalHold | None = None
    immutable: bool = False
    reference_count: int = 0
    version_count: int = 0
    storage: StorageLocation | None = None
    # What was read from it; None until the extract workflow records it.
    data: FileData | None = None


class FileSource(Out):
    """Where a file from a watched folder came from: the watch (its name is None once the watch is deleted), its path
    at the source, when the source last changed the version Files holds, when the source stopped listing it, and its
    access list as last read. `access_list` None means the source never said; [] means it lists nobody. The list is
    recorded, not applied (exception E57)."""

    watch_id: str | None
    watch_name: str | None
    path: str | None
    changed_at: datetime | None
    removed_at: datetime | None
    access_list: list[str] | None
    access_read_at: datetime | None
    # The path it had before it moved or was renamed at the source, when that could be told; None otherwise.
    was_path: str | None = None


class FileDetail(FileRecord):
    versions: list[FileVersion] = Field(default_factory=list[FileVersion])
    # Set for a file a watched folder brought in; None for an upload.
    source: FileSource | None = None
    references: list[FileReference] = Field(default_factory=list[FileReference])
    # Why the file cannot be deleted now (references, a hold, retention); None when it can. Set on the detail route.
    delete_blocked_by: str | None = None
    # What the caller may do with it, on the detail route only: a file is deleted, never edited or published.
    can_edit: bool | None = None
    can_delete: bool | None = None
    can_publish: bool | None = None


class StoredFile(FileDetail):
    """What the repository keeps: the detail plus upload state the API does not return. Never a reply, and changed in
    place by FileService as an upload completes, so it is not frozen as the detail is."""

    model_config = ConfigDict(frozen=False)

    status: FileStatus = "uploading"
    declared_size: int
    declared_digest: str | None = None
    upload_expires_at: datetime | None = None


class UploadRequest(In):
    name: FileName
    size: int = Field(gt=0)
    mime: str
    purpose: FilePurpose
    team: str | None = None
    retention_class: str | None = None
    digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    sensitivity: FileSensitivity = "internal"


class UploadTicket(Out):
    file_id: str
    upload_url: str
    method: Literal["PUT"]
    headers: dict[str, str]
    expires_at: datetime


class CompletedUpload(Out):
    file: FileDetail
    deduplicated: bool


class DownloadLink(Out):
    url: str
    expires_at: datetime
    ttl_seconds: int


class RetentionClass(Out):
    id: str
    name: str
    days: int | None
    purposes: list[FilePurpose] = Field(default_factory=list[FilePurpose])
    worm: bool = False
    keep_until_end: bool = False
    # The days count from when the last record using the file lets it go, not from the upload: a knowledge snapshot is
    # kept while its source holds that version, then for `days` more so a recent answer can still be traced.
    after_release: bool = False


class PurposeLimit(Out):
    purpose: FilePurpose
    allowed_types: list[str]
    max_size_mb: int


class PurposeLimitIn(In):
    purpose: FilePurpose
    allowed_types: list[str]
    max_size_mb: int


class FileRow(Reply):
    """A list row: the file record without versions and references."""

    id: str
    name: str
    mime: str
    size: int
    digest: str
    purpose: FilePurpose
    team: str
    uploaded_by: str
    uploaded_at: str
    scan: FileScan
    sensitivity: str
    sensitivity_suggested: bool
    retention: FileRetention
    immutable: bool
    reference_count: int
    version_count: int
    legal_hold: LegalHold | None = None
    storage: StorageLocation | None = None
    # What was read from the file, so the list's "read as" column needs no call per row.
    data: FileData | None = None


class FileList(ListResult[FileRow]):
    """A page of files, the counts of each view the Files page offers, and facet counts, all from the query."""

    view_counts: dict[str, int]


class Skipped(Out):
    id: str
    reason: str


class BulkResult(Out):
    # The console names it `updated` (lib/types/domain.ts BulkResult), as every bulk route does.
    updated: list[str]
    skipped: list[Skipped]


class UploadLimits(Out):
    per_purpose: list[PurposeLimit]
    scanning: bool


SectionKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
# A NUL or another control character in an id is refused here, not by the database.
NO_CONTROL = r"^[^\x00-\x1f\x7f]*$"
# The widest number an integer column holds.
MAX_NUMBER = 2_147_483_647
RecordId = Annotated[str, Field(min_length=1, max_length=128, pattern=NO_CONTROL)]


class _Source(BaseModel):
    """Where one fact of a section came from: an app's record, a knowledge item or a file."""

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


class WrittenSourceIn(_Source, In):
    @model_validator(mode="after")
    def _names_its_record(self) -> WrittenSourceIn:
        if self.kind == "file" and not self.file_id:
            raise ValueError("a file source names its fileId")
        return self


class WrittenSource(_Source, Out):
    pass


class WrittenSectionIn(In):
    key: SectionKey
    title: Name


class WrittenIn(In):
    """A new written document: its title and its sections, all empty."""

    title: Name
    sections: list[WrittenSectionIn] = Field(min_length=1, max_length=20)
    thread_id: RecordId | None = None
    # The turn that writes: every write naming it shows people one version. Left out, a person is typing.
    turn_id: RecordId | None = None
    run_id: RecordId | None = None
    type_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=NO_CONTROL)
    type_version: int | None = Field(default=None, ge=1, le=MAX_NUMBER)

    @model_validator(mode="after")
    def _one_each(self) -> WrittenIn:
        if len({s.key for s in self.sections}) != len(self.sections):
            raise ValueError("each section has its own key")
        return self


class WrittenSectionWrite(In):
    # The revision the writer last read; a write after it by anyone but this turn refuses this one.
    base_revision: int = Field(ge=1, le=MAX_NUMBER)
    text: str = Field(max_length=100_000)
    sources: list[WrittenSourceIn] = Field(default_factory=list[WrittenSourceIn], max_length=100)
    turn_id: RecordId | None = None
    run_id: RecordId | None = None


class WrittenSection(Reply):
    key: str
    title: str
    text: str
    sources: list[WrittenSource]
    changed_revision: int


class WrittenDocument(Reply):
    """A written document at one revision. `revision` moves on every stored write; `version` is the number people
    see, one for all the writes of a turn."""

    id: str
    title: str
    revision: int
    version: int
    thread_id: str | None = None
    sections: list[WrittenSection]


class WrittenSectionOutline(Out):
    key: str
    title: str
    changed_revision: int


class WrittenConflict(Reply):
    """The details of a 409 `stale_revision`: the outline now, and the section the write was for."""

    revision: int
    version: int
    sections: list[WrittenSectionOutline]
    section: WrittenSection
