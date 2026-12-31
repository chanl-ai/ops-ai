# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Plain text and Markdown. A list keeps one line per item in both. In Markdown, headings (`#`, or a line underlined
with `=` or `-`) open sections, pipe tables become tables and a fenced code block is kept whole, so a `#` comment
inside it opens nothing."""

from __future__ import annotations

import codecs
import re
from typing import Literal

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder

# A byte order mark names the character set outright.
_BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"))
# `<meta charset="x">`, `content="text/html; charset=x"` or `<?xml encoding="x"?>`, looked for where a browser looks.
_DECLARED = re.compile(
    rb"""<meta[^>]{0,200}?charset\s*=\s*["']?\s*([\w.:-]+)|<\?xml[^>]{0,100}?encoding\s*=\s*["']([\w.:-]+)""", re.I
)
_DECLARED_WITHIN = 4096
# Bytes no text file holds (tab, line breaks and form feed are text). More than this share of them is not text.
_CONTROL = bytes(b for b in range(32) if b not in (9, 10, 12, 13))
_CONTROL_SHARE = 0.01
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# A heading written as a line of text with a line of = (level 1) or - (level 2) under it.
_UNDERLINE = re.compile(r"^(=+|-{2,})\s*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_LIST_ITEM = re.compile(r"^\s*([-*+\u2022]|\d{1,9}[.)])\s+\S")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


class UndecodableError(ValueError):
    """Bytes under a text file's name that are not text in any character set the file could be in."""

    code: Literal["unreadable_file"] = "unreadable_file"


def _declared(data: bytes) -> str | None:
    """The character set an HTML or XML file says it is in, when Python knows it."""
    found = _DECLARED.search(data[:_DECLARED_WITHIN])
    if found is None:
        return None
    try:
        return codecs.lookup((found.group(1) or found.group(2)).decode("ascii")).name
    except LookupError:
        return None


def decode(data: bytes) -> str:
    """Any bytes as text, never refused: UTF-8, else Latin-1. For readers whose callers expect no decoding error (a
    CSV's); a text or HTML file is read with `decode_text`."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def decode_text(data: bytes, *, filename: str) -> str:
    """A text or HTML file's text: UTF-8, else the character set the file declares, else Windows-1252, which is what
    an editor that names none writes. Bytes that are not text (too many control bytes) raise `UndecodableError`:
    Latin-1 accepts any byte, so reading them with it indexed noise and told nobody."""
    for bom, codec in _BOMS:
        if data.startswith(bom):
            return _strict(data, codec, filename)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    control = sum(data.count(byte) for byte in _CONTROL)
    if control <= len(data) * _CONTROL_SHARE:
        # Latin-1 last: it reads the few bytes Windows-1252 leaves undefined, as it always has.
        for codec in dict.fromkeys(c for c in (_declared(data), "cp1252", "latin-1") if c):
            try:
                return data.decode(codec)
            except UnicodeDecodeError:
                continue
    raise UndecodableError(
        f"{filename} is not text in UTF-8 or in the character set it declares, so it could not be decoded. "
        "Save it as UTF-8 and upload it again."
    )


def _strict(data: bytes, codec: str, filename: str) -> str:
    try:
        return data.decode(codec)
    except UnicodeDecodeError as e:
        raise UndecodableError(f"{filename} could not be decoded as {codec}, the character set it starts as.") from e


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_text(
    data: bytes,
    *,
    filename: str,
    mime_type: str = "text/plain",
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
) -> ParsedDocument:
    parsing = parsing or ParsingSettings()
    text = decode_text(data, filename=filename).replace("\r\n", "\n")
    markdown = mime_type == "text/markdown" or filename.lower().endswith((".md", ".markdown"))
    builder = DocumentBuilder()
    lines = text.split("\n")
    # The lines of the paragraph being read: a list item starts a line, any other line runs on from the one before.
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            builder.paragraph("\n".join(paragraph))
            paragraph.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        text = line.strip()
        after = lines[i + 1] if i + 1 < len(lines) else ""
        heading = _HEADING.match(line) if markdown else None
        fence = _FENCE.match(line) if markdown else None
        if heading:
            flush()
            builder.heading(heading.group(2), len(heading.group(1)))
        elif fence:
            flush()
            end = next((n for n in range(i + 1, len(lines)) if lines[n].strip().startswith(fence.group(1))), len(lines))
            builder.paragraph("\n".join(lines[i + 1 : end]).strip("\n"))
            i = end
        elif markdown and "|" in line and _TABLE_RULE.match(after.strip()):
            flush()
            headers = _cells(line)
            rows: list[list[str]] = []
            i += 2
            while i < len(lines) and "|" in lines[i]:
                rows.append(_cells(lines[i]))
                i += 1
            builder.table(headers, rows, keep_as_table=parsing.tables)
            continue
        elif not text:
            flush()
        elif markdown and not paragraph and not _LIST_ITEM.match(line) and _UNDERLINE.match(after):
            builder.heading(text, 1 if after.startswith("=") else 2)
            i += 1
        elif markdown and _RULE.match(line):
            flush()
        elif _LIST_ITEM.match(line):
            paragraph.append(line.rstrip().expandtabs(2))
        elif paragraph:
            paragraph[-1] = f"{paragraph[-1]} {text}"
        else:
            paragraph.append(text)
        i += 1
    flush()

    source = SourceMetadata(
        filename=filename,
        mime_type="text/markdown" if markdown else mime_type,
        size_bytes=len(data),
        fields=fields or {},
    )
    return builder.build(title=None, source=source)
