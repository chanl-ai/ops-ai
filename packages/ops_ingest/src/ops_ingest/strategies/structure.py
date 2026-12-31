# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`structure`: one chunk per section; a section over `size` splits at sentence ends with `overlap`.

Headings are not part of a chunk's text. They travel in `section_path`, and `context_headers` adds
them to what is indexed after splitting, so overlap never carries a heading into the next chunk.

With `join_sections`, neighbouring sections that share a heading and fit in `size` together are one chunk. Its
`section_path` is what their headings share, and every other heading leads its own words in the text: a figure is read
with the plan it belongs to, and an answer with its question. Two sheets of a workbook, or two chapters, share none and
stay apart, because a citation names one section. So does a page read into a section of its own, because a citation
names its page.
"""

from __future__ import annotations

from ops_ingest.models import Chunk, ParsedDocument, Section
from ops_ingest.strategies.base import SplitContext, last_page, pack_with_pages, section_text, section_words


def split_section(section: Section, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    text = section_text(section, include_tables=include_tables)
    if not text.strip():
        return []
    return [
        Chunk(index=0, text=p, indexed_text=p, section_path=list(section.heading_path), page=page, page_end=end)
        for p, page, end in pack_with_pages(section_words(section, include_tables=include_tables), text, ctx)
    ]


def split_structure(document: ParsedDocument, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    if ctx.settings.join_sections:
        return _split_joined(document, ctx, include_tables=include_tables)
    chunks: list[Chunk] = []
    for section in document.sections:
        chunks.extend(split_section(section, ctx, include_tables=include_tables))
    return chunks


def _shared(a: list[str], b: list[str]) -> list[str]:
    """The headings two paths start with."""
    same = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    return a[:same]


def _joined(run: list[Section], *, include_tables: bool) -> Chunk:
    """`run` as one chunk, labelled with the headings its sections share."""
    label = run[0].heading_path
    for section in run[1:]:
        label = _shared(label, section.heading_path)
    lines: list[str] = []
    said = label
    for section in run:
        path = section.heading_path
        lines += [*path[len(_shared(said, path)) :], section_text(section, include_tables=include_tables)]
        said = path
    text = "\n".join(lines)
    pages = [page for s in run for _, page in section_words(s, include_tables=include_tables)]
    return Chunk(
        index=0, text=text, indexed_text=text, section_path=list(label), page=pages[0], page_end=last_page(pages)
    )


def _related(run: list[Section], section: Section) -> bool:
    """Whether `section` may join `run`: they start with the same heading, or the run opens with words under none.
    A page that starts a section with no heading of its own, as a described slide or a scanned page does, stays apart,
    and so does what follows an unheaded page: nothing in the text would say which page the words are on."""
    if not run:
        return True
    unheaded = not run[0].heading_path
    if section.page != run[-1].page and (unheaded or section.heading_path == run[-1].heading_path):
        return False
    return unheaded or run[0].heading_path[:1] == section.heading_path[:1]


def _over(run: list[Section], section: Section) -> int:
    """Where in `run` the sections `section` sits under begin, those at its end; `len(run)` when there are none."""
    at = len(run)
    while (
        at and run[at - 1].heading_path == section.heading_path[: len(run[at - 1].heading_path)] != section.heading_path
    ):
        at -= 1
    return at


def _split_joined(document: ParsedDocument, ctx: SplitContext, *, include_tables: bool) -> list[Chunk]:
    def fits(run: list[Section]) -> bool:
        return ctx.count(_joined(run, include_tables=include_tables).text) <= ctx.settings.size

    chunks: list[Chunk] = []
    run: list[Section] = []
    for section in document.sections:
        if not section_text(section, include_tables=include_tables).strip():
            continue
        if _related(run, section) and fits([*run, section]):
            run.append(section)
            continue
        # The words under a parent heading say what its sub-sections hold, as the row of plan names over a price list
        # does, so they go with the first of them.
        at = _over(run, section)
        if not 0 < at < len(run) or not fits([*run[at:], section]):
            at = len(run)
        if run[:at]:
            chunks.append(_joined(run[:at], include_tables=include_tables))
        run = [*run[at:], section]
        if not fits(run):
            chunks.extend(split_section(section, ctx, include_tables=include_tables))
            run = []
    if run:
        chunks.append(_joined(run, include_tables=include_tables))
    return chunks
