# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""An item's text for the document view: documents-service's reading of the item's file, after the source's cleaning,
grouped into sections by its titles and headings, each paragraph and table keeping its place on the page so the view
can highlight it on the original and select it from there. Built from the reading alone; the item's pieces are not
read, since a piece keeps only its page."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from typing import Literal, NamedTuple

from ops_ingest.reading.models import NOT_DESCRIBED, Cell
from ops_ingest.reading.parsed import cleaned_out, table_rows, unread_sheet
from ops_kb.leave_out import LONGEST, LeaveOut, boilerplate_lines
from ops_kb.repeats import kept_lines
from ops_kb.source_settings import Cleaning
from ops_service_kit import narrow
from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import json_list, json_object

# Why cleaning removed a piece of a document: page furniture, outside the page's main content, a line repeated across
# the site, a short boilerplate line (a share link, a copyright notice), a text a person left out of the source, or
# sample data AI cleaning found in a picture of a screen, which only a preview that asks the model shows.
RemovalRule = Literal["furniture", "outside_main", "repeated_line", "boilerplate", "left_out", "sample_data"]
# How a previewed chunk differs from the chunks the document has.
ChunkChange = Literal["new", "shorter", "changed"]

# Sent when there is nothing to show beside the original.
NO_FILE = "This document has no file, so only what was indexed can be shown."
NOT_READ_YET = "The file is still being read; its text appears here when the reading ends."
NO_READING = "The file's reading could not be had just now; try again in a minute."

# A paragraph ending without one of these runs on into the next page's first paragraph when that one starts in lower
# case; a reading has no mark for it, and a page-final phone number, link or label ends without one too.
_FINISHED = re.compile(r"[.!?:;][\"'\u201d\u2019)\]]*$")


class Cleaned(NamedTuple):
    """What cleaning left of a block, and what it removed from it. `dropped`: nothing is left to show."""

    text: str
    dropped: bool
    removed: list[tuple[RemovalRule, str]]


def cleaner(
    cleaning: Cleaning, pages: list[Json], *, repeats: Collection[str] = (), boilerplate: bool = False
) -> Callable[[Json], Cleaned]:
    """Every cleaning step on one block, with the rule that removed each part, so the count, the text shown and a
    preview match what is indexed: page furniture when the source drops it, anything outside the main element when the
    source keeps only the main content and the file has one, the lines of a paragraph that are among the source's
    `repeats` (the digests of the lines repeated across its pages) when it drops those, with `boilerplate` (the
    split's clean step runs) the lines that step drops, and the texts a person left out. Lines next to each other
    removed by one rule are one part, and each text left out is one of its own."""
    blocks = [json_object(b) for p in pages for b in json_list(p.get("blocks"))]
    has_main = cleaning.main_content and any(b.get("main") for b in blocks)
    lines = set(repeats) if cleaning.site_repeats else set[str]()
    left_out = LeaveOut(cleaning.leave_out)

    def judged(rows: list[str]) -> list[tuple[RemovalRule, int] | None]:
        """Why each line of a paragraph goes, with what sets one part apart from the next of the same rule."""
        repeated = [bool(row.strip()) and not kept_lines(row, lines) for row in rows]
        rest = [row for row, gone in zip(rows, repeated, strict=True) if not gone]
        by_step = iter(boilerplate_lines(rest) if boilerplate else [False] * len(rest))
        why: list[tuple[RemovalRule, int] | None] = [
            ("repeated_line", 0) if gone else ("boilerplate", 0) if next(by_step) else None for gone in repeated
        ]
        taken = left_out.lines([None if w else row for row, w in zip(rows, why, strict=True)])
        return [("left_out", taken[n]) if n in taken else w for n, w in enumerate(why)]

    def clean(b: Json) -> Cleaned:
        kind = str(b.get("kind"))
        text = _rows_text(b) if kind == "table" else str(b.get("text") or "")
        marks = {"in_furniture": bool(b.get("furniture")), "in_main": bool(b.get("main"))}
        rule = cleaned_out(kind=kind, furniture=cleaning.furniture, only_main=has_main, **marks)
        if rule is not None:
            return Cleaned("", True, [(rule, text)] if text.strip() else [])
        if kind in ("table", "title", "heading") and left_out.named(text) is not None:
            return Cleaned("", True, [("left_out", text)])
        if kind != "paragraph":
            return Cleaned(text, False, [])
        kept: list[str] = []
        removed: list[tuple[RemovalRule, str]] = []
        last: tuple[RemovalRule, int] | None = None
        rows = text.split("\n")
        for line, why in zip(rows, judged(rows), strict=True):
            if why is None:
                kept.append(line)
            elif why == last:
                removed[-1] = (why[0], f"{removed[-1][1]}\n{line}")
            else:
                removed.append((why[0], line))
            last = why
        shown = "\n".join(kept)
        return Cleaned(shown, not shown, [(why, part) for why, part in removed if part.strip()])

    return clean


