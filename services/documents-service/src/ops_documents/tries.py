# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Trying a document type version before it is saved: a person names up to MAX_TRY_FILES files, each is read with the
draft exactly as a saved version reads it, and every value is shown beside the one the file's newest read holds.

A try saves its values in its own rows only. Its reads run through the same `Extractor`, on a store that keeps the one
row in memory (`OneRead`), so no extraction, correction, event, price average or value on the file comes of them. The
work is one `documents_jobs` job per try, each file saved as it ends: a restart goes on with the files not read yet.
A second job, due then, deletes the try KEPT after it was asked for."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import zip_longest
from typing import Any, cast

from ops_documents.document_types import DocumentTypes
from ops_documents.errors import InvalidRequestError, StateError
from ops_documents.extraction import (
    ACCURATE,
    OWN_FIELDS_HIDDEN,
    Extractor,
    ResolvedVersion,
    answer_of,
    request_of,
    version_body,
)
from ops_documents.files import Who
from ops_documents.job_runner import JobRunner
from ops_documents.readings import WORKER_LOST
from ops_documents.store.extractions import ExtractionRow, ExtractionsStore, Status
from ops_documents.store.jobs import Held
from ops_documents.store.tries import (
    KEPT,
    RUNNING,
    TRY,
    TRY_OVER,
    WAITING,
    TriesStore,
    TryFileRow,
    TryRow,
    TryRunningError,
)
from ops_extract import rules
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import an_object, entries, json_object
from ops_store import isolation
from ops_store.jobs import DONE, Job

# How many files one try reads.
MAX_TRY_FILES = 5
# A read that ended with no reply of the model holds no value to compare.
NO_REPLY = "The model gave no answer for this file."
LOST_WORDS = "Reading this file was stopped too often. Try again."


class OneRead(ExtractionsStore):
    """The store of a read whose answer is handed back and kept nowhere: its one row lives here, and a statement is
    refused, so a new step of a read that writes a row fails instead of writing one for a try."""

    def __init__(self, engine: Any, row: ExtractionRow) -> None:
        super().__init__(engine)
        self.row = row

    def tx(self) -> Any:
        raise RuntimeError("a try's read holds no database row")

    def system_tx(self, reason: str) -> Any:
        raise RuntimeError("a try's read holds no database row")

    def _now(self, **values: Any) -> ExtractionRow:
        self.row = self.row.model_copy(update=values)
        return self.row

    async def get(self, extraction_id: str) -> ExtractionRow | None:
        return self.row

    async def start(self, extraction_id: str, at: datetime) -> bool:
        self._now(status="running", attempts=self.row.attempts + 1)
        return True

    async def requeue(self, extraction_id: str) -> ExtractionRow:
        return self._now(status="queued")

    async def finish(
        self,
        extraction_id: str,
        *,
        status: Status,
        at: datetime,
        outcome: str | None = None,
        result: Json | None = None,
        error_code: str | None = None,
        error: str | None = None,
        tokens: tuple[int, int] | None = None,
        fingerprint: str | None = None,
    ) -> None:
        self._now(
            status=status, outcome=outcome, result=result, error_code=error_code, error=error, finished_at=at
        )  # fmt: skip


def records_of(result: Json) -> list[Json]:
    """The plain values a read's result holds, one object per record."""
    if "records" in result:
        return [json_object(an_object(r, "a record").get("values")) for r in entries(result["records"])]
    return [rules.plain(json_object(result.get("fields")))]


def compared(keys: Sequence[str], tried: list[Json], stored: list[Json] | None) -> list[Json]:
    """Each record's fields as tried, beside the stored read's record of the same place and whether they differ. With
    no stored read there is nothing beside the value, and `changed` is null."""
    out: list[Json] = []
    pairs = zip_longest(tried, stored if stored is not None else [])
    for now, before in pairs:
        fields: Json = {}
        for key in keys:
            value, held = (now or {}).get(key), (before or {}).get(key)
            changed: JsonValue = None if stored is None else value != held
            fields[key] = {"value": value, "stored": held, "changed": changed}
        out.append({"fields": fields})
    return out


