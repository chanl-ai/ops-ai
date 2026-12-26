"""Lines repeated across a site: a footer the furniture rules missed, a disclaimer bar, a cookie line in plain text.
Each item keeps a short digest of each line of its paragraphs (a list is one paragraph with a line per item, judged
without its marker); a line found on more than half of a source's pages (with at least three pages) is dropped from
every page before splitting. Counted after each sync of the source."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Collection, Iterable

from ops_ingest import ParsedDocument
from ops_ingest.dedupe import normalise_text
from ops_ingest.models import Block, Paragraph, Section
from ops_ingest.strategies.clean import unmarked

# Lines shorter than this are headings or labels, and longer ones are content; neither is site furniture.
MIN_CHARS, MAX_CHARS = 20, 300
MIN_PAGES = 3
# The rule by which a page's lines are read and dropped (`lines_of`, `without`). Name a new one when it changes: the
# pages of sources that drop repeated lines are then split again from their kept readings (`source_settings.index_key`).
RULE = "line in a list"


def line_digest(text: str) -> str | None:
    norm = normalise_text(text).lower()
    if not MIN_CHARS <= len(norm) <= MAX_CHARS:
        return None
    return hashlib.sha256(norm.encode()).hexdigest()[:12]


def _digests(text: str) -> list[str | None]:
    """The digest of each line of a paragraph, a list item's without its marker."""
    return [line_digest(unmarked(line)) for line in text.split("\n")]


def kept_lines(text: str, lines: Collection[str]) -> str:
    """A paragraph's text without its lines that are among `lines`; empty when none is left."""
    if not lines:
        return text
    rows = text.split("\n")
    return "\n".join(row for row, digest in zip(rows, _digests(text), strict=True) if digest not in lines)


def lines_of(doc: ParsedDocument) -> list[str]:
    """The digests of the lines of the document's paragraphs a site could repeat, once each."""
    found = (d for s in doc.sections for b in s.blocks if isinstance(b, Paragraph) for d in _digests(b.text))
    return sorted({d for d in found if d})


def repeated(pages: Iterable[list[str] | None]) -> list[str]:
    """The lines on more than half of the pages, when there are at least MIN_PAGES."""
    every = [set(p or []) for p in pages]
    if len(every) < MIN_PAGES:
        return []
    counts = Counter(d for page in every for d in page)
    return sorted(d for d, n in counts.items() if n * 2 > len(every))


def without(doc: ParsedDocument, lines: set[str]) -> ParsedDocument:
    """The document with its repeated lines dropped, counted as removed."""
    if not lines:
        return doc
    removed = 0
    sections: list[Section] = []
    for section in doc.sections:
        blocks: list[Block] = []
        for block in section.blocks:
            if isinstance(block, Paragraph):
                left = kept_lines(block.text, lines)
                removed += len(block.text) - len(left)
                if not left:
                    continue
                blocks.append(block if left == block.text else block.model_copy(update={"text": left}))
                continue
            blocks.append(block)
        sections.append(section.model_copy(update={"blocks": blocks}))
    return doc.model_copy(update={"sections": sections, "removed_chars": doc.removed_chars + removed})
