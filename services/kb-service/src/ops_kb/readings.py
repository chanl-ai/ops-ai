"""A file's reading for knowledge, from documents-service: kb-service never parses a file it indexes, it asks for the
file's reading (made once per file content and OCR settings, whoever asks) and splits that. A reading that needs OCR is
made in the background; documents-service reports `reading.finished` or `reading.failed` to POST /v1/events, and the
knowledge schedule looks again at any item still reading, in case an event was missed. Both read the reading as it is
and ask for it only when nobody has: asking for a failed reading reads the file afresh, so asking on its failure would
loop the two services."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from pydantic import BaseModel

from ops_documents_client import READING_PENDING, DocumentsClient
from ops_ingest import ParsedDocument
from ops_ingest.reading import (
    FileFacts,
    Page,
    Reading,
    ReadingSettings,
    to_parsed_document,
    version_for,
    version_number,
)
from ops_service_kit.http import JsonValue

__all__ = ["READING_PENDING", "DocumentsReadings", "ReadingAnswer", "Readings", "parsed_of", "read_with"]


class Readings(Protocol):
    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, JsonValue]:
        """documents-service's answer for the file's reading: done with its pages, queued or reading, or failed. A
        failed reading asked for again is read afresh."""
        ...

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, JsonValue]:
        """The file's reading as it is, never asked for: `none` when nobody asked, and a failed one stays failed."""
        ...


class DocumentsReadings:
    def __init__(self, documents: DocumentsClient) -> None:
        self.documents = documents

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, JsonValue]:
        return await self.documents.reading(tenant, team, file_id, ocr=ocr, pictures=pictures)

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, JsonValue]:
        return await self.documents.reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)


class ReadingFailure(BaseModel):
    code: str | None = None
    message: str | None = None


class ReadingAnswer(BaseModel):
    """documents-service's answer about a file's reading, as the fields kb-service uses: its status, why it failed, and
    when it is done the reader version, settings, facts and pages."""

    status: str | None = None
    error: ReadingFailure | None = None
    readerVersion: str | None = None  # noqa: N815 - the wire name
    settings: ReadingSettings | None = None
    facts: FileFacts | None = None
    pages: list[Page] = []
    # The PDF a Word file or deck was drawn into, scanned clean; None when the file is not drawn.
    renditionId: str | None = None  # noqa: N815 - the wire name


def never_read_again(raw: Mapping[str, JsonValue] | None) -> bool:
    """Whether a reading looked at is one an older reader kept of a file today's reader was never asked to read, so
    it is asked for like a file with no reading."""
    again = None if raw is None else raw.get("readAgain")
    return isinstance(again, dict) and again.get("status") == "none"


def todays(raw: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """A reading looked at, as today's reader left the file: an older reader's reading shown while the new one waits
    or after it failed answers the new one's state and reason, never the older pages, so nothing is indexed from
    them."""
    again = raw.get("readAgain")
    if not isinstance(again, Mapping):
        return raw
    kept = {k: v for k, v in raw.items() if k in ("fileId", "digest", "settings")}
    return {**kept, "status": again.get("status"), "error": again.get("error")}


def read_with(answer: ReadingAnswer) -> str:
    """How an item was read: the reader version and its settings, so a change to either reads it again."""
    settings = answer.settings
    return f"{answer.readerVersion}:{settings.ocr if settings else None}:{settings.language if settings else None}"


def older_reader(read_with: str | None, name: str, mime: str) -> bool:
    """Whether an item kept as read with `read_with` was read before the reader last changed how a file of this name
    and type is read. An item that names no reader version is not one: what read it is not known."""
    kept, todays_own = version_number((read_with or "").split(":")[0]), version_number(version_for(name, mime))
    return kept is not None and todays_own is not None and kept < todays_own


def page_readers(answer: ReadingAnswer) -> dict[str, str]:
    """How each page was read (text, ocr, model, mixed or none), by page number, as the item keeps it for citations."""
    return {str(p.number): str(p.source) for p in answer.pages}


def parsed_of(
    answer: ReadingAnswer,
    *,
    fields: dict[str, str] | None = None,
    furniture: bool = False,
    main_content: bool = False,
) -> ParsedDocument:
    """A finished reading as the document `split` takes, with the blocks the source's cleaning drops left out. The
    values typed into a form are source fields by their field names, so "From a source field" can map them to a
    document detail; a field the caller sends wins over a form value of the same name."""
    if answer.facts is None:
        raise ValueError("a finished reading names the file's facts")
    typed = {f.name: f.value for page in answer.pages for f in page.form_fields if f.name and f.value}
    fields = {**typed, **(fields or {})} or None
    reading = Reading(
        reader_version=str(answer.readerVersion),
        settings=answer.settings or ReadingSettings(),
        facts=answer.facts,
        pages=answer.pages,
    )
    return to_parsed_document(reading, fields=fields, furniture=furniture, main_content=main_content)
