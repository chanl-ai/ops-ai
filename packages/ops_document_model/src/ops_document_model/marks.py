# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The marks written text carries (links, bold, italic, fields, escaped characters) read into spans, in time that grows
with the length of the text. Everything that is not a whole mark is kept as the words typed. The screen reads the same
way (`apps/console/src/lib/written/inline.ts`): `packages/contracts/field-cases.json` holds the cases both run."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Mapping

# (words, bold, italic, link)
Span = tuple[str, bool, bool, str | None]

_ESCAPABLE = frozenset("\\*_[](){}")
# The only addresses a link may open; another is drawn as its words.
_OPENS = re.compile(r"^(https?://|mailto:)", re.IGNORECASE)
# An escape as written, or a brace left bare; and every mark a plain word can be escaped for.
_WRITTEN = re.compile(r"\\.|\{", re.DOTALL)
_MARKS = re.compile(r"[\\*_\[\]{]")
# What closes a link's words and names its address, which may hold a pair of brackets.
_LINK_END = re.compile(r"\]\(((?:[^\s()]|\([^\s()]*\))+)\)")


# `{name}`: the document's value of that name stands here. Bounded, so a long run of braces costs no more than text.
_FIELD = re.compile(r"\{([a-z][A-Za-z0-9_]{0,39})\}")


class Field(str):
    """The words of a span that is a field: its value as plain text, or the mark as written when there is none."""

    name: str
    missing: bool

    def __new__(cls, name: str, value: str | None) -> Field:
        out = super().__new__(cls, f"{{{name}}}" if value is None else value)
        out.name, out.missing = name, value is None
        return out


class _Closers:
    """Where each mark of one text could close. The text is gone over once for the runs of `*` and `_` and the square
    brackets, and once more for each kind of mark that opens in it. An escaped character and a field's name close
    nothing."""

    def __init__(self, text: str) -> None:
        self.text = text
        # Each run of `*` or `_`: where it starts and how long it is.
        self.marks: dict[str, list[tuple[int, int]]] = {"*": [], "_": []}
        self.brackets: list[int] = []
        self.links: dict[int, re.Match[str] | None] = {}
        self.tables: dict[str, tuple[list[int], list[list[int]]]] = {}
        j = 0
        while j < len(text):
            ch = text[j]
            if ch == "\\":
                j += 2
            elif ch == "{" and (mark := _FIELD.match(text, j)):
                j = mark.end()
            elif ch in "*_":
                run = self._run(j)
                self.marks[ch].append((j, run))
                j += run
            else:
                if ch in "[]":
                    self.brackets.append(j)
                j += 1

    def _run(self, at: int) -> int:
        end = at + 1
        while end < len(self.text) and self.text[end] == self.text[at]:
            end += 1
        return end - at

    def _rest(self, at: int, starts: list[int], found: list[tuple[int, int]]) -> int:
        """How much of its run is left at `at`, looked up: counting it at each mark of a long run would take time that
        grows with the square of the run."""
        k = bisect_right(starts, at) - 1
        if k >= 0 and at < sum(found[k]):
            return sum(found[k]) - at
        return self._run(at)

    def _ends(self, at: int, run: int, inner: bool, mark: str) -> int:
        """Where `mark` closes in the run at `at`, else -1. `inner` says the other emphasis is open inside this one,
        which closes first when both end together."""
        text, size = self.text, len(mark)
        skipped = 3 - size if inner else 0
        if (inner or run != 3 - size) and run >= skipped + size and not text[at - 1].isspace():
            after = text[at + skipped + size : at + skipped + size + 1]
            if mark[0] != "_" or not after.isalnum():
                return at + skipped
        return -1

    def _table(self, mark: str) -> tuple[list[int], list[list[int]]]:
        """Where the runs start, and for each, met with the other emphasis shut or open inside, where `mark` closes."""
        if mark not in self.tables:
            found = self.marks[mark[0]]
            ends = [[-1, -1] for _ in range(len(found) + 1)]
            for k in range(len(found) - 1, -1, -1):
                at, run = found[k]
                for inner in (0, 1):
                    here = self._ends(at, run, bool(inner), mark) if at > 0 else -1
                    ends[k][inner] = here if here >= 0 else ends[k + 1][inner ^ (run == 3 - len(mark))]
            self.tables[mark] = [at for at, _ in found], ends
        return self.tables[mark]

    def emphasis(self, start: int, mark: str) -> int:
        """Where the emphasis opened by `mark` just before `start` closes, else -1."""
        starts, ends = self._table(mark)
        inner = 0
        # The rest of the opening run closes nothing, and may open the other emphasis.
        if self.text.startswith(mark[0], start):
            run = self._rest(start, starts, self.marks[mark[0]])
            inner = int(run == 3 - len(mark))
            start += run
        return ends[bisect_left(starts, start)][inner]

    def link(self, start: int) -> re.Match[str] | None:
        """The end of a link whose words begin at `start`: its `]` and address. None where a `[` comes first."""
        i = bisect_left(self.brackets, start)
        close = self.brackets[i] if i < len(self.brackets) else -1
        if close <= start or self.text[close] != "]":
            return None
        if close not in self.links:
            self.links[close] = _LINK_END.match(self.text, close)
        return self.links[close]


