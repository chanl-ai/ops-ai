# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Extractions at rest: one row per extraction, its status kept on the row so a restart picks up what was
queued or running, and one row per checker correction beside the value it corrected.

The request and the answer are JSON kept as text and never queried (database portability D5). `key_hash` is never
null: the SHA-256 of the caller's Idempotency-Key, or of the extraction id when none was sent, so the unique index
dedupes every row (a unique index over a nullable column dedupes nothing for NULL rows)."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Literal, NotRequired, TypedDict

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_documents.store.columns import JSON_TEXT
from ops_documents.store.document_types import EXAMPLES_KEPT_PER_FIELD, document_type_examples
from ops_documents.store.jobs import (
    EXTRACTION,
    documents_jobs,
    drop_jobs,
    fence_held,
    job_state,
    jobs_for,
    queue_job,
)
from ops_documents.store.metadata import RECOVER_PENDING, ROLE, SYSTEM_ROLE, metadata
from ops_service_kit.http import Json, JsonValue, Out
from ops_service_kit.listing import ListParams
from ops_service_kit.narrow import a_list, an_object, json_object
from ops_store import isolation
from ops_store.audit import record as record_audit
from ops_store.dialect import json_named_text
from ops_store.listing import ListPage, list_page
from ops_store.outbox import add, outbox_table
from ops_store.rows import one, rows
from ops_store.schema import TENANT_SCOPED, team_owned
from ops_store.store import Store
from ops_store.team_scope import any_team, team_visible

Status = Literal["queued", "running", "done", "failed", "unreadable"]
PENDING: tuple[Status, ...] = ("queued", "running")

extractions = sa.Table(
    "extractions",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("file_id", sa.String(64), nullable=False),
    # The file's content digest when asked, so a later version of the file is a different extraction.
    sa.Column("file_digest", sa.String(64), nullable=False),
    # {fields, many, ocr, reviewBelow}: everything a re-run after a restart needs, with no caller present.
    sa.Column("request", sa.Text, nullable=False),
    sa.Column("schema_digest", sa.String(64), nullable=False),
    sa.Column("alias", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("outcome", sa.String(16)),  # ok | review, once done
    sa.Column("result", sa.Text),
    sa.Column("error_code", sa.String(64)),
    sa.Column("error", sa.Text),
    sa.Column("attempts", sa.Integer, nullable=False),
    sa.Column("key_hash", sa.String(64), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
    # Raised by every change to the answer, so a correction made against an older answer is refused (409).
    sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
    sa.Column("asked_by", sa.String(320), nullable=False),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True)),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    # The document type read with, and the model's measured tokens, so a test estimate prices what reading that type
    # spends rather than a fixed guess.
    sa.Column("type_id", sa.String(64)),
    sa.Column("input_tokens", sa.Integer),
    sa.Column("output_tokens", sa.Integer),
    # A model read's layout without its values (ops_extract.templates.fingerprint), so template offers group stored
    # values instead of reading every file's layout again.
    sa.Column("layout_fingerprint", sa.String(32)),
    # The split segment that first asked for this read (ops_documents.splits); a later segment with the same pages and
    # type reuses the read by its key, so this names the first asker only.
    sa.Column("segment_id", sa.String(64)),
    sa.UniqueConstraint("tenant_id", "key_hash", name="uq_extractions_key"),
    sa.Index("ix_extractions_status", "status"),
    sa.Index("ix_extractions_file", "tenant_id", "file_id"),
    sa.Index("ix_extractions_type_reads", "tenant_id", "team", "type_id", "status", "finished_at"),
    # The jobs list's order within a team (store/jobs_page.py).
    sa.Index("ix_extractions_team_asked", "tenant_id", "team", "asked_at", "id"),
    info={**TENANT_SCOPED, **team_owned("team")},
)

