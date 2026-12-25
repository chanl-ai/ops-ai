# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Readings at rest: one per team, file content digest (files-service's), reader version and settings key, so the
same bytes are read once for every caller and purpose in a team, and a change to the reader or the OCR settings reads
them again. A reading is the team's own like the file it came from: another team holding the same bytes reads them
itself, and the database policy hides each team's readings, pages and file links from every other team.

A reading's pages are saved one row at a time as gzipped JSON, so a long read that stops carries on from its next
page. Which of the team's files point at a reading is kept beside it, for the events a finished reading sends and for
removing a reading once no file of the team holds those bytes. JSON is kept as text or bytes and never
queried (database portability D5)."""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast

import sqlalchemy as sa
from pydantic import Field, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_contracts import readings as readings_contract
from ops_documents.store.columns import JSON_TEXT
from ops_documents.store.extractions import service_outbox
from ops_documents.store.jobs import READING, Held, documents_jobs, drop_jobs, job_state, jobs_for, queue_job
from ops_documents.store.metadata import RECOVER_PENDING, ROLE, SYSTEM_ROLE, metadata
from ops_ingest.reading import Page, version_number
from ops_service_kit.http import Json, Out
from ops_service_kit.narrow import Malformed
from ops_store import isolation
from ops_store.outbox import add
from ops_store.rows import one, rows
from ops_store.schema import TENANT_SCOPED, team_owned
from ops_store.store import Store
from ops_store.team_scope import any_team, team_visible

ReadingStatus = Literal["queued", "reading", "done", "failed"]
PENDING: tuple[ReadingStatus, ...] = ("queued", "reading")
FINISHED_EVENT = readings_contract.FINISHED
FAILED_EVENT = readings_contract.FAILED

TEAM_OWNED = {**TENANT_SCOPED, **team_owned("team")}


def _key() -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("team", sa.String(64), primary_key=True),
        sa.Column("file_digest", sa.String(64), primary_key=True),
        sa.Column("reader_version", sa.String(32), primary_key=True),
        # The OCR mode and language (ops_ingest.reading.ReadingSettings.key), e.g. "auto:eng".
        sa.Column("settings_key", sa.String(64), primary_key=True),
    )


documents_readings = sa.Table(
    "documents_readings",
    metadata,
    *_key(),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("pages_total", sa.Integer),
    sa.Column("pages_done", sa.Integer, nullable=False),
    # ops_ingest.reading.FileFacts as JSON: page count, title, author, dates, warnings.
    sa.Column("facts", sa.Text),
    sa.Column("error_code", sa.String(64)),
    sa.Column("error", sa.Text),
    # How often a worker began the reading (`start`), kept as a record. The tries that fail a reading are counted by its
    # job (`documents_jobs.attempts`, one per claim), so nothing compares this column with a limit.
    sa.Column("attempts", sa.Integer, nullable=False),
    # Whom a queued read reads the bytes as after a restart: a file the team that asked can see.
    sa.Column("file_id", sa.String(64), nullable=False),
    sa.Column("actor", sa.String(320), nullable=False),
    sa.Column("duration_ms", sa.Integer),
    # The whole settings key when it is longer than the key column holds (see stored_key); null otherwise.
    sa.Column("settings_full", sa.String(200)),
    # The files-service file the bytes were drawn into as a PDF (a Word file or deck read with the converter on).
    sa.Column("rendition_id", sa.String(64)),
    # A reading left as text because its drawing failed: how often it was drawn again, when last, and whether the
    # converter refused the file for good. Null on every reading never drawn again.
    sa.Column("redraw_tries", sa.Integer),
    sa.Column("redrawn_at", sa.DateTime(timezone=True)),
    sa.Column("redraw_stopped", sa.Boolean),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True)),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Index("ix_documents_readings_status", "status"),
    info=TEAM_OWNED,
)

documents_reading_pages = sa.Table(
    "documents_reading_pages",
    metadata,
    *_key(),
    sa.Column("page", sa.Integer, primary_key=True),
    # ops_ingest.reading.Page as gzipped JSON: about five times smaller than the text.
    sa.Column("body", sa.LargeBinary, nullable=False),
    # How often the page's picture was refused for a reason that passes (the model busy, today's limit), so it is
    # described again later on its own; null once the page is settled (described, refused for good, or out of tries).
    sa.Column("picture_retries", sa.Integer),
    info=TEAM_OWNED,
)

documents_reading_files = sa.Table(
    "documents_reading_files",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("file_id", sa.String(64), primary_key=True),
    sa.Column("team", sa.String(64), primary_key=True),
    sa.Column("file_digest", sa.String(64), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_documents_reading_files_digest", "tenant_id", "file_digest"),
    info=TEAM_OWNED,
)


# A settings key longer than its column (a long language list with the picture suffix) is kept as a hash in the key
# columns and whole in settings_full, so the key is still one value per reading and the row still names its settings.
KEY_LENGTH = 64


def stored_key(key: str) -> str:
    return key if len(key) <= KEY_LENGTH else "h-" + hashlib.sha256(key.encode()).hexdigest()[: KEY_LENGTH - 2]


def full_key(key: str) -> str | None:
    return key if stored_key(key) != key else None


def job_key(team: str, digest: str, version: str, key: str) -> str:
    """The reading's documents_jobs key within its tenant: the reading's own key, team first, since two teams holding
    the same bytes each have a reading (documents_0026 backfills the same string)."""
    return f"{team}:{digest}:{version}:{stored_key(key)}"


def reading_of_job(key: str) -> tuple[str, str, str]:
    """(digest, reader version, stored settings key) of a reading job's key."""
    _, digest, version, settings = key.split(":", 3)
    return digest, version, settings