def runs(text: str, bold: bool = False, italic: bool = False, *, fields: Mapping[str, str] | None = None) -> list[Span]:
    """`text` as spans. A field's span holds its value from `fields`, which is never read for marks."""
    out = _read(text, bold, italic, fields or {})
    if "\\" in text and _plain(out) and not _escapes(text, "".join(words for words, *_ in out)):
        return [(text, bold, italic, None)]
    return out


def _plain(spans: list[Span]) -> bool:
    """Whether the spans are words alone: no mark, link or field."""
    return not any(b or i or link or isinstance(words, Field) for words, b, i, link in spans)


def _escapes(text: str, words: str) -> bool:
    """Whether the backslashes of `text`, which holds `words` and no mark, are escapes. The screen escapes a `{`
    always and the other marks only when the words would read otherwise without; any other backslash it keeps as
    typed, and so is it here."""
    written = _WRITTEN.sub(lambda m: "\\{" if m[0] == "{" else "}" if m[0] == "\\}" else m[0], text)
    braced = words.replace("{", "\\{")
    read = _read(braced, False, False, {})
    if _plain(read) and "".join(part for part, *_ in read) == words:
        return written == braced
    return written == _MARKS.sub(r"\\\g<0>", words)


def _read(text: str, bold: bool, italic: bool, fields: Mapping[str, str]) -> list[Span]:
    closers = _Closers(text)
    out: list[Span] = []
    plain = i = 0

    def take(spans: list[Span], after: int) -> None:
        nonlocal plain, i
        if i > plain:
            out.append((text[plain:i], bold, italic, None))
        out.extend(spans)
        plain = i = after

    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] in _ESCAPABLE:
            take([(text[i + 1], bold, italic, None)], i + 2)
            continue
        if ch == "{" and (mark := _FIELD.match(text, i)):
            take([(Field(mark[1], fields.get(mark[1])), bold, italic, None)], mark.end())
            continue
        if ch == "[" and (end := closers.link(i + 1)):
            url = end[1]
            link = url if _OPENS.match(url) else None
            label = _read(text[i + 1 : end.start()], bold, italic, fields)
            take([(words, b, s, link) for words, b, s, _ in label], end.end())
            continue
        if ch in "*_":
            # Two of the character are bold, one is italic; neither opens inside its own kind.
            marker = ch * 2 if not bold and text.startswith(ch, i + 1) else "" if italic else ch
            start = i + len(marker)
            opens = marker and start < len(text) and not text[start].isspace()
            if opens and (ch != "_" or i == 0 or not text[i - 1].isalnum()):
                close = closers.emphasis(start, marker)
                if close >= 0:
                    strong = len(marker) == 2
                    take(_read(text[start:close], bold or strong, italic or not strong, fields), close + len(marker))
                    continue
        i += 1
    take([], len(text))
    return out