# A correction keeps what it replaced, so per-field accuracy can be counted from these rows.
# Service events documents-service reports (extraction.*), written in the transaction of the change they report and
# relayed to agents-service (the outbox).
service_outbox = outbox_table(metadata, "documents_outbox", info=TENANT_SCOPED)
# A correction's event waits this long before it is sent, and a newer correction of the same extraction replaces it, so
# a person correcting several fields in a row starts one Save data run with the final read, not one per field.
CORRECTION_SETTLE_SECONDS = 5.0
# Reported from the transaction that ends every read (done, unreadable, failed), keyed by the extraction id: a workflow
# step that parked on a long read resumes on it.
FINISHED_EVENT = "extraction.finished"
# Reported beside it when a read of a document type finished with fields (outcome ok or review), keyed by the
# extraction id: its event workflow saves what the file was read as, so a file read by any workflow, agent or API call
# shows it in Files, not only one whose workflow has a Save data on file step.
READ_EVENT = "extraction.read"
SUPERSEDED = "superseded by a newer correction"
# Ids in one IN list: well under SQL Server's 2,100 parameters a statement, with room for the tenant and team.
IN_CHUNK = 1000
# Reads of one file whose requests `newest_reads` reads at a time, and the newest measured reads an estimate looks at.
READS_LOOKED_AT = 100

extraction_corrections = sa.Table(
    "extraction_corrections",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("extraction_id", sa.String(64), nullable=False),
    # The leaf's path: a top-level key, or a group or list path such as line_items[2].amount.
    sa.Column("field", sa.String(256), nullable=False),
    # set | confirm | add_row | remove_row; rows written before actions existed are set.
    sa.Column("action", sa.String(16), nullable=False, server_default="set"),
    # The record's position for an extraction of several records; null for a single one.
    sa.Column("record", sa.Integer),
    sa.Column("original", sa.Text, nullable=False),
    sa.Column("original_confidence", sa.Float(), nullable=False),
    sa.Column("corrected", sa.Text, nullable=False),
    sa.Column("corrected_by", sa.String(320), nullable=False),
    sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=False),
    sa.Index("ix_extraction_corrections_extraction", "tenant_id", "extraction_id"),
    # The extraction's team, copied when the correction is written.
    sa.Column("team", sa.String(64), nullable=False),
    info={**TENANT_SCOPED, **team_owned("team")},
)


# The audit log's words for what was done to a document's fields. An entry names the person, the file and the fields;
# a value read from the file or typed by a person is never in it.
READ_ACTION = "document.read"
CORRECTED_ACTION = "document.corrected"
CONFIRMED_ACTION = "document.confirmed"
# Fields named on the entry's one line; its detail names every one.
NAMED_IN_SUMMARY = 5


def _field_names(paths: Sequence[str]) -> str:
    more = len(paths) - NAMED_IN_SUMMARY
    return ", ".join(paths[:NAMED_IN_SUMMARY]) + (f" and {more} more" if more > 0 else "")


class RevisionChangedError(Exception):
    """The extraction's revision moved on since the change was made against it."""


class NewExtraction(TypedDict):
    """A new extraction's row, its request as JSON (written as text)."""

    id: str
    tenant_id: str
    team: str
    file_id: str
    file_digest: str
    request: Json
    schema_digest: str
    alias: str
    status: Status
    attempts: int
    key_hash: str
    request_hash: str
    type_id: JsonValue
    asked_by: str
    asked_at: datetime
    segment_id: NotRequired[str | None]


class NewCorrection(TypedDict):
    """A checker's correction, the value it replaced beside the one put in its place."""

    tenant_id: str
    extraction_id: str
    # The leaf's path (`line_items[2].amount`), or the row's (`line_items[2]`) for an added or removed row.
    field: str
    action: str
    record: int | None
    original: JsonValue
    original_confidence: float
    corrected: JsonValue
    corrected_by: str
    corrected_at: datetime


class NewExample(TypedDict):
    """The example a correction teaches its document type."""

    tenant_id: str
    id: str
    team: str
    type_id: str
    field: str
    line: JsonValue
    value: JsonValue
    extraction_id: str
    record: int
    corrected_by: str
    created_at: datetime


