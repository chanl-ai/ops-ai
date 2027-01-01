# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""OpenDocument text (.odt) and rich text (.rtf), turned into HTML by the pandoc program and read by the HTML reader.

HTML and not Word: pandoc's Word writer fetches every picture a file links to, so an uploaded file could make the
server ask any address for it. Its HTML writer copies the link and asks nobody."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path

from bs4 import BeautifulSoup

from ops_ingest.models import ParsedDocument, ParsingSettings
from ops_ingest.parsers.builder import UnreadableFileError
from ops_ingest.parsers.html import parse_html

ODT_MIME = "application/vnd.oasis.opendocument.text"
RTF_MIME = "application/rtf"
#: The types read here, each with pandoc's name for the format and the words for a file that does not open.
PANDOC_FORMATS = {
    ODT_MIME: ("odt", "an OpenDocument text"),
    RTF_MIME: ("rtf", "a rich text"),
    "application/x-rtf": ("rtf", "a rich text"),
    "text/rtf": ("rtf", "a rich text"),
}
TIMEOUT_S = 60.0
_TABLE_ATTRIBUTES = ("rowspan", "colspan", "start")
_HEADER_ROWS = re.compile(rb"</?table:table-header-rows\b[^>]*>")
#: A Markdown table whose header cells are all empty: the empty row, the line under it, the first row.
_EMPTY_HEADER = re.compile(r"^\|(?: *\|)+\n(\|(?:[ :-]+\|)+)\n(\|.*\|)$", re.MULTILINE)


class PandocMissingError(RuntimeError):
    """The pandoc program is not on this machine; documents-service's image carries it."""


def _header_rows_kept(data: bytes) -> bytes:
    """The OpenDocument file with each table's header rows among its other rows. Older releases of pandoc, Ubuntu
    24.04's among them, skip a header row; `parse_html` and `convert` take the first row of a table with none as one."""
    out = io.BytesIO()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for item in src.infolist():
                part = src.read(item)
                z.writestr(item, _HEADER_ROWS.sub(b"", part) if item.filename == "content.xml" else part)
    except (zipfile.BadZipFile, zlib.error, RuntimeError):
        # Damaged or locked with a password: pandoc refuses it.
        return data
    return out.getvalue()


def convert(data: bytes, fmt: str, to: str, *, timeout_s: float = TIMEOUT_S) -> str:
    """The file as pandoc writes it in `to`. Raises `subprocess.SubprocessError` when it cannot be opened in time."""
    binary = shutil.which("pandoc")
    if binary is None:
        raise PandocMissingError("pandoc is not installed; documents-service's image carries it")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / f"in.{fmt}"
        src.write_bytes(_header_rows_kept(data) if fmt == "odt" else data)
        done = subprocess.run(
            [binary, str(src), "-f", fmt, "-t", to, "--wrap=none"],
            capture_output=True, encoding="utf-8", timeout=timeout_s, check=True,
        )  # fmt: skip
    if fmt == "odt" and to == "gfm":
        return _EMPTY_HEADER.sub(r"\2\n\1", done.stdout)
    return done.stdout


def _plain(html: str) -> bytes:
    """The HTML without the ids and classes pandoc adds. It names each heading's id after its words, and the HTML
    reader takes an id such as `cookie-policy` for a cookie banner's."""
    soup = BeautifulSoup(html, "html.parser")
    for back in soup.find_all("a", class_="footnote-back"):
        back.decompose()
    for tag in soup.find_all(True):
        tag.attrs = {k: v for k, v in tag.attrs.items() if k in _TABLE_ATTRIBUTES}
    return str(soup).encode()


def parse_with_pandoc(
    data: bytes,
    *,
    filename: str,
    mime_type: str,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
) -> ParsedDocument:
    fmt, kind = PANDOC_FORMATS[mime_type]
    try:
        html = _plain(convert(data, fmt, "html"))
    except subprocess.SubprocessError as exc:
        raise UnreadableFileError(filename, kind) from exc
    doc = parse_html(html, filename=filename, clean=False, parsing=parsing, fields=fields, page=False)
    doc.source.mime_type, doc.source.size_bytes = mime_type, len(data)
    return doc
