# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`fixed`: equal windows of `size` tokens stepping by `size - overlap`, ignoring headings.

Windows are cut at word boundaries. Each chunk records the section and page its first word came from, and the page
of its last. A window that runs over a heading still has that one label, so what is indexed for it also carries the
headings of every section it holds words of (`headings_over`); its `text` stays the words of the window alone.
"""

from __future__ import annotations

from ops_ingest.models import Chunk, ParsedDocument
from ops_ingest.strategies.base import SplitContext, headings_over, last_page, section_words


def split_fixed(document: ParsedDocument, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    words: list[tuple[str, int, int | None]] = []  # (word, section index, page)
    for i, section in enumerate(document.sections):
        words.extend((w, i, page) for w, page in section_words(section, include_tables=include_tables))
    if not words:
        return []

    size, overlap = ctx.settings.size, ctx.settings.overlap
    chunks: list[Chunk] = []
    start = 0
    while start < len(words):
        end = start
        while end < len(words) and (
            end == start or ctx.count(" ".join(w for w, _, _ in words[start : end + 1])) <= size
        ):
            end += 1
        text = " ".join(w for w, _, _ in words[start:end])
        _, at, page = words[start]
        section = document.sections[at]
        covered = [document.sections[i] for i in dict.fromkeys(i for _, i, _ in words[start:end])]
        # With context headers on, the first section's headings are added with the title after the split.
        named = covered[1:] if ctx.uses("context_headers") else covered
        seen = section.heading_path if ctx.uses("context_headers") else []
        headings = headings_over(named, seen)
        indexed = "\n".join([*headings, "", text]) if headings else text
        chunks.append(
            Chunk(
                index=0,
                text=text,
                indexed_text=indexed,
                section_path=list(section.heading_path),
                page=page,
                page_end=last_page([p for _, _, p in words[start:end]]),
            )
        )
        if end >= len(words):
            break
        # Step back by `overlap` tokens, always moving forward by at least one word.
        back = end
        while back > start + 1 and ctx.count(" ".join(w for w, _, _ in words[back - 1 : end])) <= overlap:
            back -= 1
        start = back
    return chunks