def _box(page: int, raw: object) -> Json | None:
    values = [float(v) for v in json_list(raw) if isinstance(v, int | float)]
    if len(values) != 4:
        return None
    x0, top, x1, bottom = values
    return {"page": page, "x": x0, "y": top, "w": x1 - x0, "h": bottom - top}


def _boxes(page: int | None, block: Json) -> JsonList:
    """One box per line of a paragraph when its lines have them, else the block's own box; none without a page."""
    if page is None:
        return []
    lines = [b for line in json_list(block.get("lines")) if (b := _box(page, json_object(line).get("box")))]
    if lines and block.get("kind") == "paragraph":
        return [*lines]
    whole = _box(page, block.get("box"))
    return [whole] if whole else []


# Where a block found on no drawn page reads, kept beside it until its page's sections are chosen, never answered.
READS_ON = "readsOn"


def _on_page(block: Json, page: int) -> bool:
    """A block is on the page it starts on and on any page one of its boxes is on (a paragraph over a page break). One
    found on no page is shown with the page it reads on."""
    if block.get(READS_ON) == page:
        return True
    return block.get("page") == page or any(json_object(b).get("page") == page for b in json_list(block.get("boxes")))


def _kept_only(sections: JsonList) -> JsonList:
    """The sections without what cleaning removed; one that held nothing else is gone, and one starts on the page of
    its first block left."""
    out: JsonList = []
    for sec in (json_object(x) for x in sections):
        kept = [json_object(b) for b in json_list(sec.get("blocks")) if not json_object(b).get("removed")]
        if kept:
            out.append({**sec, "page": kept[0].get("page"), "blocks": [*kept]})
    return out


def _notes(pages: list[Json], *, paged: bool) -> list[str]:
    """Unread pages in plain words, runs of pages with the same reason said once, then OCR pages whose picture was
    not described, with why. In a file without pages, the sheets no text was read from, by name."""
    if not paged:
        return [_unread_sheet(p) for p in pages if p.get("source") == "none"]
    runs: list[tuple[int, int, str]] = []
    for p in pages:
        if p.get("source") != "none":
            continue
        number, reason = narrow.field(p, "number", int, 0), str(p.get("unreadReason") or "it could not be read")
        if runs and runs[-1][2] == reason and runs[-1][1] == number - 1:
            runs[-1] = (runs[-1][0], number, reason)
        else:
            runs.append((number, number, reason))
    unread = [
        f"Page {a} was not read. {why}" if a == b else f"Pages {a} to {b} were not read. {why}" for a, b, why in runs
    ]
    # A picture that could not be described on a page OCR read keeps the OCR words; the reason is a warning there.
    kept = [
        f"Page {narrow.field(p, 'number', int, 0)} has only the text read from the page. {w}"
        for p in pages
        if p.get("source") == "ocr"
        for w in (str(x) for x in json_list(p.get("warnings")))
        if w.startswith(NOT_DESCRIBED)
    ]
    return [*unread, *kept]


def _unread_sheet(page: Json) -> str:
    name = next((str(json_object(b).get("text") or "") for b in json_list(page.get("blocks"))), None)
    return unread_sheet(name, str(page.get("unreadReason") or "") or None)


def _rows_text(block: Json) -> str:
    """A table's text as one line per row, cells joined by ' | ' (the form its pieces are searched in), by the
    reader's own rows; the block's own text lists one cell per line, which cannot be read across to match a value to
    its measure."""
    cells = [
        Cell(
            id=str(c.get("id") or ""),
            row=narrow.field(c, "row", int, 0),
            col=narrow.field(c, "col", int, 0),
            col_span=narrow.field(c, "colSpan", int, 1),
            text=str(c.get("text") or ""),
        )
        for c in (json_object(x) for x in json_list(block.get("cells")))
    ]
    rows = table_rows(cells)
    if not rows:
        return str(block.get("text") or "")
    return "\n".join(" | ".join(row) for row in rows)


