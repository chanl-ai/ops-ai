# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Parsers turn a file's bytes into one `ParsedDocument`, whatever the format. PDFs and scanned images are read by
`ops_ingest.reading`, the one reader of page layouts and OCR, and handed back in the same shape."""

from __future__ import annotations

import io
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import Literal

from ops_ingest.models import ParsedDocument, ParsingSettings
from ops_ingest.parsers.builder import LockedFileError, UnreadableFileError
from ops_ingest.parsers.docx import DOCX_MIME, parse_docx
from ops_ingest.parsers.email import EMAIL_MIME, parse_email
from ops_ingest.parsers.html import parse_html
from ops_ingest.parsers.ocr import OcrUnavailableError, WordOcr
from ops_ingest.parsers.pandoc import ODT_MIME, PANDOC_FORMATS, RTF_MIME, PandocMissingError, parse_with_pandoc
from ops_ingest.parsers.pptx import PPTX_MIME, parse_pptx
from ops_ingest.parsers.spreadsheet import XLSX_MIME, parse_csv, parse_xlsx
from ops_ingest.parsers.text import parse_text

#: Spec 1.9: larger files fail with `too_large`.
MAX_FILE_BYTES = 50 * 1024 * 1024

_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".docx": DOCX_MIME,
    ".xlsx": XLSX_MIME,
    ".pptx": PPTX_MIME,
    ".odt": ODT_MIME,
    ".rtf": RTF_MIME,
    ".csv": "text/csv",
    ".eml": EMAIL_MIME,
    ".html": "text/html",
    ".htm": "text/html",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".docm": "application/vnd.ms-word.document.macroenabled.12",
    ".xlsm": "application/vnd.ms-excel.sheet.macroenabled.12",
    ".pptm": "application/vnd.ms-powerpoint.presentation.macroenabled.12",
}

# A macro-enabled Office file is the same package as its plain twin with a different main part type and a macro
# part nobody runs here. Each maps to the plain format it is read as, with the two content types swapped.
_MACRO_TWINS = {
    "application/vnd.ms-word.document.macroenabled.12": (
        DOCX_MIME,
        b"application/vnd.ms-word.document.macroEnabled.main+xml",
        b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ),
    "application/vnd.ms-excel.sheet.macroenabled.12": (
        XLSX_MIME,
        b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
        b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    ),
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": (
        PPTX_MIME,
        b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
        b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ),
}
# Word, Excel and PowerPoint files saved with a password are not zips: they are OLE compound files whose
# `EncryptedPackage` stream holds the encrypted zip. A renamed old binary file has the signature but no such stream.
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_PACKAGE = "EncryptedPackage".encode("utf-16-le")
_OFFICE_ZIPS = ("application/vnd.openxmlformats-officedocument.", *_MACRO_TWINS)
_READABLE = "PDF, Word, OpenDocument text, RTF, Excel, PowerPoint, CSV, HTML, Markdown, plain text or an image"


class UnsupportedFormatError(ValueError):
    code: Literal["unsupported_format", "legacy_format"] = "unsupported_format"


class LegacyFormatError(UnsupportedFormatError):
    """An old binary Office file or a Keynote deck: no reader here, but a person can re-save it in a format with
    one, so the message says how."""

    code = "legacy_format"


# Old formats by extension and by type, each with the format to re-save it as.
_LEGACY_EXTENSIONS = {
    ".ppt": ".pptx",
    ".pps": ".pptx",
    ".key": ".pptx",
    ".xls": ".xlsx",
    ".doc": ".docx",
    # An Outlook message file: Outlook saves the same message as .eml.
    ".msg": ".eml",
}
_LEGACY_MIMES = {
    "application/vnd.ms-powerpoint": ".pptx",
    "application/vnd.apple.keynote": ".pptx",
    "application/x-iwork-keynote-sffkey": ".pptx",
    "application/vnd.ms-excel": ".xlsx",
    "application/msword": ".docx",
    "application/vnd.ms-outlook": ".eml",
}


def _refuse_legacy(filename: str, mime: str | None) -> None:
    save_as = _LEGACY_MIMES.get(mime or "") or _LEGACY_EXTENSIONS.get(PurePosixPath(filename).suffix.lower())
    if save_as:
        raise LegacyFormatError(
            f"{filename} is in an older format that cannot be read. Save it as {save_as} and upload it again."
        )


class TooLargeError(ValueError):
    code = "too_large"


def detect_mime(filename: str, mime_type: str | None = None) -> str:
    if mime_type and mime_type != "application/octet-stream":
        given = mime_type.split(";")[0].strip().lower()
        _refuse_legacy(filename, given)
        return given
    mime = _BY_EXTENSION.get(PurePosixPath(filename).suffix.lower())
    if mime is None:
        _refuse_legacy(filename, None)
        raise UnsupportedFormatError(f"{filename} is a type of file that cannot be read. Upload a {_READABLE} file.")
    return mime


def _plain_twin(data: bytes, mime: str) -> tuple[bytes, str]:
    """A macro-enabled Office file rewritten as its plain twin, so the plain reader opens it; other files as given."""
    twin = _MACRO_TWINS.get(mime)
    if twin is None:
        return data, mime
    plain, macro_type, plain_type = twin
    out = io.BytesIO()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for item in src.infolist():
                body = src.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    body = body.replace(macro_type, plain_type)
                z.writestr(item, body)
    except (zipfile.BadZipFile, zlib.error):
        return data, plain  # the plain reader refuses it in its own words
    return out.getvalue(), plain


def parse(
    data: bytes,
    *,
    filename: str,
    mime_type: str | None = None,
    parsing: ParsingSettings | None = None,
    clean: bool = False,
    fields: dict[str, str] | None = None,
    ocr_engine: WordOcr | None = None,
    mark: bool = False,
) -> ParsedDocument:
    """Parse a file. `clean` is the `clean` ingestion strategy: page furniture is removed from HTML. `mark` keeps
    HTML furniture and marks it on each block instead, for the shared reading."""
    if len(data) > MAX_FILE_BYTES:
        raise TooLargeError(f"{filename} is {len(data)} bytes; the limit is {MAX_FILE_BYTES}")
    parsing = parsing or ParsingSettings()
    mime = detect_mime(filename, mime_type)
    if mime.startswith(_OFFICE_ZIPS) and data.startswith(_OLE_SIGNATURE) and _ENCRYPTED_PACKAGE in data:
        raise LockedFileError(filename)
    data, mime = _plain_twin(data, mime)
    match mime:
        case "application/pdf" | "image/png" | "image/jpeg" | "image/tiff":
            return _read(data, filename=filename, mime=mime, parsing=parsing, fields=fields, ocr_engine=ocr_engine)
        case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            return parse_docx(data, filename=filename, parsing=parsing, fields=fields)
        case "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return parse_xlsx(data, filename=filename, parsing=parsing, fields=fields)
        case "application/vnd.openxmlformats-officedocument.presentationml.presentation":
            return parse_pptx(data, filename=filename, parsing=parsing, fields=fields)
        case "text/csv":
            return parse_csv(data, filename=filename, parsing=parsing, fields=fields)
        case "message/rfc822":
            return parse_email(data, filename=filename, parsing=parsing, fields=fields, clean=clean, mark=mark)
        case "text/html" | "application/xhtml+xml":
            return parse_html(data, filename=filename, clean=clean, parsing=parsing, fields=fields, mark=mark)
        case "text/plain" | "text/markdown":
            return parse_text(data, filename=filename, mime_type=mime, parsing=parsing, fields=fields)
        case _ if mime in PANDOC_FORMATS:
            try:
                return parse_with_pandoc(data, filename=filename, mime_type=mime, parsing=parsing, fields=fields)
            except PandocMissingError as exc:
                raise UnsupportedFormatError(f"{filename} cannot be read here: {exc}") from exc
        case _:
            raise UnsupportedFormatError(
                f"{filename} is a type of file that cannot be read ({mime}). Upload a {_READABLE} file."
            )


def _read(
    data: bytes,
    *,
    filename: str,
    mime: str,
    parsing: ParsingSettings,
    fields: dict[str, str] | None,
    ocr_engine: WordOcr | None,
) -> ParsedDocument:
    # Imported here: the reader reads other formats through `parse`, so it imports this module.
    from ops_ingest.reading import ReadingError, ReadingSettings, read, to_parsed_document  # noqa: PLC0415

    settings = ReadingSettings(ocr="auto" if parsing.ocr else "off")
    try:
        reading = read(data, filename=filename, mime_type=mime, settings=settings, ocr_engine=ocr_engine)
    except ReadingError as e:
        if e.code == "ocr_unavailable":
            raise OcrUnavailableError(str(e)) from e
        raise
    return to_parsed_document(reading, fields=fields, keep_tables=parsing.tables)


__all__ = [
    "MAX_FILE_BYTES",
    "LegacyFormatError",
    "LockedFileError",
    "OcrUnavailableError",
    "TooLargeError",
    "UnreadableFileError",
    "UnsupportedFormatError",
    "detect_mime",
    "parse",
    "parse_csv",
    "parse_docx",
    "parse_email",
    "parse_html",
    "parse_pptx",
    "parse_text",
    "parse_xlsx",
]
