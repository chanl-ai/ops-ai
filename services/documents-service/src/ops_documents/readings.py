# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The one place a file is read: every caller (extraction, classify, layouts, a knowledge base, a chat attachment, an
agent's read_file) asks for the file's reading, made once per team, file content digest, reader version and OCR
settings and kept. Bytes come through files-service as the caller's team, so a file the team cannot see has no reading
(FileMissingError), and a reading is never shared with another team, even one holding a file of the same bytes.

A small file with no page to OCR is read at once. Anything else is queued and read in the background, a few at a time
per process, oldest first and one per team while another team waits, each finished page saved as it ends so a restart
carries on from the next page. A reading ends done or failed with a reason, and its end is reported as
`reading.finished` or `reading.failed` for each of the team's files holding those bytes."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from ops_documents import markdown as md
from ops_documents.errors import FileMissingError, FileNotReadyError, PolicyUnreadError
from ops_documents.files import Files, Who
from ops_documents.job_runner import PROCESS, Busy, JobRunner, worker_name
from ops_documents.models import reading_words
from ops_documents.pending import Pending
from ops_documents.picture_reading import (
    BUDGET,
    LEVELS,
    PICTURE_RETRIES,
    PictureReading,
    as_read,
    lost_reason,
    not_described,
    stricter,
    wants_picture,
)
from ops_documents.renditions import (
    DRAWN,
    OWN_CONTENT,
    PAGES_FIRST,
    ConverterBusy,
    Renditions,
    RenditionWaiting,
    on_pages,
    page_texts,
    undrawn,
)
from ops_documents.store.jobs import READING, Held, heartbeats, jobs_for
from ops_documents.store.readings import PENDING, ReadingRow, ReadingsStore, reading_of_job
from ops_extract.pages import Pages
from ops_files_client import FileInfo
from ops_ingest.reading import (
    READER_VERSION,
    Block,
    FileFacts,
    FileReader,
    Page,
    Reading,
    ReadingError,
    ReadingSettings,
    open_file,
    read,
    version_for,
)
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import Settings
from ops_store import background, isolation
from ops_store.background import NoSupervisor
from ops_store.jobs import DONE, FAILED, Job, LeaseLost

log = get_logger("ops_documents.readings")
# A reason can name the file or its place on disk, which logs must not carry.
_PATH = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][^\s\\/:]+)+[\\/]?")
_FILE_NAME = re.compile(r"[\w.()-]+\.[A-Za-z][A-Za-z0-9]{1,4}\b")

# A file up to this size and page count, with no page to OCR, is read inside the request that asks for it.
SYNC_PAGES = 5
SYNC_BYTES = 5 * 1024 * 1024
# Files read at once in one process.
SLOTS = 2
# The process every background reading, extraction and type test reports under on /health/background.
READING_PROCESS = PROCESS
# Why a reading whose worker was lost too often ended (ops_store.jobs fails its job).
WORKER_LOST = "worker_lost"
# A page that takes longer is listed as unread with the reason, and the read goes on with the next page.
PAGE_TIMEOUT_S = 60.0
# A PDF is measured whole before its first page is read. It may take a page's limit and this much for each page it
# has (a dense page takes about 0.2 s); past that the reading fails with the reason.
MEASURE_PAGE_S = 1.0
# A reading that failed for an unexpected reason this many times is given up, with the reason.
MAX_TRIES = 3
TOO_MANY_TRIES = f"stopped after {MAX_TRIES} tries"


def settings_of(ocr: str | bool | None, language: str | None = None) -> ReadingSettings:
    """A request's OCR choice as reading settings: `true` and `false` from older callers mean `auto` and `off`."""
    mode = "auto" if ocr is True else "off" if ocr is False else (ocr or "auto")
    return ReadingSettings.model_validate({"ocr": mode, "language": language or "eng"})


def ocr_of(asked: object) -> ReadingSettings:
    """The one OCR rule for a read's stored request: unset or true is `auto` (as chat, knowledge and the workflow step
    read a file), false is `off`, and a mode is itself."""
    return settings_of(asked if isinstance(asked, bool | str) else None)


# A knowledge read asks for page pictures with the source's sensitivity, raised to the file's own level. The answer is
# part of the reading's key, so a reading made while the team's policy was off, or for another sensitivity, is not
# served once that changes.
PICTURES_OFF = "p-off"
# The key part of a Word file or deck read with the converter on: its pages come from the drawn PDF.
DRAWN_PART = "d"
# Kept on a finished reading with a page whose picture was refused for a reason that passes. The reading is served as
# it is; an ask once the wait is over describes those pages again in the background, alone, keeping every other page.
# The model busy waits RETRY_AFTER and counts a retry; today's spend limit waits for the next day (UTC, when
# models-service starts a new day's spend) and counts none, as no call was paid for.
RETRY_PICTURES = "pictures_retry"
RETRY_TOMORROW = "pictures_budget"
RETRY_AFTER = timedelta(minutes=10)


def retry_due_before(code: str | None, now: datetime) -> datetime | None:
    """A reading marked `code` and finished at or before this is due to be described again; None when not marked."""
    if code == RETRY_PICTURES:
        return now - RETRY_AFTER
    if code == RETRY_TOMORROW:
        day = now.astimezone(UTC)
        return day.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(microseconds=1)
    return None


def retry_code(waits: set[str]) -> str | None:
    """The reading's mark from its pages' passing refusals: a spent limit waits longest, so it wins."""
    if waits & BUDGET:
        return RETRY_TOMORROW
    return RETRY_PICTURES if waits else None


def next_tries(wait: str | None, tries: int) -> int | None:
    """A page's count of passing refusals after one more `wait` (None: a lasting one); None settles it for good."""
    if wait is None:
        return None
    if wait in BUDGET:
        return tries
    return tries + 1 if tries < PICTURE_RETRIES else None


# The most pages of one file the vision model transcribes; later pages keep their text layer, and one with none is
# named on the read as PAST_LIMIT.
MARKDOWN_PAGES = 50
PAST_LIMIT = "page_limit"
# Pages transcribed at once for one read.
MARKDOWN_SLOTS = 4

POLICY_UNREAD = "The team's page picture policy could not be read. Try again shortly."
# Claims the Markdown only: each page's text and the layout still show the same words until they are masked too.
MARKDOWN_WITHHELD = "Page Markdown is not shown to this team because it masks personal data."
# A queued reading whose team turned page pictures off (or whose policy could not be read) before a picture left: it
# fails, so the next ask, under the policy as it is then, reads the file again.
POLICY_CHANGED = "policy_changed"
POLICY_CHANGED_SAID = "The team's page picture policy changed while the file was being read. Ask again."
# A Word file or deck the converter turned away as busy on each of MAX_TRIES asks: it has no drawing and no pages, and
# the next ask reads it again. Any other converter failure reads the file as text only.
CONVERTER_BUSY = "converter_busy"
CONVERTER_BUSY_SAID = "The document converter is busy. Ask again in a few minutes."