def item_text(
    item_id: str,
    file_id: str | None,
    mime: str | None,
    answer: Json | None,
    cleaning: Cleaning,
    *,
    page: int | None = None,
    every_page: bool = False,
    repeats: Collection[str] = (),
    boilerplate: bool = False,
    removed: bool = False,
) -> Json:
    """The `ItemText` reply for an item whose file's reading answered `answer` (None: no file, or no answer now). A
    paged file answers one page's sections at a time (`page`, clamped to the file's pages; the first when left out),
    with headings carried from the pages before it; a file without pages answers all of its sections. `every_page`
    answers a paged file's sections on every page at once, for a reader of the whole document (a card's claims).
    `repeats` and `boilerplate` are the cleaning steps beyond the reading's marks, as `cleaner` takes them.
    `removedCount` counts what cleaning removed from the sections answered, and `removed` shows each part in its
    place, marked with its rule and, for a text a person left out, with that text as it was saved (`leftOut`). A block
    whose words could not be left out as they are shown says so (`canLeaveOut` false)."""
    head: Json = {
        "itemId": item_id, "fileId": file_id, "mimeType": mime, "readerVersion": None, "page": None,
        "renditionId": None, "removedCount": 0,
    }  # fmt: skip
    empty: Json = {**head, "paged": False, "pages": [], "sections": []}
    if file_id is None:
        return {**empty, "status": "none", "notes": [NO_FILE]}
    if answer is None:
        return {**empty, "status": "none", "notes": [NO_READING]}
    if answer.get("status") == "failed":
        # The document's own failed notice says why; a line that it is still being read would contradict it.
        return {**empty, "status": "none", "notes": []}
    if answer.get("status") != "done":
        return {**empty, "status": "reading", "notes": [NOT_READ_YET]}
    pages = [json_object(p) for p in json_list(answer.get("pages"))]
    facts = json_object(answer.get("facts"))
    # A reading that does not say is paged only when it counts pages, as documents-service decides it (parsed.py).
    paged = bool(facts["paged"]) if "paged" in facts else bool(facts.get("pageCount"))
    clean = cleaner(cleaning, pages, repeats=repeats, boilerplate=boilerplate)
    left_out = LeaveOut(cleaning.leave_out)
    sections: JsonList = []
    # The headings a block stands under. One a person left out is None: it names nothing, and still ends the sections
    # its level ends, so what follows it is not shown under the section before.
    stack: list[tuple[int, str | None]] = []
    current: Json | None = None
    ends_on_furniture = False
    for p in pages:
        number = narrow.field(p, "number", int, 0)
        at = number if paged else None
        headings: list[tuple[Json, list[str]]] = []
        body = False
        first_on_page = True
        for b in (json_object(x) for x in json_list(p.get("blocks"))):
            # A list is one paragraph: the lines cleaning removed were not indexed, so are shown apart from it.
            text, gone, parts = clean(b)
            kind = b.get("kind")
            unplaced = paged and bool(b.get("unplaced"))
            place = None if unplaced else at
            reads_on: Json = {READS_ON: number} if unplaced else {}
            taken: JsonList = [
                {
                    "id": str(b.get("id") or f"p{number}.b{n}") if gone and not n else f"{b.get('id')}.x{n + 1}",
                    "kind": "table" if kind == "table" else "paragraph",
                    "text": part,
                    "page": place,
                    "readBy": str(b.get("readBy") or "text"),
                    # A part of a list has no place of its own on the page.
                    "boxes": _boxes(place, b) if gone and len(parts) == 1 else [],
                    "removed": True,
                    "rule": rule,
                    **({"leftOut": left_out.named(part)} if rule == "left_out" else {}),
                    **reads_on,
                }
                for n, (rule, part) in enumerate(parts)
            ]
            if gone:
                if taken and current is None:
                    current = {"id": "", "headingPath": [t for _, t in stack if t], "page": place, "blocks": []}
                    sections.append(current)
                if current is not None:
                    json_list(current["blocks"]).extend(taken)
            marked = gone and any(rule == "left_out" for rule, _ in parts)
            if kind in ("title", "heading") and (marked or not gone):
                level = narrow.field(b, "level", int, 1)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                if not gone:
                    headings.append((b, [t for _, t in stack if t]))
                stack.append((level, " ".join(text.split()) or None))
                current = None
            if gone or kind in ("title", "heading"):
                continue
            body = True
            last: Json | None = None
            if first_on_page and paged and current is not None and kind == "paragraph":
                so_far = [json_object(x) for x in json_list(current["blocks"])]
                last = next((x for x in reversed(so_far) if not x.get("removed")), None)
            first_on_page = False
            # Furniture the cleaning keeps (a "Page 1 of 2" footer) ends no sentence the next page carries on.
            after_furniture, ends_on_furniture = ends_on_furniture, bool(b.get("furniture"))
            if (
                last is not None
                and not unplaced
                and not after_furniture
                and last.get("kind") == "paragraph"
                and last.get("page") == number - 1
                and not _FINISHED.search(str(last.get("text") or "").rstrip())
                and text.lstrip()[:1].islower()
            ):
                # One paragraph over a page break is one block with boxes on both pages, so selecting it selects all.
                last["text"] = f"{str(last.get('text') or '').rstrip()} {text.lstrip()}"
                last["boxes"] = [*json_list(last.get("boxes")), *_boxes(at, b)]
                # Two paragraphs of the reading, so its words are found in neither.
                last["canLeaveOut"] = False
                if current is not None:
                    json_list(current["blocks"]).extend(taken)
                continue
            if current is None:
                current = {
                    "id": "",
                    "headingPath": [t for _, t in stack if t],
                    "page": place,
                    "blocks": [],
                }
                sections.append(current)
            json_list(current["blocks"]).append(
                {
                    "id": str(b.get("id") or f"p{number}.b{len(json_list(current['blocks']))}"),
                    "kind": "table" if kind == "table" else "paragraph",
                    "text": text,
                    "page": place,
                    "readBy": str(b.get("readBy") or "text"),
                    "boxes": _boxes(place, b),
                    **({"canLeaveOut": False} if len(text) > LONGEST else {}),
                    **reads_on,
                }
            )
            json_list(current["blocks"]).extend(taken)
        if paged and headings and not body:
            # A page of headings only (a slide with just its title) shows them as its text, else it shows nothing.
            shown_blocks: JsonList = []
            for i, (h, _) in enumerate(headings):
                lost = bool(h.get("unplaced"))
                block: Json = {
                    "id": str(h.get("id") or f"p{number}.b{i}"),
                    "kind": "paragraph",
                    "text": " ".join(str(h.get("text") or "").split()),
                    "page": None if lost else at,
                    "readBy": str(h.get("readBy") or "text"),
                    "boxes": _boxes(None if lost else at, h),
                    **({READS_ON: number} if lost else {}),
                }
                shown_blocks.append(block)
            path: JsonList = [*headings[0][1]]
            placed_at = None if all(h.get("unplaced") for h, _ in headings) else at
            titled: Json = {"id": "", "headingPath": path, "page": placed_at, "blocks": shown_blocks}
            sections.append(titled)
            # The next page's text starts its own section, after this one.
            current = None
    out_pages: JsonList = [
        {
            "number": narrow.field(p, "number", int, 0),
            "readBy": str(p.get("source") or "text"),
            "unreadReason": p.get("unreadReason"),
            "warnings": [str(w) for w in json_list(p.get("warnings"))],
        }
        for p in pages
    ]
    shown = min(max(page or 1, 1), len(pages)) if paged and pages and not every_page else None
    count = sum(
        1
        for sec in sections
        for b in (json_object(x) for x in json_list(json_object(sec).get("blocks")))
        if b.get("removed") and (shown is None or _on_page(b, shown))
    )
    if not removed:
        sections = _kept_only(sections)
    for n, sec in enumerate(sections, 1):
        json_object(sec)["id"] = f"s{n}"
    if shown is not None:
        kept: JsonList = []
        for sec in (json_object(x) for x in sections):
            on = [b for b in json_list(sec.get("blocks")) if _on_page(json_object(b), shown)]
            if on:
                # A section that runs on from an earlier page is shown at this one, under the same headings.
                # One whose every paragraph here is on no drawn page names none.
                placed = any(json_object(b).get("page") is not None for b in on)
                kept.append({**sec, "page": shown if placed else None, "blocks": on})
        sections = kept
    for sec in (json_object(x) for x in sections):
        for b in (json_object(x) for x in json_list(sec.get("blocks"))):
            b.pop(READS_ON, None)
    return {
        **head,
        "readerVersion": answer.get("readerVersion"),
        "renditionId": answer.get("renditionId"),
        "status": "done",
        "paged": paged,
        "page": shown,
        "pages": out_pages,
        "sections": sections,
        "removedCount": count,
        "notes": [*_notes(pages, paged=paged)],
    }
