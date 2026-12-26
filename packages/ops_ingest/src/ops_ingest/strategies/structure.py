# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`structure`: one chunk per section; a section over `size` splits at sentence ends with `overlap`.

Headings are not part of a chunk's text. They travel in `section_path`, and `context_headers` adds
them to what is indexed after splitting, so overlap never carries a heading into the next chunk.
"""

from __future__ import annotations

from ops_ingest.models import Chunk, ParsedDocument, Section
from ops_ingest.strategies.base import SplitContext, pack_with_pages, section_text, section_words


def split_section(section: Section, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    text = section_text(section, include_tables=include_tables)
    if not text.strip():
        return []
    return [
        Chunk(index=0, text=p, indexed_text=p, section_path=list(section.heading_path), page=page, page_end=end)
        for p, page, end in pack_with_pages(section_words(section, include_tables=include_tables), text, ctx)
    ]


def split_structure(document: ParsedDocument, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section in document.sections:
        chunks.extend(split_section(section, ctx, include_tables=include_tables))
    return chunks