def reading_key(settings: ReadingSettings, pictures: str | None, allowed: bool, *, drawn: bool = False) -> str:
    """The stored reading's key: the OCR settings, then whether pictures were asked for, allowed, and at what
    sensitivity, then `d` when a Word file or deck is drawn as pages (DRAWN_PART), so turning the converter on reads
    it again."""
    if pictures is None:
        return settings.key
    key = f"{settings.key}:{f'p-{pictures}' if allowed else PICTURES_OFF}"
    return f"{key}:{DRAWN_PART}" if drawn else key


def described_keys(settings: ReadingSettings) -> list[str]:
    """The keys a knowledge read of the file holds its pages under with page pictures allowed, at each sensitivity."""
    return [reading_key(settings, level, True) for level in LEVELS]


def drawn_key(key: str) -> bool:
    """Whether the reading under `key` draws its file as pages."""
    return key.split(":")[3:4] == [DRAWN_PART]


def key_parts(key: str) -> tuple[ReadingSettings, bool, str | None]:
    """A stored key as (settings, pictures asked for, the sensitivity they may be sent at, None when not allowed)."""
    ocr, language, *rest = key.split(":")
    if not rest:
        return settings_of(ocr, language), False, None
    return settings_of(ocr, language), True, None if rest[0] == PICTURES_OFF else rest[0].removeprefix("p-")


def next_reading(queued: Sequence[ReadingRow], running_teams: Sequence[str]) -> int | None:
    """Which queued reading starts next: the oldest whose team has nothing running while another team waits, so one
    team's bulk upload does not hold up the rest; the oldest of all when every waiting team is already reading."""
    if not queued:
        return None
    busy = set(running_teams)
    for i, row in enumerate(queued):
        if row.team not in busy:
            return i
    return 0


def markdown_key(settings: ReadingSettings, *, accurate: bool, alias: str = "", partial: bool = False) -> str:
    """Where a file's Markdown is kept beside its reading: OCR settings, Markdown version and tier, plus the vision
    alias on accurate (fast carries none; an accurate key kept before the alias joined it has none either). `partial`
    is an accurate read's Markdown with pages the vision model missed: it is shown, and no later read takes it."""
    key = f"{settings.key}:{md.VERSION}:{'v' if accurate else 't'}"
    key = f"{key}:{alias}" if accurate and alias else key
    return f"{key}:partial" if partial else key


def answer_of(row: ReadingRow, file_id: str, pages: Sequence[Page] | None = None) -> Json:
    """What a caller reads: the reading's status and progress, then, once done, the file's facts and its pages."""
    settings = key_parts(row.key)[0]
    out: Json = {
        "fileId": file_id,
        "digest": row.digest,
        "status": row.status,
        "readerVersion": row.version,
        "settings": {"ocr": settings.ocr, "language": settings.language},
        "pagesTotal": row.pages_total,
        "pagesDone": row.pages_done,
    }
    if row.status == "failed":
        out["error"] = {"code": row.error_code or "failed", "message": row.error or ""}
    if row.status == "done":
        out["facts"] = row.facts
        out["durationMs"] = row.duration_ms
        out["renditionId"] = row.rendition_id
        if pages is not None:
            out["pages"] = [p.model_dump(mode="json", by_alias=True) for p in pages]
    return out


def _version(file: FileInfo) -> str:
    """The reader version the file's reading is stored under: READER_VERSION, or the later version that changed how
    its type is read, so a reading an older reader kept of such a file is not served to a new ask."""
    return version_for(file.name, file.mime, newest=READER_VERSION)


def _identity(row: ReadingRow) -> tuple[str, ...]:
    return (row.tenant_id, row.team, row.digest, row.version, row.key)


def _read_now(
    data: bytes, file: FileInfo, settings: ReadingSettings, *, pictures: bool = False, drawn: bool = False
) -> Reading | None:
    """The whole reading when the file is small enough and needs no OCR, else None (it is queued instead). With
    picture reading on, a file with a page a model could describe is queued too, since a model call does not belong
    inside the request. A file drawn as pages is always queued: the converter takes seconds."""
    if drawn:
        return None
    with open_file(data, filename=file.name, mime_type=file.mime, settings=settings) as reader:
        count = reader.facts.page_count
        if count > SYNC_PAGES or any(reader.needs_ocr(n) for n in range(1, count + 1)):
            return None
        started = time.perf_counter()
        pages = [undrawn(reader.facts.mime_type, reader.page(n)) for n in range(1, count + 1)]
        if pictures and any(wants_picture(p, reader.facts.mime_type) for p in pages):
            return None
        took = round((time.perf_counter() - started) * 1000)
        return Reading(settings=settings, facts=reader.facts, pages=pages, duration_ms=took)