@dataclass
class Tries:
    store: TriesStore
    types: DocumentTypes
    extractor: Extractor
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def __post_init__(self) -> None:
        self.extractor.jobs.register(TRY, self._job)
        self.extractor.jobs.register(TRY_OVER, self._over)

    async def start(self, who: Who, type_id: str, body: Json, file_ids: Sequence[str]) -> Json | None:
        """A try of the version `body` names on the files, queued. Refused as saving the version and as reading the
        files would be, before any row is written: a role that cannot change the type, a person whose team hides
        personal data (the draft's fields are their own words), page images the person or the team may not send, a
        file the person may not read, or a try of the type still running."""
        self.types.may_change(who)
        if await self.extractor.sees_masked(who):
            raise InvalidRequestError(OWN_FIELDS_HIDDEN)
        if len(set(file_ids)) != len(file_ids) or not 0 < len(file_ids) <= MAX_TRY_FILES:
            raise InvalidRequestError(f"fileIds names 1 to {MAX_TRY_FILES} different files")
        draft = await self.types.draft(who, type_id, body)
        if draft is None:
            return None
        if draft["readingTier"] == ACCURATE:
            await self.extractor.accurate_allowed(who)
        await self.extractor.files.readable_all(who, file_ids)
        estimate = await self.types.spend(who, type_id, len(file_ids))
        if (last := await self.store.running(who.team, type_id)) is not None:
            await self._carried(last)
        new = TryRow(
            id=f"try_{uuid.uuid4().hex[:16]}",
            tenant_id=who.tenant_id,
            team=who.team,
            type_id=type_id,
            status=RUNNING,
            draft=cast(Json, draft),
            files=len(file_ids),
            asked_by=who.actor,
            asked_at=self.clock(),
            finished_at=None,
        )
        files = [
            TryFileRow(
                id=f"tryf_{uuid.uuid4().hex[:16]}", ordinal=i, file_id=f, status=WAITING, records=None,
                error_code=None, error=None,
            )
            for i, f in enumerate(file_ids)
        ]  # fmt: skip
        try:
            await self.store.start(new, files)
        except TryRunningError:
            raise StateError("A try of this document type is still running. Wait until it ends.") from None
        await self.extractor.jobs.pump()
        return {**self._view(new, files, {}, masked=False), "estimate": estimate}

    async def get(self, who: Who, type_id: str, try_id: str, *, masked: bool) -> Json | None:
        """The try as `who` sees it now. A file they may not read (or that was deleted) is left out, with the value of
        its newest read, and counted in hiddenFiles. `masked` is `sees_masked(who)`, asked by the route before the
        first row: a person whose team hides personal data then sees how each file went and no value at all. The rows
        are read in one transaction, closed before Files is asked."""
        async with isolation.request_transaction():
            if await self.types.name(who, type_id) is None:
                return None
            tried = await self.store.get(try_id)
            if tried is None or tried.type_id != type_id or tried.team != who.team:
                return None
            if tried.asked_at + KEPT <= self.clock():
                return None
            tried = await self._carried(tried)
            files = await self.store.files(try_id)
            reads = self.extractor.store
            stored = await reads.newest_reads(who.team, type_id, [f.file_id for f in files])
        hidden = await self.extractor.files.unreadable(who, (f.file_id for f in files))
        shown = [f for f in files if f.file_id not in hidden]
        return self._view(tried, shown, {} if masked else stored, masked=masked)

    @staticmethod
    def _view(tried: TryRow, files: list[TryFileRow], stored: dict[str, ExtractionRow], *, masked: bool) -> Json:
        keys = [str(f["key"]) for f in cast(ResolvedVersion, tried.draft)["fields"]]
        seen: list[JsonValue] = []
        for f in files:
            read = stored.get(f.file_id)
            before = records_of(read.result or {}) if read is not None else None
            records = compared(keys, f.records, before) if f.records is not None and not masked else []
            seen.append(
                {
                    "fileId": f.file_id,
                    "status": f.status,
                    "error": {"code": f.error_code, "message": f.error} if f.error_code else None,
                    "extractionId": read.id if read is not None else None,
                    "records": [*records],
                }
            )
        return {
            "id": tried.id,
            "typeId": tried.type_id,
            "status": tried.status,
            "files": seen,
            "hiddenFiles": tried.files - len(files),
            "valuesHidden": masked,
            "askedBy": tried.asked_by,
            "askedAt": tried.asked_at.isoformat(),
            "finishedAt": tried.finished_at.isoformat() if tried.finished_at else None,
        }

    async def _carried(self, tried: TryRow) -> TryRow:
        """A running try whose job failed (its worker was lost too often) ends, so the type can be tried again."""
        if tried.status != RUNNING or await self.store.lost(tried.id) is None:
            return tried
        await self.store.give_up(tried, self.clock(), WORKER_LOST, LOST_WORDS)
        return await self.store.get(tried.id) or tried

    async def _job(self, job: Job) -> None:
        """One claimed try, as its own tenant and team: the files not read yet are read, one after another, and the
        try ends. A busy model makes the job wait (Busy), and the files already read stay as they are."""
        held = Held(self.extractor.jobs.jobs, job)
        with isolation.scope(job.tenant_id, job.team):
            tried = await self.store.get(job.key)
            if tried is None or tried.status != RUNNING:
                await held.jobs.finish(job, DONE)
                return
            for f in await self.store.files(tried.id):
                if f.status == WAITING:
                    await self.store.save(held, tried, await self._read(tried, f))
            await self.store.end(held, tried.id, self.clock())

    async def _over(self, job: Job) -> None:
        """The try's time is up: it is deleted, however its reading ended."""
        with isolation.scope(job.tenant_id, job.team):
            await self.store.delete(Held(self.extractor.jobs.jobs, job), job.key)

    async def _read(self, tried: TryRow, f: TryFileRow) -> TryFileRow:
        """The file read with the draft, as a queued extraction reads it."""
        row = ExtractionRow(
            id=f.id,
            tenant_id=tried.tenant_id,
            team=tried.team,
            file_id=f.file_id,
            file_digest="",
            request=request_of(version_body(cast(ResolvedVersion, tried.draft)), saved=True),
            alias=self.extractor.alias,
            status="queued",
            outcome=None,
            result=None,
            error_code=None,
            error=None,
            attempts=0,
            request_hash="",
            asked_by=tried.asked_by,
            asked_at=tried.asked_at,
            finished_at=None,
        )
        store = self.extractor.store
        kept = OneRead(store.engine, row)
        # A runner of its own, never pumped: an extractor registers its handler on the runner it is given.
        reader = replace(self.extractor, store=kept, runner=JobRunner(self.extractor.jobs.jobs))
        await reader.read(row)
        done = answer_of(kept.row)
        result = kept.row.result or {}
        if kept.row.status == "done" and not result.get("reason"):
            return f.model_copy(update={"status": "done", "records": records_of(result)})
        if kept.row.status == "done":
            why: Json = {"code": json_object(result["reason"]).get("code"), "message": NO_REPLY}
            return f.model_copy(update={"status": "failed", "error_code": why["code"], "error": why["message"]})
        why = json_object(done.get("error") or done.get("reason"))
        status = "unreadable" if kept.row.status == "unreadable" else "failed"
        return f.model_copy(update={"status": status, "error_code": why.get("code"), "error": why.get("message")})


__all__ = ["KEPT", "MAX_TRY_FILES", "OneRead", "Tries", "compared", "records_of"]
