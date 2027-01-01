# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""One reading of a file into pages, used by every caller that needs what a file says.

`read` reads a whole file. `open_file` gives the file's facts and reads one page at a time, so a caller can save each
page as it finishes and carry on from the next page after a restart. A reading depends only on the file's bytes, the
`ReadingSettings` and `READER_VERSION`, so a caller can store it under those and use it again for any purpose.

OCR modes: `off` reads text layers only and lists other pages as unread; `auto` OCRs a page with no text layer and the
picture areas of a page where pictures cover at least `MIXED_IMAGE_SHARE` of it; `always` OCRs every page, for files
whose text layer is known to be wrong.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Protocol

from ops_ingest.parsers import MAX_FILE_BYTES, LockedFileError, UnreadableFileError, UnsupportedFormatError, detect_mime
from ops_ingest.parsers.ocr import WordOcr
from ops_ingest.parsers.text import UndecodableError
from ops_ingest.reading.images import IMAGE_MIMES, LOW_CONFIDENCE, Engines, ImageFile
from ops_ingest.reading.models import (
    CHANGED_IN,
    READER_VERSION,
    Block,
    Cell,
    FileFacts,
    FormField,
    Line,
    OcrMode,
    OcrQuality,
    Page,
    Reading,
    ReadingError,
    ReadingSettings,
    UnreadPage,
    Word,
    page_text,
    version_number,
    version_of,
)
from ops_ingest.reading.parsed import FORM_FIELDS_HEADING, ParsedFile, to_parsed_document
from ops_ingest.reading.pdf import MAX_PAGES, MAX_RENDER_PIXELS, MIXED_IMAGE_SHARE, PdfFile


class FileReader(Protocol):
    facts: FileFacts

    def measure(self) -> None:
        """What a page's reading needs to know of the whole file, worked out once. `page` does it when it was not
        asked for; a caller that limits the time of a page asks first, since it grows with the page count."""
        ...

    def needs_ocr(self, number: int) -> bool: ...

    def page(self, number: int) -> Page: ...

    def close(self) -> None: ...


def version_for(filename: str, mime_type: str | None = None, *, newest: str = READER_VERSION) -> str:
    """`version_of` for a file as a caller names it, before it is opened; `newest` for a type nobody reads."""
    try:
        return version_of(_mime(filename, mime_type), newest)
    except ReadingError:
        return newest


def _mime(filename: str, mime_type: str | None) -> str:
    if mime_type and mime_type != "application/octet-stream":
        return mime_type.split(";")[0].strip().lower()
    image = IMAGE_MIMES.get(PurePosixPath(filename).suffix.lower())
    if image:
        return image
    try:
        return detect_mime(filename, mime_type)
    except UnsupportedFormatError as exc:
        raise ReadingError(exc.code, str(exc)) from exc


# Word, Excel and PowerPoint files saved with a password are not zips: they are OLE compound files whose
# `EncryptedPackage` stream holds the encrypted zip. A renamed old binary file has the signature but no such stream.
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
_OFFICE_ZIPS = ("application/vnd.openxmlformats-officedocument.",)


def locked_office_file(data: bytes, mime: str) -> bool:
    """Whether the bytes are a Word, Excel or PowerPoint file saved with a password."""
    return mime.startswith(_OFFICE_ZIPS) and data.startswith(_OLE_SIGNATURE) and _ENCRYPTED_PACKAGE in data


@contextmanager
def open_file(
    data: bytes,
    *,
    filename: str,
    mime_type: str | None = None,
    settings: ReadingSettings | None = None,
    ocr_engine: WordOcr | None = None,
) -> Generator[FileReader]:
    """The file opened for reading. Raises `ReadingError` for a file that cannot be read at all: too large, too many
    pages, a format with no reader, bytes that are not the format they claim, or a file locked with a password. OCR
    that is needed but not installed raises `ReadingError("ocr_unavailable")` from the page that needs it."""
    if len(data) > MAX_FILE_BYTES:
        raise ReadingError("too_large", f"{filename} is {len(data)} bytes; the limit is {MAX_FILE_BYTES}")
    settings = settings or ReadingSettings()
    engines = Engines(settings, ocr_engine)
    mime = _mime(filename, mime_type)
    reader: FileReader
    if mime == "application/pdf":
        reader = PdfFile(data, filename=filename, settings=settings, engines=engines)
    elif mime.startswith("image/"):
        reader = ImageFile(data, filename=filename, mime_type=mime, settings=settings, engines=engines)
    elif locked_office_file(data, mime):
        raise ReadingError("locked_file", f"{filename} was saved with a password")
    else:
        try:
            reader = ParsedFile(data, filename=filename, mime_type=mime)
        except (UnsupportedFormatError, UnreadableFileError, LockedFileError, UndecodableError) as exc:
            raise ReadingError(exc.code, str(exc)) from exc
    try:
        yield reader
    finally:
        reader.close()


def read(
    data: bytes,
    *,
    filename: str,
    mime_type: str | None = None,
    settings: ReadingSettings | None = None,
    ocr_engine: WordOcr | None = None,
) -> Reading:
    """The whole file read, every page in order."""
    settings = settings or ReadingSettings()
    started = time.perf_counter()
    with open_file(data, filename=filename, mime_type=mime_type, settings=settings, ocr_engine=ocr_engine) as reader:
        pages = [reader.page(n) for n in range(1, reader.facts.page_count + 1)]
        facts = reader.facts
    return Reading(
        reader_version=version_of(facts.mime_type),
        settings=settings,
        facts=facts,
        pages=pages,
        duration_ms=round((time.perf_counter() - started) * 1000),
    )


def ocr_installed() -> bool:
    """Whether the Tesseract binary is on PATH, for a service's health report: without it every scanned page fails."""
    return shutil.which("tesseract") is not None


__all__ = [
    "CHANGED_IN",
    "FORM_FIELDS_HEADING",
    "LOW_CONFIDENCE",
    "MAX_PAGES",
    "MAX_RENDER_PIXELS",
    "MIXED_IMAGE_SHARE",
    "READER_VERSION",
    "Block",
    "Cell",
    "FileFacts",
    "FileReader",
    "FormField",
    "Line",
    "OcrMode",
    "OcrQuality",
    "Page",
    "Reading",
    "ReadingError",
    "ReadingSettings",
    "UnreadPage",
    "Word",
    "WordOcr",
    "ocr_installed",
    "open_file",
    "page_text",
    "read",
    "to_parsed_document",
    "version_for",
    "version_number",
    "version_of",
]