@dataclass
class Readings:
    files: Files
    store: ReadingsStore
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    slots: int = SLOTS
    page_timeout_s: float = PAGE_TIMEOUT_S
    # How long pandoc may take to turn one Word, HTML or other text file into Markdown (OPS_DOCUMENTS_PANDOC_TIMEOUT_S).
    pandoc_timeout_s: float = Settings.model_fields["documents_pandoc_timeout_s"].default
    # Describes pages that came out with no text; None reads text and OCR only.
    pictures: PictureReading | None = None
    # Draws Word files and decks as pages for a knowledge read; None reads them as text only.
    renditions: Renditions | None = None
    # Transcribes page images into Markdown (`markdown`); None keeps every page's text layer.
    models: md.VisionModels | None = None
    _queued: list[ReadingRow] = field(default_factory=list[ReadingRow])
    _running: dict[tuple[str, ...], str] = field(default_factory=dict[tuple[str, ...], str])
    _pending: Pending = field(default_factory=Pending)
    # Rows queued to be drawn again (`_redraw`) rather than read or have pictures retried.
    _redraws: set[tuple[str, ...]] = field(default_factory=set[tuple[str, ...]])
    # This process's job loop: queued readings (and extractions, `Extractor`) are claimed from documents_jobs and run
    # here; picture retries and drawings again stay on `_queued`, each already taken by one process in the database.
    runner: JobRunner | None = None

    def __post_init__(self) -> None:
        if self.runner is None:
            jobs = jobs_for(self.store.engine, worker_name(), slots=self.slots)
            self.runner = JobRunner(jobs, slots=self.slots, beats=heartbeats(self.store.engine))
        self.runner.register(READING, self._job)

    @property
    def jobs(self) -> JobRunner:
        assert self.runner is not None
        # `slots` may be set after construction (a test reading one file at a time).
        self.runner.slots = self.runner.jobs.slots = self.slots
        return self.runner

    # ── Asking ────────────────────────────────────────────────────────────

    async def ask(
        self, who: Who, file_id: str, settings: ReadingSettings, *, pictures: str | None = None
    ) -> tuple[int, Json]:
        """(200, the reading) when it is stored or was made now, (202, its status) when it is read in the background,
        (200, failed with the reason) for a file that cannot be read at all. `pictures` is the sensitivity a knowledge
        read may send page pictures at; None reads text and OCR only."""
        file = await self.files.readable(who, file_id)
        digest = self._digest(file)
        level = None if pictures is None else stricter(file.sensitivity, pictures)
        drawn = self._draws(file)
        version = _version(file)
        key, kept = await self._key_kept(who, settings, level, drawn=drawn)
        # A stored reading is found on the kept policy; one about to be made asks the policy again (`fresh`).
        for fresh in (False, True):
            if key is None:
                return 200, await self._without_policy(who, file, settings, level)
            # Gate: the file's link and its stored reading in one transaction, closed before the bytes are read.
            async with isolation.request_transaction():
                await self.store.link(file.id, who.team, digest, self.clock())
                row = await self._carried(await self.store.get(who.team, digest, version, key))
                done = row is not None and row.status == "done"
                pages = await self.store.pages(who.team, digest, version, key) if done else None
            again = pages is not None and lost_reason(pages)
            if row is not None and pages is not None and not again:
                # A drawing tried again reads the whole file again when it works, so no picture retry is wanted too.
                if not await self._redraw_if_due(who, file, row):
                    await self._retry_if_due(who, file, row)
                return 200, answer_of(row, file_id, pages)
            if row is not None and row.status in PENDING:
                return 202, answer_of(row, file_id)
            live = key if fresh or not kept else await self._key(who, settings, level, fresh=True, drawn=drawn)
            if live == key:
                break
            key = live
        if key is None:
            return 200, await self._without_policy(who, file, settings, level)
        if file.size <= SYNC_BYTES:
            data = await self.files.read(who, file)
            try:
                made = await asyncio.to_thread(
                    _read_now, data, file, settings, pictures=key != settings.key, drawn=drawn_key(key)
                )
            except ReadingError as e:
                async with isolation.request_transaction():
                    failed = await self._failed_now(who, file, key, e, version=version)
                return 200, answer_of(failed, file_id)
            if made is not None:
                async with isolation.request_transaction():
                    await self._keep(who, file, made, key, version=version)
                    row = await self.store.get(who.team, digest, version, key)
                assert row is not None
                return 200, answer_of(row, file_id, made.pages)
        # The queued row commits before the task that reads it starts, so the task finds it.
        async with isolation.request_transaction():
            row = await self.store.queue(
                digest, version, key, file_id=file.id, team=who.team, actor=who.actor, at=self.clock(),
                again=again,
            )  # fmt: skip
        if row.status in PENDING:
            await self._later(row)
        return 202, answer_of(row, file_id)

    async def get(
        self,
        who: Who,
        file_id: str,
        settings: ReadingSettings,
        *,
        withhold: bool,
        page: int | None = None,
        pictures: str | None = None,
    ) -> Json:
        """The reading as it is now, with its pages (or one page) once done; status `none` when never asked for.
        `withhold` serves no page Markdown, for a person in a team that masks personal data: the Markdown is free text
        that no field name says anything about, so it is left out and `markdownWithheld` says why. Looking calls no
        model: refused pictures are described again only when the reading is asked for (`ask`)."""
        file = await self.files.readable(who, file_id)
        digest = self._digest(file)
        level = None if pictures is None else stricter(file.sensitivity, pictures)
        key = await self._key(who, settings, level, drawn=self._draws(file))
        if key is None:
            return await self._without_policy(who, file, settings, level, page=page)
        version = _version(file)
        # The reading under the file's reader version, or the newest one an older reader finished: a document keeps
        # showing its text until it is read again (`ask`), and the answer says so (`readAgain`), since a caller that
        # looks before it asks would otherwise take the older reading for today's.
        current, older = await self.store.shown(who.team, digest, version, key)
        current = await self._carried(current)
        # Today's reading once it is done, or when no older one stands in for it while it waits or after it failed.
        row = current if current is not None and (current.status == "done" or older is None) else older
        if row is None:
            mode, language = settings.ocr, settings.language
            return {"fileId": file_id, "digest": digest, "status": "none", "readerVersion": version,
                    "settings": {"ocr": mode, "language": language}, "pagesTotal": None, "pagesDone": 0}  # fmt: skip
        pages = await self.store.pages(who.team, digest, row.version, key, page=page) if row.status == "done" else None
        out = answer_of(row, file_id, pages)
        if row is not current:
            again: Json = {"status": "none" if current is None else current.status}
            if current is not None and current.status == "failed":
                again["error"] = {"code": current.error_code or "failed", "message": current.error or ""}
            out["readAgain"] = again
        if pages is not None:
            await self._with_markdown(who.team, digest, settings, out, pages, page=page, withhold=withhold)
        return out

    async def _with_markdown(
        self, team: str, digest: str, settings: ReadingSettings, out: Json, pages: Sequence[Page], *, page: int | None,
        withhold: bool,
    ) -> None:  # fmt: skip
        """Adds the Markdown an extraction kept for these bytes (accurate, accurate with pages missed, then fast) to
        each page and the tier it was made at, with who read each page and how a missed one ended. Serve-only: this
        route never transcribes, so it never calls a model; a file no extraction has read has neither. Withheld, the
        pages carry no Markdown and the reading says so; the tier stays, as it names readers and no text."""
        keys = [
            markdown_key(settings, accurate=True, alias=md.ALIAS),
            markdown_key(settings, accurate=True),
            markdown_key(settings, accurate=True, alias=md.ALIAS, partial=True),
            markdown_key(settings, accurate=False),
        ]
        key = await self.store.first_done(team, digest, READER_VERSION, keys)
        if key is None:
            return
        kept = await self.store.pages(team, digest, READER_VERSION, key, page=page)
        units = {p.number: p.text for p in kept}
        missed = {p.number: p.unread_reason for p in kept if p.unread_reason}
        accurate = key != keys[-1]
        ocr = {p.number for p in pages if p.source in ("ocr", "mixed")}
        out["readingTier"] = {
            "used": "accurate" if accurate else "fast", "pages": md.readers(units, ocr, vision=accurate, missed=missed),
        }  # fmt: skip
        if withhold:
            out["markdownWithheld"] = MARKDOWN_WITHHELD
            return
        shown = out.get("pages")
        for p in shown if isinstance(shown, list) else []:
            if isinstance(p, dict) and isinstance(n := p.get("number"), int) and n in units:
                p["markdown"] = units[n]

    async def of(self, who: Who, file: FileInfo, settings: ReadingSettings, *, described: bool = False) -> Reading:
        """The file's reading for a caller inside this service (an extraction already running in the background): the
        stored one, or read now and kept. `described` is for a caller that reads page pictures (an accurate
        extraction): the knowledge read of the file, made with page pictures on, is looked for first under the key it
        was stored by (its picture setting included) and used as it is, so no second copy of the file is read and kept.
        Any other caller keeps the plain reading, whose OCR words carry the confidences and boxes a layout shows."""
        digest, version = self._digest(file), _version(file)
        # Gate and settle: the stored reading in one transaction, the bytes read with none open, then the reading kept.
        async with isolation.request_transaction():
            await self.store.link(file.id, who.team, digest, self.clock())
            key: str | None = settings.key
            if described:
                key = await self.store.first_done(who.team, digest, version, [*described_keys(settings), settings.key])
            stored = None if key is None else await self.stored_of(who.team, digest, settings, key=key, version=version)
        if stored is not None:
            return stored
        data = await self.files.read(who, file)
        made = await asyncio.to_thread(read, data, filename=file.name, mime_type=file.mime, settings=settings)
        async with isolation.request_transaction():
            await self._keep(who, file, made, version=version)
        return made

    async def stored_of(
        self, team: str, digest: str, settings: ReadingSettings, *, key: str | None = None, version: str | None = None
    ) -> Reading | None:
        """The team's finished reading of these bytes under these settings (or under `key`, another reading of them
        with the same settings), without reading anything. `version` is the file's reader version (`_version`), from
        a caller that holds the file; without it, the newest finished reading of the bytes."""
        key = key or settings.key
        async with isolation.request_transaction():
            if version is None:
                _, row = await self.store.shown(team, digest, None, key)
            else:
                row = await self.store.get(team, digest, version, key)
            if row is None or row.status != "done" or row.facts is None:
                return None
            pages = await self.store.pages(team, digest, row.version, key)
        return Reading(
            settings=settings,
            facts=FileFacts.model_validate(row.facts),
            pages=pages,
            duration_ms=row.duration_ms or 0,
        )

    async def stored_described(
        self, team: str, digest: str, settings: ReadingSettings, *, version: str | None = None
    ) -> Reading | None:
        """A knowledge read of these bytes made with page pictures on: the same pages as the plain reading, with each
        picture page described by a model. It stands in for the plain reading at any sensitivity, since only text is
        reused and no picture goes anywhere, so a file read for knowledge is neither read nor described a second time.
        Read under the key the knowledge read stored it by, its picture setting included. `stored_of` stays plain,
        since a layout route calls it and a statement more fails its budget."""
        async with isolation.request_transaction():
            version = version or READER_VERSION
            key = await self.store.first_done(team, digest, version, described_keys(settings))
            return None if key is None else await self.stored_of(team, digest, settings, key=key, version=version)

    async def markdown(
        self, who: Who, file: FileInfo, tier: Literal["fast", "accurate"], *, settings: ReadingSettings, pages: Pages,
        pictures: md.UprightPages | None, run: str, usage: Any = None, limited: bool = False, alias: str = "",
    ) -> tuple[dict[int, str], dict[int, str]]:  # fmt: skip
        """The file as annotated Markdown by page (ops_documents.markdown), the text every reader reads. `pages` is the
        file's reading as text, for page numbers and each page the vision model does not transcribe. Accurate sends a
        paged file's pages, turned upright, to the vision model (`alias`); fast keeps their text layer. Made once per
        team, file, OCR settings, Markdown version, tier and (accurate only) alias, and kept with the file's readings,
        so it is never converted twice. A limited read
        (`limited`, some pages only) converts only its pages and keeps nothing. With it, the pages the vision model
        was asked for and never transcribed, each with how it ended (ops_documents.markdown.vision_page)."""
        accurate = tier == "accurate" and md.paged(file.mime) and pictures is not None
        key = "" if limited else markdown_key(settings, accurate=accurate, alias=alias)
        # Accurate Markdown is kept per vision alias. One kept before the alias joined the key still stands, so a
        # file is never converted (and paid for) again because the key changed.
        before = markdown_key(settings, accurate=True) if key and accurate and alias else ""
        kept = await self.markdown_kept(who, file, key) if key else None
        if kept is None and before:
            kept = await self.markdown_kept(who, file, before)
        if kept is not None:
            return kept, {}
        held = await self.described(who.team, self._digest(file), settings, version=_version(file)) if accurate else {}
        made, missed = await self._converted(
            who, file, pages, pictures if accurate else None, run=run, usage=usage, limited=limited, held=held
        )
        # A page the vision model failed on holds its text layer only for this read; kept under the read's own key, it
        # would stand in for that page on every later read of the file. So it is kept apart, for people to look at.
        if key and (made or not missed):
            at = markdown_key(settings, accurate=accurate, alias=alias, partial=True) if missed else key
            await self.keep_markdown(who, file, at, made, missed)
        return made, missed

    async def described(
        self, team: str, digest: str, settings: ReadingSettings, *, version: str | None = None
    ) -> dict[int, str]:
        """The pages of the file's stored reading that a model already described (a knowledge read's page pictures),
        by page, so no second model call is paid for a picture that has its description."""
        stored = await self.stored_described(team, digest, settings, version=version)
        return {p.number: p.text for p in stored.pages if p.source == "model" and p.text.strip()} if stored else {}

    async def pictures_told(self, who: Who, file: FileInfo, reading: Reading) -> dict[int, str]:
        """What a model says is on each page of `reading` with next to no text: a knowledge read's description where
        there is one, else asked for now through the same gates (the team's policy, the file's own sensitivity, the
        limit per file). A page that is refused, or takes too long, is left out. Nothing is kept with the reading; the
        replay key names the file's bytes and the page, so a repeat soon after is not paid for again."""
        digest, mime = self._digest(file), reading.facts.mime_type
        told = await self.described(who.team, digest, reading.settings, version=_version(file))
        if self.pictures is None:
            return told
        left = [p for p in reading.pages if p.number not in told and wants_picture(p, mime)]
        left = left[: max(0, self.pictures.per_file - len(told))]
        if not left or await self.pictures.allowed(who.tenant_id, who.team, fresh=True) is not True:
            return told
        data = await self.files.read(who, file)
        for page in left:
            try:
                seen, _ = await asyncio.wait_for(
                    self.pictures.describe(
                        page, data=data, mime=mime, used=len(told), sensitivity=file.sensitivity, tenant=who.tenant_id,
                        run=f"reading:{digest[:24]}", replay_key=f"documents:page:{digest}:{page.number}",
                        wait_s=self.page_timeout_s,
                    ),
                    self.page_timeout_s,
                )  # fmt: skip
            except TimeoutError:
                continue
            if seen.source == "model":
                told[page.number] = seen.text
        return told

    async def _converted(
        self, who: Who, file: FileInfo, pages: Pages, pictures: md.UprightPages | None, *, run: str, usage: Any,
        limited: bool, held: dict[int, str],
    ) -> tuple[dict[int, str], dict[int, str]]:  # fmt: skip
        """The pages' Markdown, and each page the vision model was asked for and never transcribed, with how it ended:
        every page is read, the first MARKDOWN_PAGES by the vision model and the rest from their text layer. A page in
        `held` already has a model's description from the file's reading and is not sent again."""
        if not md.paged(file.mime):
            data = await self.files.read(who, file)
            try:
                units = await asyncio.to_thread(md.native, data, file.name, file.mime, timeout_s=self.pandoc_timeout_s)
            except Exception as e:
                log.warning("native conversion failed", extra={"run": run, "error": type(e).__name__})
                units = None
            return (units if units is not None else dict(pages.texts)), {}
        numbers = sorted(pages.texts) if limited else list(range(1, max(pages.count, 1) + 1))

        def layer(ns: list[int]) -> dict[int, str]:
            return {n: f"{md.TEXT_LAYER}\n{pages.texts[n]}" for n in ns if n in pages.texts}

        if pictures is None or self.models is None:
            return layer(numbers), {}
        models = self.models
        slots = asyncio.Semaphore(MARKDOWN_SLOTS)

        async def one(n: int) -> tuple[int, str | None, str | None]:
            if n in held:
                return n, held[n], None
            async with slots:
                image = await pictures.upright(n)
                if image is None:
                    return n, "", None

                async def ask() -> Any:
                    return await models.structured(
                        md.VISION, f"Page {n}", md.SCHEMA, run=run, step=md.STEP, tenant=who.tenant_id, usage=usage,
                        images=[image],
                    )  # fmt: skip

                return n, *await md.vision_page(ask, n)

        out: dict[int, str] = {}
        missed: dict[int, str] = {}
        try:
            async with asyncio.TaskGroup() as group:
                sent = [group.create_task(one(n)) for n in numbers[:MARKDOWN_PAGES]]
        except ExceptionGroup as failed:
            # The first page's error as itself, so an unreadable file or a deleted one keeps its own answer; the
            # group has already cancelled the other pages.
            raise failed.exceptions[0] from None
        for n, text, ended in (t.result() for t in sent):
            # "" is a page with no picture to send; None is one the vision model never answered.
            if ended is not None:
                missed[n] = ended
            if text:
                out[n] = text
            elif n in pages.texts:
                out[n] = f"{md.TEXT_LAYER}\n{pages.texts[n]}"
        past = numbers[MARKDOWN_PAGES:]
        out |= layer(past)
        missed |= {n: PAST_LIMIT for n in past if n not in out}
        return out, missed

    async def markdown_kept(self, who: Who, file: FileInfo, key: str) -> dict[int, str] | None:
        """The file's Markdown kept under `key` (ops_documents.markdown, made for an extraction), by page."""
        digest = self._digest(file)
        async with isolation.request_transaction():
            await self.store.link(file.id, who.team, digest, self.clock())
            row = await self.store.get(who.team, digest, READER_VERSION, key)
            if row is None or row.status != "done":
                return None
            pages = await self.store.pages(who.team, digest, READER_VERSION, key)
        return {p.number: p.text for p in pages}

    async def keep_markdown(
        self, who: Who, file: FileInfo, key: str, units: dict[int, str], missed: dict[int, str] | None = None
    ) -> None:
        """Keeps the file's Markdown beside its reading, one page per unit, so the next read never converts again. A
        page in `missed` carries how the vision model ended on it as its `unread_reason`."""
        facts = FileFacts(filename=file.name, mime_type=file.mime, size_bytes=file.size or 0, page_count=len(units))
        pages = [
            Page(
                number=n,
                source="model",
                text=t,
                blocks=[Block(id=f"md-{n}", kind="paragraph", text=t, read_by="model")],
                unread_reason=(missed or {}).get(n),
            )
            for n, t in sorted(units.items())
        ]
        made = Reading(settings=ReadingSettings(), facts=facts, pages=pages)
        async with isolation.request_transaction():
            await self._keep(who, file, made, key)

    async def stored(self, who: Who, file_id: str, settings: ReadingSettings) -> Reading | None:
        file = await self.files.readable(who, file_id)
        return await self.stored_of(who.team, self._digest(file), settings, version=_version(file))

    async def purge(self, who: Who, file_id: str) -> int:
        return await self.store.purge(file_id, who.team)

    @staticmethod
    def _digest(file: FileInfo) -> str:
        if not file.digest:
            raise FileNotReadyError(f"{file.id} has no content digest yet")
        return file.digest

    def _draws(self, file: FileInfo) -> bool:
        """Whether a knowledge read draws the file as pages: an office or text file (PAGES_FIRST), with a converter."""
        return self.renditions is not None and file.mime in PAGES_FIRST

    def reads_as_pages(self, file: FileInfo) -> bool:
        """Whether an extraction reads the file as drawn pages (as_pages): an office or text file, with a converter."""
        return self.renditions is not None and file.mime in PAGES_FIRST

    async def as_pages(self, who: Who, file: FileInfo) -> FileInfo:
        """The file as an extraction reads it: an office or text file (PAGES_FIRST) as the PDF it is drawn into, once
        per content digest and scanned clean, so its pages reach the vision model like a scan's; any other file, or one
        that could not be drawn (no converter, a failed or refused drawing, a scan still running), as itself, read
        from its own text."""
        if self.renditions is None or file.mime not in PAGES_FIRST:
            return file
        digest = self._digest(file)
        kept = await self.store.rendition(who.team, digest)
        if kept is None or await self.renditions.gone(who, kept):
            made = await self.renditions.make(who, file, await self.files.read(who, file), digest, replacing=kept)
            if not isinstance(made, str):
                return file
            kept = made
        try:
            pdf = await self.renditions.scanned(who, kept)
        except RenditionWaiting:
            return file
        return file if pdf is None else await self.files.readable(who, kept)

    async def _key(
        self, who: Who, settings: ReadingSettings, level: str | None, *, fresh: bool = False, drawn: bool = False
    ) -> str | None:
        """The reading's key; None when pictures were asked for and the team's policy cannot be read."""
        return (await self._key_kept(who, settings, level, fresh=fresh, drawn=drawn))[0]

    async def _key_kept(
        self, who: Who, settings: ReadingSettings, level: str | None, *, fresh: bool = False, drawn: bool = False
    ) -> tuple[str | None, bool]:
        """`_key`, and whether it rests on the policy as kept rather than read now."""
        if level is None:
            return settings.key, False
        if self.pictures is None:
            # No model key: nothing is described, but a Word file or deck is still drawn for the document view.
            return (reading_key(settings, level, False, drawn=True) if drawn else settings.key), False
        allowed, kept = await self.pictures.answer(who.tenant_id, who.team, fresh=fresh)
        return (None if allowed is None else reading_key(settings, level, allowed, drawn=drawn)), kept

    async def _without_policy(
        self, who: Who, file: FileInfo, settings: ReadingSettings, level: str | None, *, page: int | None = None
    ) -> Json:
        """With the team's policy unread, the reading already made with pictures or without them; nothing is read or
        kept, so an outage of platform-service never makes a second reading."""
        digest, version = self._digest(file), _version(file)
        for allowed in (True, False):
            key = reading_key(settings, level, allowed, drawn=self._draws(file))
            async with isolation.request_transaction():
                row = await self.store.get(who.team, digest, version, key)
                if row is not None and row.status == "done":
                    pages = await self.store.pages(who.team, digest, version, key, page=page)
                    return answer_of(row, file.id, pages)
        raise PolicyUnreadError(POLICY_UNREAD)

    async def _redraw_if_due(self, who: Who, file: FileInfo, row: ReadingRow) -> bool:
        """A file read as text because its drawing failed, asked for once its last try is `redraw_after` old: drawn
        again in the background while the text reading keeps answering, at most `redraw_tries` times and never after
        the converter refused it. True when a drawing was started."""
        r = self.renditions
        if r is None or row.rendition_id is not None or not drawn_key(row.key):
            return False
        key = _identity(row)
        if key in self._running or any(_identity(q) == key for q in self._queued):
            return False  # this process is on it; the claim is kept for when it can be queued
        now = self.clock()
        async with isolation.request_transaction():
            claimed = await self.store.claim_redraw(row, at=now, due_before=now - r.redraw_after, tries=r.redraw_tries)
        if claimed:
            self._redraws.add(key)
            await self._later_local(row.model_copy(update={"file_id": file.id, "actor": who.actor}))
        return claimed

    async def _redraw(self, row: ReadingRow) -> ReadingRow | None:
        """Draws a finished reading's file and, once the drawing is stored, scanned clean and opens, queues the
        reading to be read again from it; the reading is not changed before that. The queued row, or None."""
        assert self.renditions is not None
        who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.actor)
        try:
            file = await self.files.readable(who, row.file_id)
            data = await self.files.read(who, file)
        except (FileMissingError, FileNotReadyError):
            return None  # kept as it is; an ask after the next wait tries again
        made = await self.renditions.make(who, file, data, row.digest)
        if not isinstance(made, str):
            if made.final:
                await self.store.stop_redraw(row)
            return None
        try:
            pdf = await self.renditions.scanned(who, made)
        except RenditionWaiting:
            return None  # the next try finds the same drawing by its key, and waits for its scan again
        if pdf is None or await asyncio.to_thread(page_texts, pdf) is None:
            await self.store.stop_redraw(row)  # refused by the scan, too long or unopenable: the same every day
            return None
        return await self.store.read_drawn(row, made)

    async def _retry_if_due(self, who: Who, file: FileInfo, row: ReadingRow) -> None:
        """Describes the reading's refused pages again in the background once its wait is over; one process takes it.
        The pages are read from the asker's file, so a first file deleted since does not stop it."""
        now = self.clock()
        due_before = retry_due_before(row.error_code, now)
        if due_before is None or row.error_code is None or self.pictures is None:
            return
        async with isolation.request_transaction():
            claimed = await self.store.claim_retry(row, code=row.error_code, at=now, due_before=due_before)
        if claimed:
            await self._later_local(row.model_copy(update={"file_id": file.id, "actor": who.actor}))

    async def _keep(
        self, who: Who, file: FileInfo, made: Reading, key: str | None = None, *, version: str | None = None
    ) -> None:
        """Keeps a reading made now; `version` is the file's reader version, and the Markdown kept beside a reading
        (`keep_markdown`), which no reader change touches, stays under READER_VERSION."""
        await self.store.put_done(
            self._digest(file),
            version or READER_VERSION,
            key or made.settings.key,
            facts=made.facts.model_dump(mode="json", by_alias=True),
            pages=[p.model_dump(mode="json", by_alias=True) for p in made.pages],
            file_id=file.id,
            team=who.team,
            actor=who.actor,
            duration_ms=made.duration_ms,
            at=self.clock(),
        )

    async def _failed_now(self, who: Who, file: FileInfo, key: str, e: ReadingError, *, version: str) -> ReadingRow:
        digest = self._digest(file)
        row = await self.store.queue(
            digest, version, key, file_id=file.id, team=who.team, actor=who.actor, at=self.clock(), job=False
        )
        await self.store.start(row, at=self.clock())
        await self._fail(row, e.code, str(e), name=file.name)
        found = await self.store.get(who.team, digest, version, key)
        assert found is not None
        return found

    # ── The queue ─────────────────────────────────────────────────────────

    async def resume(self) -> int:
        """After a start: every unfinished reading has a job (one queued by an older build gets one), this process
        claims what is due, and keeps claiming what other servers queue or lose. The number of unfinished readings."""
        pending = await self.store.pending()
        for row in pending:
            with isolation.scope(row.tenant_id, row.team):
                # A job that failed (its workers lost past the limit) is never reopened here: its reading ends failed
                # with the reason, and only an ask for it again reads it afresh.
                carried = await self._carried(row)
                if carried is not None and carried.status in PENDING:
                    await self.store.ensure_job(carried)
        await self.jobs.pump()
        await background.start(self.jobs.poll(), key=READING_PROCESS)
        return len(pending)

    async def drain(self) -> None:
        """Waits until no reading, extraction or picture retry runs in this process (tests and shutdown)."""
        while True:
            await self._pending.none()
            await self.jobs.drain()
            if not self._queued and not self._running and not self.jobs.busy:
                return

    async def _later(self, row: ReadingRow) -> None:
        """A reading queued with its job: this process claims it now if it has a free slot."""
        await self.jobs.pump()

    async def _carried(self, row: ReadingRow | None) -> ReadingRow | None:
        """A reading still waiting whose job failed (its worker was lost too often) ends failed with the job's reason,
        so the item shows why and the next ask reads it afresh."""
        if row is None or row.status not in PENDING or (why := await self.store.job_failed(row)) is None:
            return row
        await self.store.finish(row, status="failed", at=self.clock(), error_code=WORKER_LOST, error=why)
        return await self.store.get(row.team, row.digest, row.version, row.key)

    async def _job(self, job: Job) -> None:
        """One claimed reading, in its tenant and team. A reading that ended or went meanwhile ends its job."""
        digest, version, key = reading_of_job(job.key)
        held = Held(self.jobs.jobs, job)
        with isolation.scope(job.tenant_id, job.team):
            row = await self.store.get(job.team, digest, version, key)
            if row is None or row.status not in PENDING:
                ended = row is not None and row.status == "done"
                await held.jobs.finish(job, DONE if ended else FAILED, None if ended else "the reading was removed")
                return
            await self._run(row, held)

    async def _later_local(self, row: ReadingRow) -> None:
        key = _identity(row)
        if key in self._running or any(_identity(q) == key for q in self._queued):
            return
        self._queued.append(row)
        self._pending.add()
        await self._pump()

    async def _pump(self) -> None:
        while len(self._running) < self.slots:
            i = next_reading(self._queued, list(self._running.values()))
            if i is None:
                return
            row = self._queued.pop(i)
            self._running[_identity(row)] = row.team
            try:
                await background.start(self._background(row), key=READING_PROCESS)
            except NoSupervisor:
                # The process stops, or has not started: nothing here runs what is queued. Each row's reading is
                # stored as it was, and an ask after its next wait takes it up again.
                self._dropped(row)
                return

    def _dropped(self, row: ReadingRow) -> None:
        """`row` and everything still queued will not run in this process, so none of it counts as pending."""
        self._running.pop(_identity(row), None)
        self._redraws.difference_update(_identity(r) for r in (row, *self._queued))
        self._pending.done(1 + len(self._queued))
        self._queued.clear()

    async def _background(self, row: ReadingRow) -> None:
        """One reading on the supervisor: a failure is raised to it (logged, shown on /health/background) after the
        next queued reading is started from here. A cancelled one (the process stopping) starts nothing, and what is
        still queued is left to `resume` after the restart."""
        queued: ReadingRow | None = None
        try:
            with isolation.scope(row.tenant_id, row.team):
                if _identity(row) in self._redraws:
                    self._redraws.discard(_identity(row))
                    queued = await self._redraw(row)
                else:
                    await self._retry(row)
        except asyncio.CancelledError:
            self._dropped(row)
            raise
        except Exception:
            await self._finished(row)
            raise
        await self._finished(row, then=queued)

    async def _finished(self, row: ReadingRow, then: ReadingRow | None = None) -> None:
        self._running.pop(_identity(row), None)
        if then is not None:
            await self._later(then)  # queued before this one counts as done, so a drain waits for it too
        self._pending.done()
        await self._pump()

    async def _run(self, row: ReadingRow, held: Held) -> None:
        """Reads the reading from its next page as the worker holding its job: every page and the end are saved only
        while the job is still held, and the job's claims, not the process's starts, count its tries (a stop gives
        its try back)."""
        await self.store.start(row, at=self.clock(), held=held)
        tries = held.job.attempts
        if tries > MAX_TRIES:
            await self._fail(row, "too_many_tries", TOO_MANY_TRIES, held=held)
            return
        who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.actor)
        try:
            file = await self.files.readable(who, row.file_id)
            data = await self.files.read(who, file)
        except (FileMissingError, FileNotReadyError) as e:
            await self._fail(row, "file_unavailable", str(e), held=held)
            return
        except Exception as e:
            await self._last_try(row, held, e)
            raise
        settings, wanted, sensitivity = key_parts(row.key)
        started = time.perf_counter()
        stack = ExitStack()
        try:
            if drawn_key(row.key):
                file, data = await self._as_drawing(who, row, file, data, held=held)
            reader = await self._measured(stack, data, file, settings)
            facts, mime = reader.facts, reader.facts.mime_type
            drawn = await self._drawn(who, row, file, data, reader, held=held) if drawn_key(row.key) else None
            seen, total = (data, mime), facts.page_count
            if drawn is not None:
                pdf, pages_drawn = drawn
                seen, total = (pdf, "application/pdf"), len(pages_drawn)
                missed = sum(b.unplaced for p in pages_drawn for b in p.blocks)
                facts = facts.model_copy(update={"page_count": total, "paged": True, "unplaced_blocks": missed})
            await self.store.opened(
                row, pages_total=total, facts=facts.model_dump(mode="json", by_alias=True), held=held
            )
            described = await self._described_so_far(row)
            waits: set[str] = set()
            sends: bool | None = None  # the policy as it is now, asked before the first picture leaves
            for number in range(row.pages_done + 1, total + 1):
                try:
                    page = (
                        drawn[1][number - 1]
                        if drawn is not None
                        else await asyncio.wait_for(asyncio.to_thread(reader.page, number), self.page_timeout_s)
                    )
                    if drawn is None:
                        page = undrawn(mime, page)
                except TimeoutError:
                    page = Page(
                        number=number,
                        source="none",
                        unread_reason=f"reading the page took over {round(self.page_timeout_s)} seconds",
                    )
                    # The page's thread may still be running on the open file, so the rest is read from a fresh one.
                    stack.close()
                    stack = ExitStack()
                    reader = await self._measured(stack, data, file, settings)
                wait: str | None = None
                if self.pictures is not None and wanted and wants_picture(page, seen[1]):
                    # The key says the policy was on when the reading was asked for; it may have been turned off since.
                    if sends is None:
                        on = sensitivity is None or await self.pictures.allowed(row.tenant_id, row.team, fresh=True)
                        sends = on is True
                    if not sends:
                        await self.store.finish(
                            row, status="failed", at=self.clock(), error_code=POLICY_CHANGED,
                            error=POLICY_CHANGED_SAID, held=held,
                        )  # fmt: skip
                        return
                    try:
                        # One key per job and page, so a worker that retakes the job is answered from the call
                        # models-service already recorded, and pays for no page twice.
                        page, wait = await asyncio.wait_for(
                            self.pictures.describe(
                                page, data=seen[0], mime=seen[1], used=described, sensitivity=sensitivity,
                                tenant=row.tenant_id, run=f"reading:{row.digest[:24]}",
                                replay_key=f"documents:job:{held.job.id}:page:{number}", busy_raises=True,
                                wait_s=self.page_timeout_s,
                            ),
                            self.page_timeout_s,
                        )  # fmt: skip
                    except TimeoutError:
                        page, wait = not_described(page, "the model took too long"), None
                    described += page.source == "model"
                    waits |= {wait} if wait else set()
                retries = next_tries(wait, 0)
                await self.store.save_page(
                    row, number, page.model_dump(mode="json", by_alias=True), retries=retries, held=held
                )
            took = round((time.perf_counter() - started) * 1000)
            done = await self.store.get(row.team, row.digest, row.version, row.key)
            await self.store.finish(
                done or row,
                status="done",
                at=self.clock(),
                duration_ms=took,
                error_code=retry_code(waits),
                held=held,
            )
        except LeaseLost:
            raise  # another worker holds the reading: nothing more is written here
        except Busy:
            # Nothing failed: the runner makes the job wait as long as models-service asked, its try given back, and
            # it carries on from the page it was on.
            raise
        except ReadingError as e:
            await self._fail(row, e.code, str(e), name=file.name, held=held)
        except RenditionWaiting as e:
            # Still reading to its asker; tried again for the scan's verdict, up to MAX_TRIES, drawing nothing new.
            if tries >= MAX_TRIES:
                log.warning(
                    "reading_stopped", team=row.team, digest=row.digest[:12], error=_scrubbed(str(e), file.name)
                )
                await self.store.finish(
                    row,
                    status="failed",
                    at=self.clock(),
                    error_code="rendition_waiting",
                    error=TOO_MANY_TRIES,
                    held=held,
                )
            else:
                await held.jobs.retry(held.job, 0.0)
        except ConverterBusy as e:
            # Nothing is stored yet (the drawing comes before the first page), so the failed reading has no facts.
            if tries >= MAX_TRIES:
                log.warning(
                    "reading_stopped", team=row.team, digest=row.digest[:12], error=_scrubbed(str(e), file.name)
                )
                await self.store.finish(
                    row, status="failed", at=self.clock(), error_code=CONVERTER_BUSY, error=CONVERTER_BUSY_SAID,
                    held=held,
                )  # fmt: skip
            else:
                # The job is due again after the wait the worker named, this try used: no slot and no lease is held
                # while it waits, and any server may take it up.
                await held.jobs.retry(held.job, e.wait_s(tries), error=CONVERTER_BUSY)
        except Exception as e:
            await self._last_try(row, held, e)
            raise
        finally:
            stack.close()

    async def _last_try(self, row: ReadingRow, held: Held, e: Exception) -> None:
        """Fails the reading when an unexpected error used its last try. Before that it writes nothing: the error goes
        on to the job runner, which queues the job again after its wait for the try, the pages saved so far kept."""
        if held.job.attempts >= MAX_TRIES:
            await self._fail(row, "too_many_tries", f"{TOO_MANY_TRIES}: {e}", held=held)

    async def _drawn(
        self, who: Who, row: ReadingRow, file: FileInfo, data: bytes, reader: FileReader, *, held: Held
    ) -> tuple[bytes, list[Page]] | None:
        """The file drawn as a PDF (made once per content digest for the team, else the one already kept) and its
        reading's pages as drawn; None when it cannot be drawn, so the reading goes on as text only. ConverterBusy when
        the converter turned the file away as busy, which is asked for again rather than read as text. What it
        records on the reading it records only while the worker holds the reading's job."""
        if self.renditions is None or reader.facts.mime_type not in DRAWN:
            return None
        pdf = await self._drawing(who, row, file, data, held=held)
        texts = None if pdf is None else await asyncio.to_thread(page_texts, pdf)
        if pdf is None or texts is None:
            await self.store.set_rendition(row, None, held=held)
            return None
        pages = [reader.page(n) for n in range(1, reader.facts.page_count + 1)]
        return pdf, on_pages(reader.facts.mime_type, pages, texts)

    async def _as_drawing(
        self, who: Who, row: ReadingRow, file: FileInfo, data: bytes, *, held: Held
    ) -> tuple[FileInfo, bytes]:
        """An OpenDocument, RTF, HTML or spreadsheet file (PAGES_FIRST, not DRAWN) on a drawn key, read as the PDF it
        is drawn into: these have no page layout of their own to map, so the PDF is read as an uploaded PDF is. The
        file itself when it cannot be drawn, read from its text as before. An OWN_CONTENT file is drawn for the viewer
        and read as itself."""
        if self.renditions is None or file.mime not in PAGES_FIRST or file.mime in DRAWN:
            return file, data
        pdf = await self._drawing(who, row, file, data, held=held)
        if pdf is None or await asyncio.to_thread(page_texts, pdf) is None:
            await self.store.set_rendition(row, None, held=held)
            return file, data
        if file.mime in OWN_CONTENT:
            return file, data
        stem = file.name.rsplit(".", 1)[0] or "document"
        return file.model_copy(update={"mime": "application/pdf", "name": f"{stem}.pdf"}), pdf

    async def _drawing(self, who: Who, row: ReadingRow, file: FileInfo, data: bytes, *, held: Held) -> bytes | None:
        """The PDF the file is drawn into, made once per content digest for the team (else the one kept), scanned
        clean; None when it cannot be drawn. ConverterBusy when the converter turned it away as busy."""
        assert self.renditions is not None
        kept = await self.store.rendition(row.team, row.digest)
        if kept is None or await self.renditions.gone(who, kept):
            made = await self.renditions.make(who, file, data, row.digest, replacing=kept)
            if not isinstance(made, str):
                if made.busy:
                    raise ConverterBusy(made.reason, retry_after=made.retry_after)
                if made.final:
                    await self.store.stop_redraw(row, held=held)
                return None
            # Named before the scan is waited on, so a reading tried again waits for this file and draws nothing.
            await self.store.set_rendition(row, made, replacing=kept, held=held)
            kept = made
        else:
            await self.store.set_rendition(row, kept, held=held)
        return await self.renditions.scanned(who, kept)

    async def _retry(self, row: ReadingRow) -> None:
        """Describes again only the pages whose picture was refused for a reason that passes; every other page is kept.
        A page refused again counts one more try, and after PICTURE_RETRIES it keeps its note for good."""
        assert self.pictures is not None
        who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.actor)
        level = key_parts(row.key)[2]
        # The key says the policy was on when the reading was made; a picture sent now needs it on now.
        if level is None or await self.pictures.allowed(row.tenant_id, row.team, fresh=True) is not True:
            return  # kept as it is; an ask after the next wait tries again
        try:
            file = await self.files.readable(who, row.file_id)
            data = await self.files.read(who, file)
        except (FileMissingError, FileNotReadyError):
            return  # kept as it is; an ask after the next wait tries again
        if row.facts is None:
            return
        level = stricter(level, file.sensitivity)
        mime = FileFacts.model_validate(row.facts).mime_type
        if row.rendition_id and self.renditions is not None and mime not in OWN_CONTENT:
            # A drawn file's pages are drawn from its PDF, as the first reading drew them.
            data = await self.renditions.read(who, row.rendition_id)
            if data is None:
                return  # kept as it is; an ask after the next wait tries again
            mime = "application/pdf"
        described, waiting = await self.store.pages_to_retry(row)
        redone: list[tuple[Page, int | None]] = []
        waits: set[str] = set()
        for page, tries in waiting:
            before = as_read(page)
            try:
                after, wait = await asyncio.wait_for(
                    self.pictures.describe(
                        before, data=data, mime=mime, used=described, sensitivity=level, tenant=row.tenant_id,
                        run=f"reading:{row.digest[:24]}", wait_s=self.page_timeout_s,
                    ),
                    self.page_timeout_s,
                )  # fmt: skip
            except TimeoutError:
                after, wait = not_described(before, "the model took too long"), None
            described += after.source == "model"
            left = next_tries(wait, tries)
            redone.append((after, left))
            waits |= {wait} if wait and left is not None else set()
        changed = any(page.source == "model" for page, _ in redone)
        await self.store.retried(
            row, redone, code=retry_code(waits), at=self.clock(), described=described if changed else None
        )

    async def _described_so_far(self, row: ReadingRow) -> int:
        """Pages of this reading a model already described, so a reading resumed after a restart keeps its limit."""
        if self.pictures is None or not key_parts(row.key)[1] or row.pages_done == 0:
            return 0
        pages = await self.store.pages(row.team, row.digest, row.version, row.key)
        return sum(p.source == "model" for p in pages)

    async def _fail(
        self, row: ReadingRow, code: str, error: str, *, name: str | None = None, held: Held | None = None
    ) -> None:
        """A reading ended failed: kept with the fixed words for its code, and logged with the reader's own detail,
        with the file's name and any path in it replaced, so an operator sees why without the file named."""
        await self.store.finish(
            row, status="failed", at=self.clock(), error_code=code, error=reading_words(code), held=held
        )
        log.warning("reading_failed", team=row.team, digest=row.digest[:12], code=code, error=_scrubbed(error, name))

    async def _measured(self, stack: ExitStack, data: bytes, file: FileInfo, settings: ReadingSettings) -> FileReader:
        """The file open and measured, so a page's limit covers that page only."""
        reader = await asyncio.to_thread(self._open, stack, data, file, settings)
        limit = self.page_timeout_s + MEASURE_PAGE_S * reader.facts.page_count
        try:
            await asyncio.wait_for(asyncio.to_thread(reader.measure), limit)
        except TimeoutError as e:
            raise ReadingError("too_slow", f"measuring the file took over {round(limit)} seconds") from e
        return reader

    @staticmethod
    def _open(stack: ExitStack, data: bytes, file: FileInfo, settings: ReadingSettings) -> FileReader:
        return stack.enter_context(open_file(data, filename=file.name, mime_type=file.mime, settings=settings))


def _scrubbed(error: str, name: str | None) -> str:
    """The reason with the file's name and any path or file name in it replaced, so it can be logged."""
    if name:
        error = error.replace(name, "<file>")
    return _FILE_NAME.sub("<file>", _PATH.sub("<path>", error))
