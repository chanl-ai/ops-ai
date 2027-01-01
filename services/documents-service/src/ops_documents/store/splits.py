# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Splits at rest: one row per split of a file into the documents it holds, one row per document found (a segment),
and one row per partition a person saved, keeping what it replaced so the split's accuracy can be counted.

Page lists are JSON kept as text (database portability D5). A segment's `extraction_id` always names a finished read;
a read still running sits in `pending_extraction_id` and takes its place only when it finishes, so the earlier read
stays shown until then. The split's `revision` moves only when a partition is saved, never when a read lands."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, TypedDict

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ops_documents.store.columns import JSON_TEXT
from ops_documents.store.extractions import PENDING, RevisionChangedError, extractions, service_outbox
from ops_documents.store.metadata import RECOVER_PENDING, ROLE, SYSTEM_ROLE, metadata
from ops_service_kit.http import Json, Out
from ops_service_kit.listing import ListParams
from ops_store import isolation
from ops_store.listing import ListPage, list_page
from ops_store.outbox import add
from ops_store.rows import one, rows
from ops_store.schema import TENANT_SCOPED, team_owned
from ops_store.store import Store
from ops_store.team_scope import any_team, team_visible

SplitStatus = Literal["queued", "running", "done", "failed"]
Confidence = Literal["high", "medium", "low"]
# queued: a read is asked or running; review: waits for a person (low confidence, or no type); done; failed;
# not_read: a typed segment nobody asked to read yet.
ReadState = Literal["not_read", "queued", "review", "done", "failed"]
SPLIT_PENDING: tuple[SplitStatus, ...] = ("queued", "running")
# Reported from the transaction that ends every split (done or failed), keyed by the split id.
SPLIT_FINISHED_EVENT = "split.finished"

file_splits = sa.Table(
    "file_splits",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("file_id", sa.String(64), nullable=False),
    # The file's content digest when asked: a later version of the file is a new split.
    sa.Column("file_digest", sa.String(64), nullable=False),
    # The team type ids the split may name, as JSON text; null for every type of the team.
    sa.Column("type_ids", sa.Text),
    sa.Column("status", sa.String(16), nullable=False),
    # Raised by every saved partition, so a save made against an older one is refused (409).
    sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
    sa.Column("alias", sa.String(64), nullable=False),
    sa.Column("page_count", sa.Integer),
    sa.Column("error_code", sa.String(64)),
    sa.Column("error", sa.Text),
    sa.Column("asked_by", sa.String(320), nullable=False),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("input_tokens", sa.Integer),
    sa.Column("output_tokens", sa.Integer),
    # SHA-256 of the team, file, its digest and type ids: one split per file version and type set (idempotency).
    sa.Column("key_hash", sa.String(64), nullable=False),
    sa.UniqueConstraint("tenant_id", "key_hash", name="uq_file_splits_key"),
    sa.Index("ix_file_splits_status", "status"),
    sa.Index("ix_file_splits_file", "tenant_id", "file_id"),
    # The jobs list's order within a team (store/jobs_page.py).
    sa.Index("ix_file_splits_team_asked", "tenant_id", "team", "asked_at", "id"),
    info={**TENANT_SCOPED, **team_owned("team")},
)

split_segments = sa.Table(
    "split_segments",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("split_id", sa.String(64), nullable=False),
    sa.Column("ordinal", sa.Integer, nullable=False),
    # Null: uncategorized, a page that fits no type; it is sent to review and never read for fields.
    sa.Column("type_id", sa.String(64)),
    sa.Column("pages", sa.Text, nullable=False),
    sa.Column("confidence", sa.String(8), nullable=False),
    sa.Column("quote", sa.Text),
    sa.Column("extraction_id", sa.String(64)),
    sa.Column("pending_extraction_id", sa.String(64)),
    sa.Column("read_state", sa.String(16), nullable=False),
    sa.Index("ix_split_segments_split", "tenant_id", "split_id"),
    sa.Index("ix_split_segments_state", "read_state"),
    info={**TENANT_SCOPED, **team_owned("team")},
)

split_corrections = sa.Table(
    "split_corrections",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team", sa.String(64), nullable=False),
    sa.Column("split_id", sa.String(64), nullable=False),
    sa.Column("actor", sa.String(320), nullable=False),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    # The partition before and after, each [{typeId, pages}] as JSON text.
    sa.Column("before", sa.Text, nullable=False),
    sa.Column("after", sa.Text, nullable=False),
    # The split's revision the save produced.
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Index("ix_split_corrections_split", "tenant_id", "split_id"),
    info={**TENANT_SCOPED, **team_owned("team")},
)


