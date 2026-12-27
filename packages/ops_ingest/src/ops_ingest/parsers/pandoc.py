# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""OpenDocument text (.odt) and rich text (.rtf), turned into HTML by the pandoc program and read by the HTML reader.

HTML and not Word: pandoc's Word writer fetches every picture a file links to, so an uploaded file could make the
server ask any address for it. Its HTML writer copies the link and asks nobody."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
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


class PandocMissingError(RuntimeError):
    """The pandoc program is not on this machine; documents-service's image carries it."""


def convert(data: bytes, fmt: str, to: str, *, timeout_s: float = TIMEOUT_S) -> str:
    """The file as pandoc writes it in `to`. Raises `subprocess.SubprocessError` when it cannot be opened in time."""
    binary = shutil.which("pandoc")
    if binary is None:
        raise PandocMissingError("pandoc is not installed; documents-service's image carries it")
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / f"in.{fmt}"
        src.write_bytes(data)
        done = subprocess.run(
            [binary, str(src), "-f", fmt, "-t", to, "--wrap=none"],
            capture_output=True, encoding="utf-8", timeout=timeout_s, check=True,
        )  # fmt: skip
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
    doc = parse_html(html, filename=filename, clean=False, parsing=parsing, fields=fields)
    doc.source.mime_type, doc.source.size_bytes = mime_type, len(data)
    return doc