class CorrectedEvent(TypedDict):
    """extraction.corrected as the outbox writes it."""

    tenant_id: str
    team_id: str
    name: str
    key: str
    payload: Json
    actor: str


def file_read(file_id: str, extraction_id: str, doc_type: Json, answer: Json, *, name: str | None = None) -> Json:
    """What an event tells the workflow that saves a read on its file (Save data on file's `read`): the document type,
    its name, how it was read and the fields waiting for a person. One shape for extraction.read and
    extraction.corrected, so both saves record the same thing."""
    payload: Json = {
        "fileId": file_id,
        "extractionId": extraction_id,
        "documentType": dict(doc_type),
        "needsReview": list(a_list(answer.get("needsReview") or [], "needsReview")),
    }
    for key in ("path", "templateId", "classification"):
        if answer.get(key):
            payload[key] = answer[key]
    if typed := name or doc_type.get("name"):
        payload["typeName"] = str(typed)
    return payload


class ExtractionRow(Out):
    """An extraction's row, its request and answer read from their JSON."""

    id: str
    tenant_id: str
    team: str
    file_id: str
    file_digest: str
    request: Annotated[Json, JSON_TEXT]
    alias: str
    status: Status
    outcome: str | None
    result: Annotated[Json | None, JSON_TEXT]
    error_code: str | None
    error: str | None
    attempts: int
    request_hash: str
    revision: int = 0
    asked_by: str
    asked_at: datetime
    finished_at: datetime | None
    layout_fingerprint: str | None = None


class CorrectionRow(Out):
    """One correction: the value it replaced, with its confidence, and the one a person put in its place."""

    field: str
    action: str = "set"
    record: int | None
    original: Annotated[Any, JSON_TEXT]
    original_confidence: float
    corrected: Annotated[Any, JSON_TEXT]
    corrected_by: str
    corrected_at: datetime


def _named(table: sa.Table, model: type[Out]) -> tuple[sa.Column[Any], ...]:
    """The table's columns the row model names, in the model's order."""
    return tuple(table.c[name] for name in model.model_fields)


ROW = _named(extractions, ExtractionRow)
CORRECTION = _named(extraction_corrections, CorrectionRow)


