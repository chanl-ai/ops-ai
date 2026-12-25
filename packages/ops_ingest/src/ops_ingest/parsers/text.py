# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Plain text and Markdown. A list keeps one line per item in both. In Markdown, headings (`#`, or a line underlined
with `=` or `-`) open sections, pipe tables become tables and a fenced code block is kept whole, so a `#` comment
inside it opens nothing."""

from __future__ import annotations

import re

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# A heading written as a line of text with a line of = (level 1) or - (level 2) under it.
_UNDERLINE = re.compile(r"^(=+|-{2,})\s*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_LIST_ITEM = re.compile(r"^\s*([-*+\u2022]|\d{1,9}[.)])\s+\S")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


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
    text = decode(data).replace("\r\n", "\n")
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
