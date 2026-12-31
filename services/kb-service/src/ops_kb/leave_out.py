"""Text a person left out of a source: a heading, a paragraph, a list item or a table, dropped wherever the source's
documents hold the same words, before splitting. It is kept as the words themselves, so it still applies after a page is
read again, and it is found by them alone: spacing, line breaks, letter case and list markers do not count. What stands
under a heading left out stays, under the headings above it."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ops_ingest import ParsedDocument
from ops_ingest.dedupe import normalise_text
from ops_ingest.models import Block, Paragraph, Section
from ops_ingest.strategies.clean import dropped_line, unmarked, without_tags

# The most texts one source leaves out, and the longest of them.
MOST, LONGEST = 200, 10_000


def words(text: str) -> str:
    """What two texts are compared by."""
    return normalise_text(" ".join(unmarked(line) for line in text.split("\n"))).lower()


class LeaveOut:
    """The texts a source leaves out, ready to compare with its documents'."""

    def __init__(self, texts: Iterable[str]) -> None:
        self._texts = {key: text for text in texts if (key := words(text))}
        self._longest = max(map(len, self._texts), default=0)

    def __bool__(self) -> bool:
        return bool(self._texts)

    def named(self, text: str) -> str | None:
        """The text as it was saved, when `text` is one of those left out."""
        return self._texts.get(words(text))

    def lines(self, rows: Sequence[str | None]) -> dict[int, int]:
        """The lines of a paragraph to drop, each with the line its text starts on: every run of lines that together
        hold one of the texts, the longest first. None stands for a line another rule dropped, which is passed over."""
        out: dict[int, int] = {}
        if not self._texts:
            return out
        kept = [(n, key) for n, row in enumerate(rows) if row is not None and (key := words(row))]
        at = 0
        while at < len(kept):
            so_far, end = "", at
            for i in range(at, len(kept)):
                so_far = f"{so_far} {kept[i][1]}" if so_far else kept[i][1]
                if len(so_far) > self._longest:
                    break
                if so_far in self._texts:
                    end = i + 1
            out.update((n, kept[at][0]) for n, _ in kept[at:end])
            at = max(end, at + 1)
        return out


def boilerplate_lines(rows: Sequence[str]) -> list[bool]:
    """Which lines of a paragraph the split's clean step drops. It is judged whole as well as by line: markup may open
    on one line and close on another."""
    if dropped_line("\n".join(rows)):
        return [True] * len(rows)
    return [bool(without_tags(row)) and dropped_line(row) for row in rows]


def without_left_out(doc: ParsedDocument, left_out: LeaveOut, *, boilerplate: bool) -> ParsedDocument:
    """The document without the texts left out, counted as removed. With `boilerplate` the lines the split's clean step
    will drop are passed over, so a text is found as the document view showed it."""
    if not left_out:
        return doc
    removed = 0
    sections: list[Section] = []
    for section in doc.sections:
        blocks: list[Block] = []
        for block in section.blocks:
            if not isinstance(block, Paragraph):
                table = "\n".join(" | ".join(row) for row in [block.headers, *block.rows])
                if left_out.named(table) is None:
                    blocks.append(block)
                else:
                    removed += len(table)
                continue
            rows = block.text.split("\n")
            gone = boilerplate_lines(rows) if boilerplate else [False] * len(rows)
            out = left_out.lines([None if g else row for row, g in zip(rows, gone, strict=True)])
            left = "\n".join(row for n, row in enumerate(rows) if n not in out)
            removed += len(block.text) - len(left)
            if left.strip():
                blocks.append(block if left == block.text else block.model_copy(update={"text": left}))
        path = [h for h in section.heading_path if left_out.named(h) is None]
        if section.heading_path and left_out.named(section.heading_path[-1]) is not None:
            removed += len(section.heading_path[-1])
            if not blocks:
                continue
        sections.append(section.model_copy(update={"blocks": blocks, "heading_path": path}))
    return doc.model_copy(update={"sections": sections, "removed_chars": doc.removed_chars + removed})