class ExtractionsStore(Store):
    role = ROLE
    system_role = SYSTEM_ROLE

    async def insert(self, values: NewExtraction) -> ExtractionRow:
        """The new row, or the row that already holds its Idempotency-Key (the caller compares request hashes)."""
        row = {**values, "request": json.dumps(values["request"], sort_keys=True)}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    await c.execute(sa.insert(extractions).values(**row))
            except IntegrityError:
                held = await self._one(
                    extractions.c.tenant_id == values["tenant_id"], extractions.c.key_hash == values["key_hash"]
                )
                if held is None:
                    raise
                return held
        found = await self.get(values["id"])
        assert found is not None
        return found

    async def held(self, key_hash: str) -> ExtractionRow | None:
        """The extraction an Idempotency-Key already holds, if any."""
        tenant = isolation.tenant()
        return await self._one(extractions.c.tenant_id == tenant, extractions.c.key_hash == key_hash)

    async def get(self, extraction_id: str) -> ExtractionRow | None:
        tenant = isolation.tenant()
        return await self._one(extractions.c.tenant_id == tenant, extractions.c.id == extraction_id)

    async def files_of(self, team: str, extraction_ids: Sequence[str]) -> dict[str, str]:
        """{extraction id: its file id} for the team's extractions among `extraction_ids`: what a list of items made
        from reads (a type's examples, a test run's samples) asks Files about. A purged read is absent. The ids go in
        chunks of IN_CHUNK, one query each, since SQL Server refuses a statement with more than 2,100 parameters."""
        ids = list(dict.fromkeys(extraction_ids))
        e = extractions.c
        found: dict[str, str] = {}
        async with self.tx() as c:
            for start in range(0, len(ids), IN_CHUNK):
                q = sa.select(e.id, e.file_id).where(
                    e.tenant_id == isolation.tenant(),
                    e.team == team,
                    e.id.in_(ids[start : start + IN_CHUNK]),
                    team_visible(extractions),
                )
                found.update({str(i): str(f) for i, f in (await c.execute(q)).all()})
        return found

    async def finished(self, extraction_ids: Sequence[str]) -> dict[str, ExtractionRow]:
        """{id: row} of the extractions among `extraction_ids` that are done, read in chunks as `files_of` does."""
        ids = list(dict.fromkeys(extraction_ids))
        e = extractions.c
        found: dict[str, ExtractionRow] = {}
        async with self.tx() as c:
            for start in range(0, len(ids), IN_CHUNK):
                q = sa.select(*ROW).where(
                    e.tenant_id == isolation.tenant(),
                    e.id.in_(ids[start : start + IN_CHUNK]),
                    e.status == "done",
                    team_visible(extractions),
                )
                found |= {r.id: r for r in await rows(c, q, ExtractionRow)}
        return found

    async def newest_reads(self, team: str, type_id: str, file_ids: Sequence[str]) -> dict[str, ExtractionRow]:
        """{file id: the team's newest finished read of the whole file as the type}, for the files that have one. A
        read of some pages only, a split's document's or one asked with `pages`, is passed over: its values are not the
        file's. The pages are named in the request's JSON, so the requests are read here, READS_LOOKED_AT of a file at
        a time from its newest, until each file has a whole read or no more reads."""
        async with self.tx() as c:
            newest = await self._newest(c, team, type_id, file_ids)
            if not newest:
                return {}
            e = extractions.c
            q = sa.select(*ROW).where(
                e.tenant_id == isolation.tenant(), e.id.in_([i for i, _ in newest.values()]), team_visible(extractions)
            )
            return {r.file_id: r for r in await rows(c, q, ExtractionRow)}

    async def files_read(self, team: str, type_id: str, at_most: int) -> dict[str, tuple[str, datetime]]:
        """{file id: (its newest whole read as the type, when it ended)}, the file read last first, among the `at_most`
        files the type read last. One read only in part, or as a document inside a file, is left out as `newest_reads`
        does."""
        e = extractions.c
        last = (
            sa.select(e.file_id)
            .where(
                e.tenant_id == isolation.tenant(),
                e.team == team,
                e.type_id == type_id,
                e.status == "done",
                e.segment_id.is_(None),
                team_visible(extractions),
            )
            .group_by(e.file_id)
            .order_by(sa.func.max(e.finished_at).desc(), e.file_id)
            .limit(at_most)
        )
        async with self.tx() as c:
            files = [str(f) for f in (await c.execute(last)).scalars()]
            newest = await self._newest(c, team, type_id, files)
        return {f: newest[f] for f in files if f in newest}

    async def _newest(
        self, c: Any, team: str, type_id: str, file_ids: Sequence[str]
    ) -> dict[str, tuple[str, datetime]]:
        """{file id: (its newest finished read of the whole file as the type, when it ended)} (`newest_reads`)."""
        e = extractions.c
        place = sa.func.row_number().over(partition_by=e.file_id, order_by=(e.finished_at.desc(), e.id.desc()))
        newest: dict[str, tuple[str, datetime]] = {}
        looking, seen = set(file_ids), 0
        while looking:
            ranked = (
                sa.select(e.id, e.file_id, e.request, e.finished_at, place.label("place"))
                .where(
                    e.tenant_id == isolation.tenant(),
                    e.team == team,
                    e.type_id == type_id,
                    e.file_id.in_(sorted(looking)),
                    e.status == "done",
                    e.segment_id.is_(None),
                    team_visible(extractions),
                )
                .subquery()
            )
            q = (
                sa.select(ranked)
                .where(ranked.c.place > seen, ranked.c.place <= seen + READS_LOOKED_AT)
                .order_by(ranked.c.place)
            )
            found = (await c.execute(q)).all()
            for r in found:
                if json.loads(r.request).get("pages") is None:
                    newest.setdefault(str(r.file_id), (str(r.id), r.finished_at))
            seen += READS_LOOKED_AT
            # A file whose last place is short of the batch's end has no older read.
            looking = {str(r.file_id) for r in found if r.place == seen} - newest.keys()
        return newest

    async def _one(self, *where: Any) -> ExtractionRow | None:
        async with self.tx() as c:
            return await one(c, sa.select(*ROW).where(*where, team_visible(extractions)), ExtractionRow)

    async def start(self, extraction_id: str, at: datetime) -> bool:
        """Marks a queued or running row running and counts the attempt; False when it is already finished."""
        tenant = isolation.tenant()
        async with self.tx() as c:
            await fence_held(c)  # a worker that lost the extraction's job writes nothing (LeaseLost)
            done = await c.execute(
                sa.update(extractions)
                .where(
                    extractions.c.tenant_id == tenant,
                    extractions.c.id == extraction_id,
                    extractions.c.status.in_(PENDING),
                )
                .values(status="running", attempts=extractions.c.attempts + 1, started_at=at)
            )
        return done.rowcount == 1

    async def queue_job(self, row: ExtractionRow) -> None:
        """The extraction's job queued to be run in the background, or its finished job queued again, tries kept."""
        async with self.tx() as c:
            await queue_job(c, jobs_for(self.engine, "documents:asker"), team=row.team, kind=EXTRACTION, key=row.id)

    async def job_failed(self, row: ExtractionRow) -> str | None:
        """Why the extraction's job failed while the extraction still waits (its worker lost too often), else None."""
        async with self.tx() as c:
            state = await job_state(c, kind=EXTRACTION, key=row.id)
        if state is None or state[0] != "failed":
            return None
        return state[1] or "failed"

    async def tries_used(self, row: ExtractionRow) -> int:
        """How often the extraction's job was claimed; 0 when it never ran in the background."""
        t = documents_jobs
        q = sa.select(t.c.attempts).where(t.c.tenant_id == row.tenant_id, t.c.kind == EXTRACTION, t.c.key == row.id)
        async with self.tx() as c:
            return int((await c.execute(q)).scalar_one_or_none() or 0)

    async def requeue(self, extraction_id: str) -> ExtractionRow:
        """A failed extraction queued again, its error cleared, for a retry under the same Idempotency-Key; or a running
        one queued again for its job to wait (a busy model). A finished extraction is never queued again: its answer
        stays, whoever asks."""
        tenant = isolation.tenant()
        async with self.tx() as c:
            await fence_held(c)
            await c.execute(
                sa.update(extractions)
                .where(
                    extractions.c.tenant_id == tenant,
                    extractions.c.id == extraction_id,
                    extractions.c.status.in_(("failed", "running")),
                )
                .values(
                    status="queued",
                    error_code=None,
                    error=None,
                    result=None,
                    outcome=None,
                    finished_at=None,
                    revision=extractions.c.revision + 1,
                )
            )
        found = await self.get(extraction_id)
        assert found is not None
        return found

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
        tenant = isolation.tenant()
        change = (
            sa.update(extractions)
            .where(extractions.c.tenant_id == tenant, extractions.c.id == extraction_id)
            .values(
                status=status,
                outcome=outcome,
                result=json.dumps(result) if result is not None else None,
                error_code=error_code,
                error=error,
                finished_at=at,
                # A finished answer is a new answer: a correction made against the one before is stale.
                revision=extractions.c.revision + 1,
            )
        )
        if tokens is not None:
            change = change.values(input_tokens=tokens[0], output_tokens=tokens[1])
        if fingerprint is not None:
            change = change.values(layout_fingerprint=fingerprint)
        async with self.tx() as c:
            await fence_held(c)
            await c.execute(change)
            e = extractions
            q = sa.select(e.c.team, e.c.file_id, e.c.type_id, e.c.asked_by, e.c.request).where(
                e.c.tenant_id == tenant, e.c.id == extraction_id, team_visible(e)
            )
            row = (await c.execute(q)).first()
            if row is not None:
                review = a_list((result or {}).get("needsReview") or [], "needsReview")
                payload = {
                    "extractionId": extraction_id,
                    "fileId": row.file_id,
                    "status": status,
                    "outcome": outcome,
                    "documentType": row.type_id,
                    "needsReview": len(review),
                    "errorCode": error_code,
                }
                await add(
                    c, service_outbox, tenant_id=tenant, team_id=row.team, name=FINISHED_EVENT,
                    key=extraction_id, payload=payload, actor=row.asked_by,
                )  # fmt: skip
                await record_audit(
                    c, service_outbox, tenant_id=tenant, team_id=row.team, actor=row.asked_by, action=READ_ACTION,
                    target_kind="file", target_id=row.file_id,
                    summary=(
                        f"Read the fields of file {row.file_id}"
                        if status == "done"
                        else f"Could not read the fields of file {row.file_id}"
                    ),
                    detail={
                        "extractionId": extraction_id, "documentType": row.type_id, "status": status,
                        "outcome": outcome, "errorCode": error_code,
                    },
                )  # fmt: skip
                doc_type = an_object(json.loads(row.request), "a stored request").get("documentType")
                # A result with a reason is a read no model reply answered: every value is null, and extraction.read
                # saves its fields on the file, so a read of nulls must not become the file's data.
                answered = not (result or {}).get("reason")
                if status == "done" and outcome in ("ok", "review") and answered and isinstance(doc_type, dict):
                    read = file_read(row.file_id, extraction_id, doc_type, result or {})
                    await add(
                        c, service_outbox, tenant_id=tenant, team_id=row.team, name=READ_EVENT,
                        key=extraction_id, payload=read, actor=row.asked_by,
                    )  # fmt: skip

    async def tokens_per_read(self, type_id: str | None, *, last: int = 20) -> dict[str | None, tuple[float, float]]:
        """The mean input and output tokens of one read, every model call it made together, by the reading level it
        used (None for a read that failed before its result named one): over the last `last` of each level among the
        tenant's newest measured reads, of one document type when `type_id` is given."""
        tenant = isolation.tenant()
        where = [extractions.c.tenant_id == tenant, extractions.c.output_tokens.is_not(None)]
        if type_id is not None:
            where.append(extractions.c.type_id == type_id)
        recent = (
            sa.select(
                extractions.c.finished_at, extractions.c.input_tokens, extractions.c.output_tokens, extractions.c.result
            )
            .where(*where, team_visible(extractions))
            .order_by(extractions.c.finished_at.desc())
            .limit(READS_LOOKED_AT)
            .subquery()
        )
        level = json_named_text(recent.c.result, "readingTier")
        query = sa.select(recent.c.input_tokens, recent.c.output_tokens, level.label("level"))
        query = query.order_by(recent.c.finished_at.desc())
        reads: dict[str | None, list[tuple[int, int]]] = {}
        async with self.tx() as c:
            for r in await c.execute(query):
                used = json_object(json.loads(r.level)).get("used") if r.level else None
                reads.setdefault(None if used is None else str(used), []).append((r.input_tokens, r.output_tokens))
        return {
            used: (sum(t[0] for t in each) / len(each), sum(t[1] for t in each) / len(each))
            for used, each in ((used, all_of[:last]) for used, all_of in reads.items())
        }

    async def recent_reads(self, team: str, type_id: str, *, last: int) -> list[ExtractionRow]:
        """The team's last `last` finished reads of a document type, newest first (the template offers)."""
        tenant = isolation.tenant()
        query = (
            sa.select(*ROW)
            .where(
                extractions.c.tenant_id == tenant,
                extractions.c.team == team,
                extractions.c.type_id == type_id,
                extractions.c.status == "done",
                team_visible(extractions),
            )
            .order_by(extractions.c.finished_at.desc())
            .limit(last)
        )
        async with self.tx() as c:
            return await rows(c, query, ExtractionRow)

    async def keep_fingerprint(self, extraction_id: str, fingerprint: str) -> None:
        """A read saved before fingerprints were stored gets its own once."""
        tenant = isolation.tenant()
        async with self.tx() as c:
            await c.execute(
                sa.update(extractions)
                .where(extractions.c.tenant_id == tenant, extractions.c.id == extraction_id)
                .values(layout_fingerprint=fingerprint)
            )

    async def pending(self) -> list[ExtractionRow]:
        """Every queued or running extraction, across tenants: what a restart picks up again, each then read as its
        own tenant and team."""
        t = extractions
        query = (
            sa.select(*ROW)
            .where(t.c.status.in_(PENDING), any_team(t, RECOVER_PENDING))
            .order_by(extractions.c.asked_at)
        )
        async with self.system_tx(RECOVER_PENDING) as c:
            return await rows(c, query, ExtractionRow)

    async def for_file(self, team: str, file_id: str, params: ListParams) -> tuple[list[ExtractionRow], ListPage]:
        """One page of the team's extractions of one file on the shared list contract, newest first; the rows, and
        the page whose `data` the caller fills with their answers."""
        t = extractions.c
        query = sa.select(*ROW).where(
            t.tenant_id == isolation.tenant(), t.team == team, t.file_id == file_id, team_visible(extractions)
        )
        async with self.tx() as c:
            page = await list_page(
                c, query, params, search=[t.alias, t.asked_by, t.status], default_sort=t.asked_at.desc()
            )
        return [ExtractionRow.model_validate(r) for r in page["data"]], page

    async def correct(
        self,
        changes: list[NewCorrection],
        result: Json,
        *,
        revision: int | None = None,
        outcome: str | None = None,
        event: CorrectedEvent | None = None,
        example: NewExample | None = None,
    ) -> None:
        """Records a change's correction rows and writes the extraction's answer (and its outcome, when the verdict was
        worked out again), its event when given and the example it teaches its document type, in one transaction.
        Every change adds 1 to the revision; one made against `revision` writes only while the row still has it, so
        two people changing the same answer, or one sending the same change twice, cannot both land
        (RevisionChangedError)."""
        first = changes[0]
        async with self.tx() as c:
            x = extractions.c
            change = (
                sa.update(extractions)
                .where(x.tenant_id == first["tenant_id"], x.id == first["extraction_id"])
                .values(result=json.dumps(result), revision=x.revision + 1)
            )
            if revision is not None:
                change = change.where(x.revision == revision)
            if outcome is not None:
                change = change.values(outcome=outcome)
            if (await c.execute(change)).rowcount != 1:
                raise RevisionChangedError(f"{first['extraction_id']} changed since revision {revision}; read it again")
            if example is not None:
                await _keep_example(c, example)
            if event is not None:
                now = time.time()
                o = service_outbox
                await c.execute(
                    o.update()
                    .where(
                        o.c.tenant_id == event["tenant_id"],
                        o.c.name == event["name"],
                        o.c.event_key.like(f"{first['extraction_id']}:%"),
                        o.c.sent_at.is_(None),
                    )
                    # Never sent and never due again: a superseded event must not look delivered.
                    .values(next_at=None, last_error=SUPERSEDED)
                )
                await add(c, service_outbox, **event, now=now, due_at=now + CORRECTION_SETTLE_SECONDS)
            for values in changes:
                await c.execute(
                    sa.insert(extraction_corrections).values(
                        **{
                            **values,
                            "original": json.dumps(values["original"]),
                            "corrected": json.dumps(values["corrected"]),
                            "team": sa.select(extractions.c.team)
                            .where(extractions.c.id == values["extraction_id"], team_visible(extractions))
                            .scalar_subquery(),
                        }
                    )
                )

            await self._audit_changes(c, changes)

    async def _audit_changes(self, c: AsyncConnection, changes: list[NewCorrection]) -> None:
        """One entry for the fields a person changed and one for those they confirmed, on the change's connection."""
        first = changes[0]
        x = extractions.c
        q = sa.select(x.team, x.file_id).where(
            x.tenant_id == first["tenant_id"], x.id == first["extraction_id"], team_visible(extractions)
        )
        row = (await c.execute(q)).one()
        confirmed = [v["field"] for v in changes if v["action"] == "confirm"]
        changed = [v["field"] for v in changes if v["action"] != "confirm"]
        for action, verb, paths in (
            (CORRECTED_ACTION, "Corrected", changed),
            (CONFIRMED_ACTION, "Confirmed", confirmed),
        ):
            if paths:
                await record_audit(
                    c, service_outbox, tenant_id=first["tenant_id"], team_id=row.team, actor=first["corrected_by"],
                    action=action, target_kind="file", target_id=row.file_id,
                    summary=f"{verb} {_field_names(paths)} of file {row.file_id}",
                    detail={"extractionId": first["extraction_id"], "record": first["record"], "fields": [*paths]},
                )  # fmt: skip

    async def corrections(self, extraction_id: str) -> list[CorrectionRow]:
        k = extraction_corrections.c
        query = (
            sa.select(*CORRECTION)
            .where(
                k.tenant_id == isolation.tenant(),
                k.extraction_id == extraction_id,
                team_visible(extraction_corrections),
            )
            .order_by(k.id)
        )
        async with self.tx() as c:
            return await rows(c, query, CorrectionRow)

    async def purge(self, team: str, file_id: str) -> int:
        """Removes the team's extractions of a deleted file, their corrections and the examples those taught; the number
        of extractions removed.
        Another team's reads of the file are its own purge's to remove."""
        tenant = isolation.tenant()
        async with self.tx() as c:
            ids = [
                r[0]
                for r in await c.execute(
                    sa.select(extractions.c.id).where(
                        extractions.c.tenant_id == tenant,
                        extractions.c.team == team,
                        extractions.c.file_id == file_id,
                        team_visible(extractions),
                    )
                )
            ]
            if ids:
                # A deleted file's printed lines leave with it, in the examples its corrections taught too.
                await c.execute(
                    sa.delete(document_type_examples).where(
                        document_type_examples.c.tenant_id == tenant, document_type_examples.c.extraction_id.in_(ids)
                    )
                )
                await c.execute(
                    sa.delete(extraction_corrections).where(
                        extraction_corrections.c.tenant_id == tenant, extraction_corrections.c.extraction_id.in_(ids)
                    )
                )
                await c.execute(
                    sa.delete(extractions).where(extractions.c.tenant_id == tenant, extractions.c.id.in_(ids))
                )
                await drop_jobs(c, EXTRACTION, documents_jobs.c.key.in_(ids))
        return len(ids)


