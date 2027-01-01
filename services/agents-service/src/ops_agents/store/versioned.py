"""The reads the versioned registries (skills, guardrails, widgets) share: a record's row, the acting team's
rows, and its saved versions, each as the registry's row model through `ops_store.rows`. A subclass names its two
tables, the versions table's column naming the record, its row models and its noun; the writes stay its own.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import ClassVar, Protocol

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import Json, Out
from ops_store import isolation
from ops_store.dialect import locked
from ops_store.rows import Select, one
from ops_store.rows import rows as read_rows
from ops_store.team_scope import team_visible

from .tenancy import RuntimeStore, current_tenant


def change_list(changes: list[str] | None) -> list[str]:
    """What a version lists: `changes` since the version it is compared with, or None when there is none."""
    if changes is None:
        return ["Created"]
    return changes or ["No changes"]


def changed_fields(old: Json, new: Json, labels: Mapping[str, str]) -> list[str]:
    """Every field that differs, in the order of `labels` and then by name, so a field no label names is still listed,
    under its own name."""
    names = [*labels, *sorted((old.keys() | new.keys()) - labels.keys())]
    return [f"Changed {labels.get(k, k)}" for k in names if old.get(k) != new.get(k)]


def refuse_stale(base: tuple[int, str], version: int, digest: str, *, saved_by: str, saved_at: str) -> None:
    """Refuses a save built on `base` (the version and digest it read) once the newest version is no longer that one.
    A draft is rewritten in place under one version number, so the digest is what tells two copies of it apart. The
    details name who saved the newest copy and when, for a page to say so.

    Raises:
        Conflict: `stale_base`.
    """
    if base != (version, digest):
        raise Conflict(
            "The draft was saved after it was read; reload and try again.",
            code="stale_base",
            details={"version": version, "savedBy": saved_by, "savedAt": saved_at},
        )


class SavedCopy(Protocol):
    """A version as it was read: its number and the digest of its text."""

    @property
    def version(self) -> int: ...
    @property
    def digest(self) -> str: ...


class VersionedRegistry[H: Out, V: Out](RuntimeStore):
    head: ClassVar[sa.Table]
    history: ClassVar[sa.Table]
    # The versions table's column naming the record a version belongs to.
    subject: ClassVar[str]
    noun: ClassVar[str]
    # The head columns `rows()` orders by.
    order: ClassVar[tuple[str, ...]] = ("id",)
    # Whether each read names the caller's tenant in the query as well as through the row policies (a table keyed by
    # tenant, where SQLite has no policy to apply).
    in_tenant: ClassVar[bool] = False
    head_row: type[H]
    version_row: type[V]

    def _scoped(self, table: sa.Table) -> list[sa.ColumnElement[bool]]:
        named = [table.c.tenant_id == current_tenant()] if self.in_tenant else []
        return [*named, team_visible(table)]

    async def _one[M: Out](self, q: Select, model: type[M], c: AsyncConnection | None) -> M | None:
        if c is not None:
            return await one(c, q, model)
        async with self.tx() as conn:
            return await one(conn, q, model)

    async def rows(self) -> list[H]:
        q = sa.select(self.head).where(*self._scoped(self.head)).order_by(*(self.head.c[k] for k in self.order))
        async with self.tx() as c:
            return await read_rows(c, q, self.head_row)

    async def find(self, record_id: str, c: AsyncConnection | None = None, *, lock: bool = False) -> H | None:
        q = sa.select(self.head).where(self.head.c.id == record_id, *self._scoped(self.head))
        return await self._one(locked(q, self.head) if lock else q, self.head_row, c)

    async def row(self, record_id: str, c: AsyncConnection | None = None, *, lock: bool = False) -> H:
        r = await self.find(record_id, c, lock=lock)
        if r is None:
            raise NotFound(f"{self.noun} {record_id}")
        return r

    async def hold(self, record_id: str, checked: SavedCopy | None = None) -> H:
        """The record's row, locked until the caller's transaction ends. Every write that publishes, sends for review,
        approves or deletes a record takes it before the record's requests and versions, and a save before its
        versions, so two at once take turns and neither waits for what the other holds.

        `checked` is the version the caller read and made its checks on: what goes live or to a reviewer is that text.

        Raises:
            NotFound: when the acting team has no such record, or the version is gone.
            Conflict: `stale_base` when the version was saved again after it was read.
        """
        v = self.history
        async with self.tx() as c:
            row = await self.row(record_id, c, lock=True)
            if checked is not None:
                q = sa.select(v.c.digest, v.c.saved_by, v.c.saved_at).where(
                    v.c[self.subject] == record_id, v.c.version == checked.version, *self._scoped(v)
                )
                now = (await c.execute(q)).one_or_none()
                if now is None:
                    raise NotFound(f"{self.noun} {record_id} version {checked.version}")
                n = checked.version
                refuse_stale((n, checked.digest), n, now.digest, saved_by=now.saved_by, saved_at=now.saved_at)
        return row

    @asynccontextmanager
    async def held(self, record_id: str, checked: SavedCopy | None = None) -> AsyncGenerator[H]:
        """One transaction that starts with `hold`, for the writes of its block."""
        async with isolation.request_transaction():
            yield await self.hold(record_id, checked)

    def _versions_of(self, record_id: str) -> Select:
        v = self.history
        return sa.select(v).where(v.c[self.subject] == record_id, *self._scoped(v))

    async def versions(self, record_id: str) -> list[V]:
        q = self._versions_of(record_id).order_by(self.history.c.version.desc())
        async with self.tx() as c:
            return await read_rows(c, q, self.version_row)

    async def published_versions(self, record_ids: list[str]) -> dict[str, tuple[frozenset[int], int | None]]:
        """Each named record the caller sees, with its published version numbers and the one it serves, in one
        statement however many are named; a record missing here does not exist for the caller."""
        if not record_ids:
            return {}
        h, v = self.head, self.history
        joined = h.outerjoin(v, sa.and_(v.c[self.subject] == h.c.id, v.c.published_at.is_not(None), *self._scoped(v)))
        q = (
            sa.select(h.c.id, h.c.published_version, v.c.version)
            .select_from(joined)
            .where(h.c.id.in_(record_ids), *self._scoped(h))
        )
        out: dict[str, tuple[set[int], int | None]] = {}
        async with self.tx() as c:
            for record_id, serving, version in (await c.execute(q)).all():
                held = out.setdefault(str(record_id), (set(), serving))
                if version is not None:
                    held[0].add(int(version))
        return {k: (frozenset(vs), serving) for k, (vs, serving) in out.items()}

    async def version(self, record_id: str, version: int, c: AsyncConnection | None = None) -> V | None:
        return await self._one(
            self._versions_of(record_id).where(self.history.c.version == version), self.version_row, c
        )

    async def changed_in(
        self, c: AsyncConnection, record_id: str, version: int, changed_since: Callable[[V], list[str]]
    ) -> list[str]:
        """What a save lists as changed in `version`: `changed_since` the version before it, never the save before,
        so a draft saved many times lists every change it still holds and none that was undone."""
        q = self._versions_of(record_id).where(self.history.c.version == version - 1)
        before = await self._one(q, self.version_row, c)
        return change_list(None if before is None else changed_since(before))

    async def newest(self, c: AsyncConnection, record_id: str, version: int) -> V:
        """The version a save edits or builds on, inside the saver's transaction; it exists, as the row names it."""
        found = await self.version(record_id, version, c)
        if found is None:
            raise NotFound(f"{self.noun} {record_id} version {version}")
        return found