class NewSplit(TypedDict):
    id: str
    tenant_id: str
    team: str
    file_id: str
    file_digest: str
    type_ids: list[str] | None
    status: SplitStatus
    alias: str
    asked_by: str
    asked_at: datetime
    key_hash: str


class NewSegment(TypedDict):
    id: str
    ordinal: int
    type_id: str | None
    pages: list[int]
    confidence: Confidence
    quote: str | None
    extraction_id: str | None
    pending_extraction_id: str | None
    read_state: ReadState


class SplitRow(Out):
    id: str
    tenant_id: str
    team: str
    file_id: str
    file_digest: str
    type_ids: Annotated[list[str] | None, JSON_TEXT]
    status: SplitStatus
    revision: int = 0
    alias: str
    page_count: int | None
    error_code: str | None
    error: str | None
    asked_by: str
    asked_at: datetime
    finished_at: datetime | None


class SegmentRow(Out):
    """A segment as stored, with the status of its pending read, so a read that finished is shown in its place."""

    id: str
    split_id: str
    ordinal: int
    type_id: str | None
    pages: Annotated[list[int], JSON_TEXT]
    confidence: Confidence
    quote: str | None
    extraction_id: str | None
    pending_extraction_id: str | None
    read_state: ReadState
    pending_status: str | None = None

    @property
    def shown(self) -> str | None:
        """The read a person sees: the pending one once it finished, else the earlier one."""
        if self.pending_extraction_id and self.pending_status not in (None, *PENDING):
            return self.pending_extraction_id
        return self.extraction_id

    @property
    def state(self) -> ReadState:
        if self.pending_extraction_id and self.pending_status is not None:
            if self.pending_status in PENDING:
                return "queued"
            return "done" if self.pending_status == "done" else "failed"
        return self.read_state


SPLIT_ROW = tuple(file_splits.c[n] for n in SplitRow.model_fields)
SEGMENT_COLUMNS = tuple(split_segments.c[n] for n in SegmentRow.model_fields if n != "pending_status")


def _insert_segment(tenant: str, team: str, split_id: str, s: NewSegment) -> sa.Insert:
    """The insert of one segment, its page list written as JSON text."""
    return sa.insert(split_segments).values(
        id=s["id"],
        tenant_id=tenant,
        team=team,
        split_id=split_id,
        ordinal=s["ordinal"],
        type_id=s["type_id"],
        pages=json.dumps(s["pages"]),
        confidence=s["confidence"],
        quote=s["quote"],
        extraction_id=s["extraction_id"],
        pending_extraction_id=s["pending_extraction_id"],
        read_state=s["read_state"],
    )