async def _keep_example(c: AsyncConnection, example: NewExample) -> None:
    """The example a correction teaches: it replaces the one the same read's field taught before, and adds
    nothing when another read of the type already taught the same field, line and value."""
    e = document_type_examples.c
    value = json.dumps(example["value"], sort_keys=True)
    await c.execute(
        sa.delete(document_type_examples).where(
            e.tenant_id == example["tenant_id"],
            e.extraction_id == example["extraction_id"],
            e.field == example["field"],
            e.record == example["record"],
        )
    )
    line = e.line.is_(None) if example["line"] is None else e.line == example["line"]
    taught = (
        await c.execute(
            sa.select(e.id).where(
                e.tenant_id == example["tenant_id"],
                e.team == example["team"],
                e.type_id == example["type_id"],
                e.field == example["field"],
                line,
                e.value == value,
                team_visible(document_type_examples),
            )
        )
    ).first()
    if taught is None:
        await c.execute(sa.insert(document_type_examples).values(**{**example, "value": value}))
    same = (
        e.tenant_id == example["tenant_id"],
        e.team == example["team"],
        e.type_id == example["type_id"],
        e.field == example["field"],
    )
    newest = sa.select(e.id).where(*same).order_by(e.created_at.desc(), e.id.desc()).limit(EXAMPLES_KEPT_PER_FIELD)
    kept = [r[0] for r in await c.execute(newest)]
    await c.execute(sa.delete(document_type_examples).where(*same, e.id.not_in(kept)))
