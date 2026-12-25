# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""An item's text for the document view: documents-service's reading of the item's file, after the source's cleaning,
grouped into sections by its titles and headings, each paragraph and table keeping its place on the page so the view
can highlight it on the original and select it from there. Built from the reading alone; the item's pieces are not
read, since a piece keeps only its page."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection

from ops_ingest.reading.models import NOT_DESCRIBED, Cell
from ops_ingest.reading.parsed import cleaned_out, table_rows
from ops_ingest.strategies.clean import dropped_line
from ops_kb.repeats import kept_lines
from ops_kb.source_settings import Cleaning
from ops_service_kit import narrow
from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import json_list, json_object

# Sent when there is nothing to show beside the original.
NO_FILE = "This document has no file, so only what was indexed can be shown."
NOT_READ_YET = "The file is still being read; its text appears here when the reading ends."
NO_READING = "The file's reading could not be had just now; try again in a minute."

# A paragraph ending without one of these runs on into the next page's first paragraph when that one starts in lower
# case; a reading has no mark for it, and a page-final phone number, link or label ends without one too.
_FINISHED = re.compile(r"[.!?:;][\"'\u201d\u2019)\]]*$")


def dropped_by(
    cleaning: Cleaning, pages: list[Json], *, repeats: Collection[str] = (), boilerplate: bool = False
) -> Callable[[Json], bool]:
    """Every cleaning step as a test on a block, so the count and the text shown match what was indexed: page
    furniture when the source drops it, anything outside the main element when the source keeps only the main content
    and the file has one, a paragraph that is one of the source's `repeats` (the digests of the lines repeated across
    its pages) when it drops those, and with `boilerplate` (the split's clean step runs) a paragraph that step drops."""
    blocks = [json_object(b) for p in pages for b in json_list(p.get("blocks"))]
    has_main = cleaning.main_content and any(b.get("main") for b in blocks)
    lines = set(repeats) if cleaning.site_repeats else set[str]()

    def dropped(b: Json) -> bool:
        kind = str(b.get("kind"))
        marks = {"in_furniture": bool(b.get("furniture")), "in_main": bool(b.get("main"))}
        if cleaned_out(kind=kind, furniture=cleaning.furniture, only_main=has_main, **marks):
            return True
        if kind != "paragraph":
            return False
        text = str(b.get("text") or "")
        return not kept_lines(text, lines) or (boilerplate and dropped_line(text))

    return dropped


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


def _on_page(block: Json, page: int) -> bool:
    """A block is on the page it starts on and on any page one of its boxes is on (a paragraph over a page break)."""
    return block.get("page") == page or any(json_object(b).get("page") == page for b in json_list(block.get("boxes")))