class ReadingRow(Out):
    """A reading's row, its key columns under shorter names; `key` is always the whole settings key."""

    @model_validator(mode="before")
    @classmethod
    def _whole_key(cls, data: object) -> object:
        if not isinstance(data, Mapping):
            return data
        found = {str(k): v for k, v in cast(Mapping[object, object], data).items()}
        if found.get("settings_full"):
            found["settings_key"] = found["settings_full"]
        return found

    tenant_id: str
    digest: str = Field(alias="file_digest")
    version: str = Field(alias="reader_version")
    key: str = Field(alias="settings_key")
    full: str | None = Field(None, alias="settings_full")
    status: ReadingStatus
    pages_total: int | None
    pages_done: int
    facts: Annotated[Json | None, JSON_TEXT]
    error_code: str | None
    error: str | None
    attempts: int
    file_id: str
    team: str
    actor: str
    duration_ms: int | None
    rendition_id: str | None = None


_t = documents_readings.c
# The columns a ReadingRow names: every other column (its times) is read by no caller.
ROW = (
    _t.tenant_id, _t.file_digest, _t.reader_version, _t.settings_key, _t.settings_full, _t.status, _t.pages_total,
    _t.pages_done, _t.facts, _t.error_code, _t.error, _t.attempts, _t.file_id, _t.team, _t.actor, _t.duration_ms,
    _t.rendition_id,
)  # fmt: skip


def _pack(page: Json) -> bytes:
    return gzip.compress(json.dumps(page, separators=(",", ":")).encode())


def _unpack(body: bytes) -> Page:
    return Page.model_validate_json(gzip.decompress(body))


