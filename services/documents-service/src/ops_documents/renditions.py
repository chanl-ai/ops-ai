# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Word files and decks drawn as pages: the converter worker (deploy/images/converter) turns one into a PDF once per
content digest, kept in files-service as a `knowledge_rendition` file of the team. The PDF is what the document view
shows, what a page picture is drawn from, and, for a Word file, where each paragraph's page comes from. The worker
holds no credentials and has no network access: bytes go in, a PDF comes out, and this service does every files read
and write. With no converter configured these files are read as text only."""

from __future__ import annotations

import asyncio
import io
import re
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

import pdfplumber

from ops_documents.files import Who
from ops_files_client import FileInfo, FileNotFound, FilesClient, FilesRefused
from ops_identity import ServiceClient, ServiceUnreachable
from ops_ingest.reading import Block, Page, page_text
from ops_ingest.reading.pdf import MAX_PAGES
from ops_service_kit.logging import get_logger

log = get_logger("ops_documents.renditions")

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DRAWN = (DOCX, PPTX)
# What an extraction reads as drawn pages (decided 2026-12-12: every upload is read as pages, so the vision model sees
# the same input whatever the format, a deck's charts included). A knowledge read still draws DRAWN only.
PAGES_FIRST = (
    *DRAWN, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.oasis.opendocument.text",
    "application/rtf", "text/rtf", "text/html",
    # An old binary Word file has no text reader; drawn, it reads like a PDF, and undrawn it fails as an old format.
    "application/msword",
)  # fmt: skip
# Drawn for the viewer only: a knowledge read reads these from their own content, which names a workbook's sheets and
# marks a web page's furniture and main content. A drawing keeps neither.
OWN_CONTENT = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/html")
PURPOSE = "knowledge_rendition"
# The words of a paragraph matched against a drawn page's text to find the page it is on.
MATCH_CHARS = 60
# When no page has those words in that order (a table's wrapped cells are drawn a line of each at a time), the page
# holding this share of them is taken, for a block of at least this many different words: fewer are on many pages.
MATCH_SHARE = 0.8
MATCH_WORDS = 4
WHOLE_PAGE = [0.0, 0.0, 1.0, 1.0]
# files-service scans a drawn PDF like any file; a reading waits this long for the verdict before trying again later.
SCAN_WAIT_S = 120.0
SCAN_POLL_S = 2.0
_SPACE = re.compile(r"\s+")
_WORD = re.compile(r"\w+")


# The worker's answers for a file it will never draw (too large, not a Word file or deck, no PDF came out): the file
# is not sent again. Any other failure (unreachable, timed out) may pass, so the file is drawn again later.
REFUSED = frozenset({413, 415, 422})
# A file read as text because its drawing failed is drawn again on an ask once its last try is this old, this often.
REDRAW_AFTER = timedelta(days=1)
REDRAW_TRIES = 3


# The worker's answer when it holds as many requests as it takes (deploy/images/converter): the file is asked for again.
BUSY = 503
# A reading that finds the worker busy waits this long before asking again when the worker names no time, and never
# longer than the cap when it does, since the wait holds one of the reading slots.
BUSY_WAIT_S = 2.0
BUSY_WAIT_CAP_S = 30


class ConverterError(Exception):
    """The worker could not draw the file; it is read as text only. `status` is the worker's answer, None when it
    could not be reached. `retry_after` is the whole seconds a busy worker (503) asked to wait, when it said."""

    def __init__(self, message: str, *, status: int | None = None, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class NotDrawn:
    """Why a file has no drawing: `final` when trying again would fail the same way. `busy` when the worker turned it
    away for want of room (503, with `retry_after` its whole seconds), so the reading asks again."""

    reason: str
    final: bool
    busy: bool = False
    retry_after: int | None = None


class ConverterBusy(Exception):
    """The worker turned the file away as busy: the reading waits and asks again, and after MAX_TRIES it fails as
    `converter_busy`. Not a ReadingError, whose first raise would end the reading."""

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after

    def wait_s(self, tries: int) -> float:
        """How long to wait after `tries` asks: the time the worker named in whole seconds, else 2 s per ask (the wait
        the vision model's retries use, markdown.vision_page)."""
        if self.retry_after is not None:
            return float(min(self.retry_after, BUSY_WAIT_CAP_S))
        return BUSY_WAIT_S * tries


class RenditionWaiting(Exception):
    """The drawn PDF is still being scanned: the reading waits and is tried again, and the file is not drawn again."""


class Converter(Protocol):
    async def to_pdf(self, data: bytes, *, name: str) -> bytes: ...


@dataclass
class HttpConverter:
    """The converter worker on the `documents_converter` endpoint (its address and timeout): POST /convert?name=<file
    name> with the bytes, answered with the PDF. No token is sent: the worker holds no keys."""

    worker: ServiceClient

    async def to_pdf(self, data: bytes, *, name: str) -> bytes:
        try:
            status, body, retry_after = await self.worker.post_bytes(
                "/convert", data, params={"name": name}, signed=False
            )
        except ServiceUnreachable as e:
            raise ConverterError(f"the converter could not be reached: {e}") from e
        if status != 200 or not body.startswith(b"%PDF"):
            wait = (retry_after or "").strip() if status == BUSY else ""
            raise ConverterError(
                f"the converter answered {status}", status=status, retry_after=int(wait) if wait.isdigit() else None
            )
        return body


@dataclass
class Renditions:
    converter: Converter
    files: FilesClient
    scan_wait_s: float = SCAN_WAIT_S
    scan_poll_s: float = SCAN_POLL_S
    redraw_after: timedelta = REDRAW_AFTER
    redraw_tries: int = REDRAW_TRIES

    async def make(
        self, who: Who, file: FileInfo, data: bytes, digest: str, *, replacing: str | None = None
    ) -> str | NotDrawn:
        """The id of the file drawn as a PDF and stored for its team, or why not (logged): the reading then goes on
        as text only. The drawing carries the file's own sensitivity. `replacing` names a
        drawing Files no longer has, so the store is asked for a new file rather than handed back the deleted one."""
        stem = file.name.rsplit(".", 1)[0] or "document"
        key = f"rendition:{digest}" if replacing is None else f"rendition:{digest}:{replacing}"
        try:
            pdf = await self.converter.to_pdf(data, name=file.name)
            stored = await self.files.write(
                who.tenant_id, who.team, pdf, name=f"{stem}.pdf", mime="application/pdf", purpose=PURPOSE,
                uploaded_by="documents-service", idempotency_key=key, sensitivity=file.sensitivity,
            )  # fmt: skip
        # files-service out of reach raises on: the reading is tried again, as when the drawing is looked up.
        except ConverterError as e:
            log.warning("rendition_not_made", extra={"file": file.id, "error": str(e)})
            return NotDrawn(str(e), final=e.status in REFUSED, busy=e.status == BUSY, retry_after=e.retry_after)
        except FilesRefused as e:
            log.warning("rendition_not_made", extra={"file": file.id, "error": str(e)})
            return NotDrawn(str(e), final=False)
        return stored.file.id

    async def gone(self, who: Who, file_id: str) -> bool:
        """Whether Files no longer has the drawing, so the file is drawn again."""
        try:
            await self.files.get(who.tenant_id, who.team, file_id)
        except FileNotFound:
            return True
        return False

    async def scanned(self, who: Who, file_id: str) -> bytes | None:
        """The drawing's bytes once files-service has scanned it clean, None when the scan refused it (the reading
        goes on as text only); RenditionWaiting when it is still being scanned after `scan_wait_s`."""
        until = time.monotonic() + self.scan_wait_s
        while True:
            info = await self.files.get(who.tenant_id, who.team, file_id)
            if info.scan.status == "clean":
                return await self.read(who, file_id)
            if info.scan.status != "pending":
                log.warning("rendition_refused", extra={"file": file_id, "scan": info.scan.status})
                return None
            if time.monotonic() >= until:
                raise RenditionWaiting(f"{file_id} is still being scanned")
            await asyncio.sleep(self.scan_poll_s)

    async def read(self, who: Who, file_id: str) -> bytes | None:
        try:
            return await self.files.read(who.tenant_id, who.team, file_id)
        except FilesRefused as e:
            log.warning("rendition_unread", extra={"file": file_id, "error": str(e)})
            return None


def page_texts(pdf: bytes) -> list[str] | None:
    """Each drawn page's text, squeezed to single spaces, for finding where a paragraph landed; None for a drawing of
    more than MAX_PAGES pages, the same limit a PDF upload has, or one that cannot be opened (encrypted, damaged), which
    are read as text only. Blocking: call it
    off the event loop."""
    try:
        with pdfplumber.open(io.BytesIO(pdf)) as doc:
            if len(doc.pages) > MAX_PAGES:
                log.warning("rendition_too_long", extra={"pages": len(doc.pages), "limit": MAX_PAGES})
                return None
            return [_squeeze(p.extract_text() or "") for p in doc.pages]
    except Exception as e:  # an encrypted or damaged drawing is read as text only, whatever opened it
        log.warning("rendition_unopenable", extra={"error": type(e).__name__})
        return None


def on_pages(mime: str, pages: list[Page], texts: list[str]) -> list[Page]:
    """The reading's pages as they are drawn. A deck's slide N is page N, so each block gets its slide's whole-page
    box. A Word file has no pages of its own: each block goes to the first drawn page, from the last block's on, whose
    text holds its opening words, in their order or else most of them in any order, with a whole-page box. A block
    found on no page is marked `unplaced`, with no box, and keeps its place in the reading order beside the block
    before it; how many were is logged."""
    if mime == PPTX or not texts:
        return [_boxed(p) for p in pages]
    blocks = [b for p in pages for b in p.blocks]
    placed: dict[int, list[Block]] = {n: [] for n in range(1, len(texts) + 1)}
    words = [set(_WORD.findall(t)) for t in texts]
    at, missed = 1, 0
    for block in blocks:
        text = _squeeze(block.text)
        probe = text[:MATCH_CHARS]
        found = next((n for n in range(at, len(texts) + 1) if probe and probe in texts[n - 1]), None)
        found = found or _holding_most(text, words, at)
        missed += found is None
        at = found or at
        placed[at].append(block.model_copy(update={"unplaced": found is None}))
    if missed:
        log.warning("rendition_blocks_unplaced", extra={"blocks": len(blocks), "unplaced": missed, "pages": len(texts)})
    out: list[Page] = []
    for number, on_page in placed.items():
        renumbered = [b.model_copy(update={"id": f"p{number}.b{i}", "order": i}) for i, b in enumerate(on_page)]
        out.append(_boxed(Page(number=number, source="text", text=page_text(renumbered), blocks=renumbered)))
    return out


def _holding_most(text: str, pages: list[set[str]], start: int) -> int | None:
    """The first page from `start` on that holds the most of the block's opening words, None when none holds enough."""
    cut = text.find(" ", MATCH_CHARS)
    opening = set(_WORD.findall(text if cut < 0 else text[:cut]))
    if len(opening) < MATCH_WORDS:
        return None
    share, page = max((len(opening & pages[n - 1]) / len(opening), -n) for n in range(start, len(pages) + 1))
    return -page if share >= MATCH_SHARE else None


NOT_DRAWN = "A slide of pictures only; its pictures are not described, as decks are not drawn as pages here."


def undrawn(mime: str, page: Page) -> Page:
    """A deck's slide read without its drawing: one with no text says its pictures were not described, where it
    would otherwise read as an empty slide."""
    if mime != PPTX or page.text.strip() or page.source == "none":
        return page
    return page.model_copy(update={"source": "none", "blocks": [], "unread_reason": NOT_DRAWN, "unread_code": None})


def _boxed(page: Page) -> Page:
    """The page with whole-page boxes, none for a block found on no page; a page with no text (a picture slide) reads
    as unread, so a model may describe it from its drawn picture."""
    if not page.text.strip():
        return page.model_copy(update={"source": "none", "blocks": []})
    boxed = [b.model_copy(update={"box": None if b.unplaced else WHOLE_PAGE}) for b in page.blocks]
    return page.model_copy(update={"blocks": boxed})


def _squeeze(text: str) -> str:
    return _SPACE.sub(" ", text).strip().lower()