def _notes(pages: list[Json]) -> list[str]:
    """Unread pages in plain words, runs of pages with the same reason said once, then OCR pages whose picture was
    not described, with why."""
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
) -> Json:
    """The `ItemText` reply for an item whose file's reading answered `answer` (None: no file, or no answer now). A
    paged file answers one page's sections at a time (`page`, clamped to the file's pages; the first when left out),
    with headings carried from the pages before it; a file without pages answers all of its sections. `every_page`
    answers a paged file's sections on every page at once, for a reader of the whole document (a card's claims).
    `repeats` and `boilerplate` are the cleaning steps beyond the reading's marks, as `dropped_by` takes them."""
    head: Json = {
        "itemId": item_id, "fileId": file_id, "mimeType": mime, "readerVersion": None, "page": None,
        "renditionId": None,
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
    dropped = dropped_by(cleaning, pages, repeats=repeats, boilerplate=boilerplate)
    sections: JsonList = []
    stack: list[tuple[int, str]] = []
    current: Json | None = None
    ends_on_furniture = False
    for p in pages:
        number = narrow.field(p, "number", int, 0)
        at = number if paged else None
        headings: list[tuple[Json, list[str]]] = []
        body = False
        first_on_page = True
        for b in (json_object(x) for x in json_list(p.get("blocks"))):
            if dropped(b):
                continue
            kind, text = b.get("kind"), str(b.get("text") or "")
            if kind == "paragraph" and cleaning.site_repeats:
                # A list is one paragraph: its lines repeated across the site were not indexed, so are not shown.
                text = kept_lines(text, repeats)
            if kind in ("title", "heading"):
                level = narrow.field(b, "level", int, 1)
                while stack and stack[-1][0] >= level:
                    stack.pop()
                headings.append((b, [t for _, t in stack]))
                stack.append((level, " ".join(text.split())))
                current = None
                continue
            body = True
            last: Json | None = None
            if first_on_page and paged and current is not None and kind == "paragraph":
                so_far = json_list(current["blocks"])
                last = json_object(so_far[-1]) if so_far else None
            first_on_page = False
            # Furniture the cleaning keeps (a "Page 1 of 2" footer) ends no sentence the next page carries on.
            after_furniture, ends_on_furniture = ends_on_furniture, bool(b.get("furniture"))
            if (
                last is not None
                and not after_furniture
                and last.get("kind") == "paragraph"
                and last.get("page") == number - 1
                and not _FINISHED.search(str(last.get("text") or "").rstrip())
                and text.lstrip()[:1].islower()
            ):
                # One paragraph over a page break is one block with boxes on both pages, so selecting it selects all.
                last["text"] = f"{str(last.get('text') or '').rstrip()} {text.lstrip()}"
                last["boxes"] = [*json_list(last.get("boxes")), *_boxes(at, b)]
                continue
            if current is None:
                current = {
                    "id": f"s{len(sections) + 1}",
                    "headingPath": [t for _, t in stack],
                    "page": at,
                    "blocks": [],
                }
                sections.append(current)
            json_list(current["blocks"]).append(
                {
                    "id": str(b.get("id") or f"p{number}.b{len(json_list(current['blocks']))}"),
                    "kind": "table" if kind == "table" else "paragraph",
                    "text": _rows_text(b) if kind == "table" else text,
                    "page": at,
                    "readBy": str(b.get("readBy") or "text"),
                    "boxes": _boxes(at, b),
                }
            )
        if paged and headings and not body:
            # A page of headings only (a slide with just its title) shows them as its text, else it shows nothing.
            shown_blocks: JsonList = []
            for i, (h, _) in enumerate(headings):
                block: Json = {
                    "id": str(h.get("id") or f"p{number}.b{i}"),
                    "kind": "paragraph",
                    "text": " ".join(str(h.get("text") or "").split()),
                    "page": at,
                    "readBy": str(h.get("readBy") or "text"),
                    "boxes": _boxes(at, h),
                }
                shown_blocks.append(block)
            path: JsonList = [*headings[0][1]]
            titled: Json = {"id": f"s{len(sections) + 1}", "headingPath": path, "page": at, "blocks": shown_blocks}
            sections.append(titled)
    out_pages: JsonList = [
        {
            "number": narrow.field(p, "number", int, 0),
            "readBy": str(p.get("source") or "text"),
            "unreadReason": p.get("unreadReason"),
            "warnings": [str(w) for w in json_list(p.get("warnings"))],
        }
        for p in pages
    ]
    shown: int | None = None
    if paged and pages and not every_page:
        shown = min(max(page or 1, 1), len(pages))
        kept: JsonList = []
        for sec in (json_object(x) for x in sections):
            on = [b for b in json_list(sec.get("blocks")) if _on_page(json_object(b), shown)]
            if on:
                # A section that runs on from an earlier page is shown at this one, under the same headings.
                kept.append({**sec, "page": shown, "blocks": on})
        sections = kept
    return {
        **head,
        "readerVersion": answer.get("readerVersion"),
        "renditionId": answer.get("renditionId"),
        "status": "done",
        "paged": paged,
        "page": shown,
        "pages": out_pages,
        "sections": sections,
        "notes": [*_notes(pages)],
    }