class ReadingsStore(Store):
    """Every read and write names the reading's team, and every read also carries `team_visible`, so a store call made
    as one team never reads another team's rows even where the database has no row policy."""

    role = ROLE
    system_role = SYSTEM_ROLE

    async def _job_queued(
        self, c: AsyncConnection, team: str, digest: str, version: str, key: str, *, reset: bool = False
    ) -> None:
        """The reading's job queued in the reading's own transaction (one writer for both records)."""
        key = job_key(team, digest, version, key)
        await queue_job(c, jobs_for(self.engine, "documents:asker"), team=team, kind=READING, key=key, reset=reset)

    async def ensure_job(self, row: ReadingRow) -> None:
        """A reading still queued or being read has a job due or held: one queued before jobs existed, or whose job
        ended while the reading did not, is queued again with its tries kept."""
        async with self.tx() as c:
            await self._job_queued(c, row.team, row.digest, row.version, row.key)

    async def job_failed(self, row: ReadingRow) -> str | None:
        """Why the reading's job failed while the reading still waits (its worker lost too often), else None."""
        async with self.tx() as c:
            state = await job_state(c, kind=READING, key=job_key(row.team, row.digest, row.version, row.key))
        if state is None or state[0] != "failed":
            return None
        return state[1] or "failed"

    @staticmethod
    def _where(t: sa.Table, team: str, digest: str, version: str, key: str) -> sa.ColumnElement[bool]:
        return sa.and_(
            t.c.tenant_id == isolation.tenant(),
            t.c.team == team,
            t.c.file_digest == digest,
            t.c.reader_version == version,
            t.c.settings_key == stored_key(key),
        )

    async def get(self, team: str, digest: str, version: str, key: str) -> ReadingRow | None:
        t = documents_readings
        async with self.tx() as c:
            query = sa.select(*ROW).where(self._where(t, team, digest, version, key), team_visible(t))
            return await one(c, query, ReadingRow)

    async def shown(
        self, team: str, digest: str, version: str | None, key: str
    ) -> tuple[ReadingRow | None, ReadingRow | None]:
        """The reading under `version`, in any state, and the newest finished reading an older reader kept of the same
        bytes and settings. With no version, for a caller that holds the bytes' digest and not their file: no first,
        and the newest finished reading of any version. One statement."""
        t = documents_readings
        same = sa.and_(
            t.c.tenant_id == isolation.tenant(), t.c.team == team, t.c.file_digest == digest,
            t.c.settings_key == stored_key(key),
        )  # fmt: skip
        wanted = (
            t.c.status == "done" if version is None else sa.or_(t.c.reader_version == version, t.c.status == "done")
        )
        async with self.tx() as c:
            found = await rows(c, sa.select(*ROW).where(same, wanted, team_visible(t)), ReadingRow)
        current = next((r for r in found if r.version == version), None)
        before = None if version is None else version_number(version)
        older = [
            (n, r)
            for r in found
            if r.status == "done" and (n := version_number(r.version)) is not None and (before is None or n < before)
        ]
        return current, max(older, key=lambda kept: kept[0])[1] if older else None

    async def first_done(self, team: str, digest: str, version: str, keys: list[str]) -> str | None:
        """The first of `keys`, in their order, holding a finished reading of these bytes; one statement, no write."""
        t = documents_readings
        stored = {stored_key(k): k for k in keys}
        query = sa.select(t.c.settings_key).where(
            t.c.tenant_id == isolation.tenant(), t.c.team == team, t.c.file_digest == digest,
            t.c.reader_version == version, t.c.settings_key.in_(list(stored)), t.c.status == "done", team_visible(t),
        )  # fmt: skip
        async with self.tx() as c:
            found = {stored[k] for k in (await c.execute(query)).scalars().all()}
        return next((k for k in keys if k in found), None)

    async def rendition(self, team: str, digest: str) -> str | None:
        """The PDF the team's bytes were already drawn into, under any reading of them: drawn once per digest."""
        t = documents_readings
        query = sa.select(t.c.rendition_id).where(
            t.c.tenant_id == isolation.tenant(), t.c.team == team, t.c.file_digest == digest,
            t.c.rendition_id.is_not(None), team_visible(t),
        ).limit(1)  # fmt: skip
        async with self.tx() as c:
            return (await c.execute(query)).scalar_one_or_none()

    async def set_rendition(
        self, row: ReadingRow, file_id: str | None, *, replacing: str | None = None, held: Held | None = None
    ) -> None:
        """Names the PDF the reading's file was drawn into (None: none). `replacing` is a drawing Files deleted: every
        reading of the team's bytes that named it names the new one. With `held`, only while that worker holds the
        reading's job."""
        t = documents_readings
        async with self.tx() as c:
            if held is not None:
                await held.fence(c)
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(rendition_id=file_id)
            )
            if replacing is not None:
                await c.execute(
                    sa.update(t)
                    .where(
                        t.c.tenant_id == isolation.tenant(), t.c.team == row.team, t.c.file_digest == row.digest,
                        t.c.rendition_id == replacing, team_visible(t),
                    )
                    .values(rendition_id=file_id)
                )  # fmt: skip

    async def link(self, file_id: str, team: str, digest: str, at: datetime) -> None:
        """Records that the team's file holds these bytes; a file that changes content is linked to its new digest."""
        t = documents_reading_files
        tenant = isolation.tenant()
        mine = sa.and_(t.c.tenant_id == tenant, t.c.file_id == file_id, t.c.team == team, team_visible(t))
        async with self.tx() as c:
            now = (await c.execute(sa.select(t.c.file_digest).where(mine))).scalar_one_or_none()
            if now is not None:
                if now != digest:
                    await c.execute(sa.update(t).where(mine).values(file_digest=digest, created_at=at))
                return
            try:
                async with self.attempt(c):
                    await c.execute(
                        sa.insert(t).values(
                            tenant_id=tenant, file_id=file_id, team=team, file_digest=digest, created_at=at
                        )
                    )
            except IntegrityError:
                return  # linked by a request racing this one

    async def queue(
        self,
        digest: str,
        version: str,
        key: str,
        *,
        file_id: str,
        team: str,
        actor: str,
        at: datetime,
        job: bool = True,
        again: bool = False,
    ) -> ReadingRow:
        """The team's reading queued, or the one already there; a failed reading asked for again is queued afresh, its
        job's tries started again, and so is a finished one with `again`. With `job` the reading's
        job is queued in the same transaction; without, the caller
        reads it at once (a file no reader can open)."""
        t = documents_readings
        values = {
            "tenant_id": isolation.tenant(),
            "team": team,
            "file_digest": digest,
            "reader_version": version,
            "settings_key": stored_key(key),
            "settings_full": full_key(key),
            "status": "queued",
            "pages_done": 0,
            "attempts": 0,
            "file_id": file_id,
            "actor": actor,
            "created_at": at,
        }
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    await c.execute(sa.insert(t).values(**values))
                if job:
                    # A new reading is a new life: a job left by an earlier reading of the key starts its tries again.
                    await self._job_queued(c, team, digest, version, key, reset=True)
            except IntegrityError:
                found = await self.get(team, digest, version, key)
                assert found is not None
                if found.status != "failed" and not (again and found.status == "done"):
                    return found
                if job:
                    await self._job_queued(c, team, digest, version, key, reset=True)
                p = documents_reading_pages
                await c.execute(sa.delete(p).where(self._where(p, team, digest, version, key)))
                await c.execute(
                    sa.update(t)
                    .where(self._where(t, team, digest, version, key), t.c.status == found.status)
                    .values(
                        status="queued", pages_done=0, pages_total=None, attempts=0, error_code=None, error=None,
                        file_id=file_id, actor=actor, created_at=at, started_at=None, finished_at=None,
                    )
                )  # fmt: skip
        found = await self.get(team, digest, version, key)
        assert found is not None
        return found

    async def start(self, row: ReadingRow, *, at: datetime, held: Held | None = None) -> int:
        """Marks the reading begun once more; the number of starts, this one included (not the job's tries, which are
        the limit). With `held`, only while that worker still holds the reading's job (LeaseLost otherwise): a worker
        that went quiet after it read the reading as queued must not put back to reading what the worker that took the
        job over has finished."""
        t = documents_readings
        starts = row.attempts + 1
        async with self.tx() as c:
            if held is not None:
                await held.fence(c)
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(status="reading", attempts=starts, started_at=at)
            )
        return starts

    async def opened(self, row: ReadingRow, *, pages_total: int, facts: Json, held: Held | None = None) -> None:
        """Records the page count and facts of the opened file; with `held`, only while that worker holds the job."""
        t = documents_readings
        async with self.tx() as c:
            if held is not None:
                await held.fence(c)
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(pages_total=pages_total, facts=json.dumps(facts))
            )

    async def save_page(
        self, row: ReadingRow, number: int, page: Json, *, retries: int | None = None, held: Held | None = None
    ) -> None:
        """One finished page, and the count of pages done; saving a page again (after a restart) replaces it. With
        `held`, saved only while that worker still holds the reading's job (LeaseLost otherwise)."""
        t = documents_readings
        async with self.tx() as c:
            if held is not None:
                await held.fence(c)
            await self._put_page(
                c, row.team, row.digest, row.version, row.key, number=number, page=page, retries=retries
            )
            await c.execute(
                sa.update(t).where(self._where(t, row.team, row.digest, row.version, row.key)).values(pages_done=number)
            )

    async def _put_page(
        self,
        c: AsyncConnection,
        team: str,
        digest: str,
        version: str,
        key: str,
        *,
        number: int,
        page: Json,
        retries: int | None = None,
    ) -> None:
        p = documents_reading_pages
        await c.execute(sa.delete(p).where(self._where(p, team, digest, version, key), p.c.page == number))
        await c.execute(
            sa.insert(p).values(
                tenant_id=isolation.tenant(),
                team=team,
                file_digest=digest,
                reader_version=version,
                settings_key=stored_key(key),
                page=number,
                body=_pack(page),
                picture_retries=retries,
            )
        )

    async def claim_retry(self, row: ReadingRow, *, code: str, at: datetime, due_before: datetime) -> bool:
        """Takes a finished reading's picture retry once its wait is over: true for the one caller whose update moved
        its finish time, so two processes asked at once do not both describe the pages again."""
        t = documents_readings
        due = sa.or_(t.c.finished_at.is_(None), t.c.finished_at <= due_before)
        async with self.tx() as c:
            done = await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key), t.c.status == "done")
                .where(t.c.error_code == code, due)
                .values(finished_at=at)
            )
        return bool(done.rowcount)

    async def claim_redraw(self, row: ReadingRow, *, at: datetime, due_before: datetime, tries: int) -> bool:
        """Takes one more try at drawing a finished reading left as text, once its last try (or its finish) is before
        `due_before`, it has had fewer than `tries` and the converter has not refused the file: true for the one caller
        whose update took it, so two processes asked at once do not both draw the file. The reading is not changed."""
        t = documents_readings
        last = sa.func.coalesce(t.c.redrawn_at, t.c.finished_at)
        async with self.tx() as c:
            done = await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key), t.c.status == "done")
                .where(
                    t.c.rendition_id.is_(None), sa.or_(t.c.redraw_stopped.is_(None), t.c.redraw_stopped == sa.false())
                )
                .where(sa.func.coalesce(t.c.redraw_tries, 0) < tries, sa.or_(last.is_(None), last <= due_before))
                .values(redrawn_at=at, redraw_tries=sa.func.coalesce(t.c.redraw_tries, 0) + 1)
            )
        return bool(done.rowcount)

    async def stop_redraw(self, row: ReadingRow, *, held: Held | None = None) -> None:
        """The converter refused the reading's file for good: it is never drawn again. With `held`, only while that
        worker holds the reading's job."""
        t = documents_readings
        async with self.tx() as c:
            if held is not None:
                await held.fence(c)
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(redraw_stopped=True)
            )

    async def read_drawn(self, row: ReadingRow, rendition_id: str) -> ReadingRow | None:
        """Queues a finished reading left as text to be read again from the drawing just made, which it names: the
        queued row, or None when the reading changed meanwhile (read again, drawn or removed)."""
        t = documents_readings
        async with self.tx() as c:
            done = await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key), t.c.status == "done")
                .where(t.c.rendition_id.is_(None))
                .values(status="queued", pages_done=0, attempts=0, rendition_id=rendition_id)
            )
            if done.rowcount:
                await self._job_queued(c, row.team, row.digest, row.version, row.key, reset=True)
        if not done.rowcount:
            return None
        return await self.get(row.team, row.digest, row.version, row.key)

    async def pages_to_retry(self, row: ReadingRow) -> tuple[int, list[tuple[Page, int]]]:
        """Pages a model described so far, and each page still to describe again with its refusals so far."""
        p = documents_reading_pages
        query = sa.select(p.c.body, p.c.picture_retries).where(
            self._where(p, row.team, row.digest, row.version, row.key), team_visible(p)
        )
        async with self.tx() as c:
            found = (await c.execute(query.order_by(p.c.page))).all()
        pages = [(_unpack(body), retries) for body, retries in found]
        described = sum(page.source == "model" for page, _ in pages)
        return described, [(page, int(retries)) for page, retries in pages if retries is not None]

    async def retried(
        self,
        row: ReadingRow,
        pages: list[tuple[Page, int | None]],
        *,
        code: str | None,
        at: datetime,
        described: int | None,
    ) -> None:
        """The pages described again, the reading's mark kept while one still waits, and `reading.finished` sent again
        with `redescribed` when a page now has text, so kb-service indexes its already indexed items from the file
        again under its own key (`described`: the pages a model has described, None when this retry described none); all
        in one transaction."""
        t = documents_readings
        async with self.tx() as c:
            for page, retries in pages:
                body = page.model_dump(mode="json", by_alias=True)
                await self._put_page(
                    c, row.team, row.digest, row.version, row.key, number=page.number, page=body, retries=retries
                )
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(error_code=code, finished_at=at)
            )
            if described is not None:
                said: Json = {"status": "done", "pages": row.pages_total, "redescribed": True}
                await self._events(
                    c, row.team, row.digest, row.version, row.key, name=FINISHED_EVENT, said=said, described=described
                )

    async def put_done(
        self,
        digest: str,
        version: str,
        key: str,
        *,
        facts: Json,
        pages: list[Json],
        file_id: str,
        team: str,
        actor: str,
        duration_ms: int,
        at: datetime,
    ) -> None:
        """A reading made at once, kept whole in one transaction; two readers of the same bytes racing keep one."""
        t, p = documents_readings, documents_reading_pages
        # `at` is when it finished. It was asked for and started `duration_ms` earlier.
        started = at - timedelta(milliseconds=duration_ms)
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    await c.execute(sa.delete(t).where(self._where(t, team, digest, version, key)))
                    await c.execute(sa.delete(p).where(self._where(p, team, digest, version, key)))
                    await c.execute(
                        sa.insert(t).values(
                            tenant_id=isolation.tenant(), team=team, file_digest=digest, reader_version=version,
                            settings_key=stored_key(key), settings_full=full_key(key), status="done",
                            pages_total=len(pages), pages_done=len(pages),
                            facts=json.dumps(facts), attempts=1, file_id=file_id, actor=actor,
                            duration_ms=duration_ms, created_at=started, started_at=started, finished_at=at,
                        )
                    )  # fmt: skip
                    for page in pages:
                        number = page.get("number")
                        if not isinstance(number, int | float | str):
                            raise Malformed(f"page number {number!r} is not a number")
                        await self._put_page(c, team, digest, version, key, number=int(number), page=page)
                    await self._events(
                        c, team, digest, version, key, name=FINISHED_EVENT, said={"status": "done", "pages": len(pages)}
                    )
            except IntegrityError:
                return

    async def finish(
        self,
        row: ReadingRow,
        *,
        status: Literal["done", "failed"],
        at: datetime,
        duration_ms: int | None = None,
        error_code: str | None = None,
        error: str | None = None,
        held: Held | None = None,
    ) -> None:
        """The reading ended, and the event each of the team's files with these bytes is sent, in one transaction;
        with `held`, only while that worker holds the reading's job, which ends with it."""
        t = documents_readings
        async with self.tx() as c:
            if held is not None:
                await held.finish(c, status, error)
            await c.execute(
                sa.update(t)
                .where(self._where(t, row.team, row.digest, row.version, row.key))
                .values(status=status, finished_at=at, duration_ms=duration_ms, error_code=error_code, error=error)
            )
            name = FINISHED_EVENT if status == "done" else FAILED_EVENT
            said: Json = {"status": status, "pages": row.pages_total}
            if error_code:
                said |= {"errorCode": error_code, "error": error}
            await self._events(c, row.team, row.digest, row.version, row.key, name=name, said=said)

    async def _events(
        self,
        c: AsyncConnection,
        team: str,
        digest: str,
        version: str,
        key: str,
        *,
        name: str,
        said: Json,
        described: int | None = None,
    ) -> None:
        f = documents_reading_files
        tenant = isolation.tenant()
        held = (
            await c.execute(
                sa.select(f.c.file_id).where(
                    f.c.tenant_id == tenant, f.c.team == team, f.c.file_digest == digest, team_visible(f)
                )
            )
        ).scalars()
        for file_id in held:
            payload = {"fileId": file_id, "digest": digest, "readerVersion": version, "settingsKey": key, **said}
            await add(
                c, service_outbox, tenant_id=tenant, team_id=team, name=name,
                key=readings_contract.event_key(
                    name, digest=digest, reader_version=version, settings_key=stored_key(key), file_id=file_id,
                    described=described,
                ),
                payload=payload,
            )  # fmt: skip

    async def pages(self, team: str, digest: str, version: str, key: str, *, page: int | None = None) -> list[Page]:
        p = documents_reading_pages
        query = (
            sa.select(p.c.body).where(self._where(p, team, digest, version, key), team_visible(p)).order_by(p.c.page)
        )
        if page is not None:
            query = query.where(p.c.page == page)
        async with self.tx() as c:
            bodies = (await c.execute(query)).scalars().all()
        return [_unpack(b) for b in bodies]

    async def pending(self) -> list[ReadingRow]:
        """Every queued or unfinished reading, across tenants and teams, oldest first: what a restart picks up again,
        each then read in its own team."""
        t = documents_readings
        async with self.system_tx(RECOVER_PENDING) as c:
            query = (
                sa.select(*ROW).where(t.c.status.in_(PENDING), any_team(t, RECOVER_PENDING)).order_by(t.c.created_at)
            )
            return await rows(c, query, ReadingRow)

    async def purge(self, file_id: str, team: str) -> int:
        """Forgets that the team's deleted file held its bytes, and removes the team's readings of those bytes once no
        other file of the team holds them; the number of readings removed."""
        f, t, p = documents_reading_files, documents_readings, documents_reading_pages
        tenant = isolation.tenant()
        async with self.tx() as c:
            ours = sa.and_(f.c.tenant_id == tenant, f.c.team == team, team_visible(f))
            digest = (
                await c.execute(sa.select(f.c.file_digest).where(ours, f.c.file_id == file_id))
            ).scalar_one_or_none()
            if digest is None:
                return 0
            await c.execute(sa.delete(f).where(ours, f.c.file_id == file_id))
            others = sa.select(sa.func.count()).where(ours, f.c.file_digest == digest)
            if (await c.execute(others)).scalar_one():
                return 0
            bytes_of = (t.c.tenant_id == tenant, t.c.team == team, t.c.file_digest == digest, team_visible(t))
            await c.execute(
                sa.delete(p).where(
                    p.c.tenant_id == tenant, p.c.team == team, p.c.file_digest == digest, team_visible(p)
                )
            )
            removed = await c.execute(sa.delete(t).where(*bytes_of))
            # The readings' jobs leave with them (job_key starts with the team and the digest).
            await drop_jobs(c, READING, documents_jobs.c.key.startswith(f"{team}:{digest}:", autoescape=True))
        return int(removed.rowcount or 0)