class SplitsStore(Store):
    role = ROLE
    system_role = SYSTEM_ROLE

    async def insert(self, values: NewSplit) -> SplitRow:
        """The new split, or the one that already holds its key."""
        row = {**values, "type_ids": json.dumps(values["type_ids"]) if values["type_ids"] is not None else None}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    await c.execute(sa.insert(file_splits).values(**row))
            except IntegrityError:
                s = file_splits.c
                held = await self._one(s.tenant_id == values["tenant_id"], s.key_hash == values["key_hash"])
                if held is None:
                    raise
                return held
        found = await self.get(values["id"])
        assert found is not None
        return found

    async def get(self, split_id: str) -> SplitRow | None:
        return await self._one(file_splits.c.tenant_id == isolation.tenant(), file_splits.c.id == split_id)

    async def _one(self, *where: sa.ColumnElement[bool]) -> SplitRow | None:
        async with self.tx() as c:
            return await one(c, sa.select(*SPLIT_ROW).where(*where, team_visible(file_splits)), SplitRow)

    async def segments(self, split_id: str) -> list[SegmentRow]:
        """The split's segments in page order, each with the status of its pending read (one query)."""
        return (await self.segments_of([split_id]))[split_id]

    async def segments_of(self, split_ids: Sequence[str]) -> dict[str, list[SegmentRow]]:
        """`segments` of each split named, in one query; a split with none has an empty list."""
        out: dict[str, list[SegmentRow]] = {i: [] for i in split_ids}
        g, e = split_segments.c, extractions.c
        query = (
            sa.select(*SEGMENT_COLUMNS, e.status.label("pending_status"))
            .select_from(
                split_segments.outerjoin(
                    extractions,
                    sa.and_(e.tenant_id == g.tenant_id, e.id == g.pending_extraction_id, team_visible(extractions)),
                )
            )
            .where(g.tenant_id == isolation.tenant(), g.split_id.in_(out), team_visible(split_segments))
            .order_by(g.split_id, g.ordinal)
        )
        async with self.tx() as c:
            for s in await rows(c, query, SegmentRow):
                out[s.split_id].append(s)
        return out

    async def for_file(self, team: str, file_id: str, params: ListParams) -> tuple[list[SplitRow], ListPage]:
        """One page of the team's splits of one file on the shared list contract, newest first; the rows, and the page
        whose `data` the caller fills."""
        s = file_splits.c
        query = sa.select(*SPLIT_ROW).where(
            s.tenant_id == isolation.tenant(), s.team == team, s.file_id == file_id, team_visible(file_splits)
        )
        async with self.tx() as c:
            page = await list_page(c, query, params, search=[s.asked_by, s.status], default_sort=s.asked_at.desc())
        return [SplitRow.model_validate(r) for r in page["data"]], page

    async def start(self, split_id: str) -> bool:
        """Marks a queued or running split running; False when it already finished."""
        s = file_splits.c
        async with self.tx() as c:
            done = await c.execute(
                sa.update(file_splits)
                .where(s.tenant_id == isolation.tenant(), s.id == split_id, s.status.in_(SPLIT_PENDING))
                .values(status="running")
            )
        return done.rowcount == 1

    async def requeue(self, split_id: str) -> SplitRow:
        s = file_splits.c
        async with self.tx() as c:
            await c.execute(
                sa.update(file_splits)
                .where(s.tenant_id == isolation.tenant(), s.id == split_id)
                .values(status="queued", error_code=None, error=None, finished_at=None)
            )
        found = await self.get(split_id)
        assert found is not None
        return found

    async def finish(
        self,
        split: SplitRow,
        *,
        at: datetime,
        segments: list[NewSegment] | None = None,
        page_count: int | None = None,
        error_code: str | None = None,
        error: str | None = None,
        tokens: tuple[int, int] | None = None,
    ) -> None:
        """Ends a split: its segments, its status and split.finished, in one transaction, so a split cut off part-way
        never shows half its documents. Done when `segments` are given, else failed with the error."""
        tenant = isolation.tenant()
        s = file_splits.c
        status: SplitStatus = "done" if segments is not None else "failed"
        change = (
            sa.update(file_splits)
            .where(s.tenant_id == tenant, s.id == split.id)
            .values(status=status, error_code=error_code, error=error, finished_at=at, page_count=page_count)
        )
        if segments is not None:
            change = change.values(revision=s.revision + 1)
        if tokens is not None:
            change = change.values(input_tokens=tokens[0], output_tokens=tokens[1])
        async with self.tx() as c:
            await c.execute(change)
            await c.execute(
                sa.delete(split_segments).where(
                    split_segments.c.tenant_id == tenant, split_segments.c.split_id == split.id
                )
            )
            for seg in segments or []:
                await c.execute(_insert_segment(tenant, split.team, split.id, seg))
            payload: Json = {
                "splitId": split.id,
                "fileId": split.file_id,
                "status": status,
                "documents": len(segments or []),
                "errorCode": error_code,
            }
            await add(
                c, service_outbox, tenant_id=tenant, team_id=split.team, name=SPLIT_FINISHED_EVENT, key=split.id,
                payload=payload, actor=split.asked_by,
            )  # fmt: skip

    async def save_partition(
        self,
        split: SplitRow,
        revision: int,
        segments: list[NewSegment],
        *,
        actor: str,
        at: datetime,
        correction_id: str,
        before: Json | list[Json],
        after: Json | list[Json],
    ) -> int:
        """Replaces the partition while the split still has `revision`, and keeps the correction; the new revision.
        RevisionChangedError when another save landed first, and nothing is written."""
        tenant = isolation.tenant()
        s = file_splits.c
        async with self.tx() as c:
            moved = await c.execute(
                sa.update(file_splits)
                .where(s.tenant_id == tenant, s.id == split.id, s.revision == revision, s.status == "done")
                .values(revision=s.revision + 1)
            )
            if moved.rowcount != 1:
                raise RevisionChangedError(f"{split.id} changed since revision {revision}; read it again")
            kept = [seg["id"] for seg in segments]
            g = split_segments.c
            await c.execute(
                sa.delete(split_segments).where(g.tenant_id == tenant, g.split_id == split.id, g.id.not_in(kept))
            )
            mine = sa.select(g.id).where(g.tenant_id == tenant, g.split_id == split.id, team_visible(split_segments))
            have = {r[0] for r in await c.execute(mine)}
            for seg in segments:
                if seg["id"] in have:
                    await c.execute(
                        sa.update(split_segments)
                        .where(g.tenant_id == tenant, g.id == seg["id"])
                        .values(ordinal=seg["ordinal"])
                    )
                else:
                    await c.execute(_insert_segment(tenant, split.team, split.id, seg))
            await c.execute(
                sa.insert(split_corrections).values(
                    id=correction_id,
                    tenant_id=tenant,
                    team=split.team,
                    split_id=split.id,
                    actor=actor,
                    at=at,
                    before=json.dumps(before),
                    after=json.dumps(after),
                    revision=revision + 1,
                )
            )
        return revision + 1

    async def mark(self, segment_id: str, state: ReadState) -> None:
        g = split_segments.c
        async with self.tx() as c:
            await c.execute(
                sa.update(split_segments)
                .where(g.tenant_id == isolation.tenant(), g.id == segment_id)
                .values(read_state=state)
            )

    async def asked(self, segment_id: str, extraction_id: str) -> None:
        """Records the read a segment asked for. A read that already finished takes the shown place at once; one still
        running waits in the pending column. A segment a newer save removed records nothing."""
        g, e = split_segments.c, extractions.c
        tenant = isolation.tenant()
        async with self.tx() as c:
            read = sa.select(e.status).where(e.tenant_id == tenant, e.id == extraction_id, team_visible(extractions))
            status = (await c.execute(read)).scalar()
            values: Json = (
                {"pending_extraction_id": extraction_id, "read_state": "queued"}
                if status in PENDING
                else {
                    "extraction_id": extraction_id,
                    "pending_extraction_id": None,
                    "read_state": "done" if status == "done" else "failed",
                }
            )
            await c.execute(sa.update(split_segments).where(g.tenant_id == tenant, g.id == segment_id).values(**values))

    async def purge(self, team: str, file_id: str) -> int:
        """Removes the team's splits of a deleted file, with their documents and corrections (which hold its quotes);
        the number of splits removed."""
        tenant = isolation.tenant()
        s = file_splits.c
        async with self.tx() as c:
            ids = [
                r[0]
                for r in await c.execute(
                    sa.select(s.id).where(
                        s.tenant_id == tenant, s.team == team, s.file_id == file_id, team_visible(file_splits)
                    )
                )
            ]
            if ids:
                for table in (split_corrections, split_segments):
                    await c.execute(sa.delete(table).where(table.c.tenant_id == tenant, table.c.split_id.in_(ids)))
                await c.execute(sa.delete(file_splits).where(s.tenant_id == tenant, s.id.in_(ids)))
        return len(ids)

    async def pending(self) -> list[SplitRow]:
        """Every queued or running split, across tenants: what a restart picks up again."""
        t = file_splits
        query = (
            sa.select(*SPLIT_ROW)
            .where(t.c.status.in_(SPLIT_PENDING), any_team(t, RECOVER_PENDING))
            .order_by(t.c.asked_at)
        )
        async with self.system_tx(RECOVER_PENDING) as c:
            return await rows(c, query, SplitRow)

    async def unread(self) -> list[tuple[SplitRow, SegmentRow]]:
        """Every segment whose read was asked and never recorded, across tenants, with its split: a restart asks again
        (the read's key makes that a lookup when the read exists)."""
        g, t = split_segments, file_splits
        query = (
            sa.select(*SPLIT_ROW, *(c.label(f"seg_{c.name}") for c in SEGMENT_COLUMNS))
            .select_from(g.join(t, sa.and_(t.c.tenant_id == g.c.tenant_id, t.c.id == g.c.split_id)))
            .where(
                g.c.read_state == "queued",
                g.c.pending_extraction_id.is_(None),
                any_team(g, RECOVER_PENDING),
                any_team(t, RECOVER_PENDING),
            )
        )
        async with self.system_tx(RECOVER_PENDING) as c:
            found = (await c.execute(query)).mappings().all()
        out: list[tuple[SplitRow, SegmentRow]] = []
        for r in found:
            split = SplitRow.model_validate({n: r[n] for n in SplitRow.model_fields})
            seg = SegmentRow.model_validate(
                {n: r[f"seg_{n}"] for n in SegmentRow.model_fields if n != "pending_status"}
            )
            out.append((split, seg))
        return out
