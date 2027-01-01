# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's templates as rows. Every statement is held to the tenant and, through `team_visible`, to the team."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Literal, TypedDict

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit.http import Out
from ops_service_kit.listing import ListParams
from ops_store import isolation
from ops_store.audit import record as record_audit
from ops_store.listing import ListPage, list_page
from ops_store.rows import one, rows
from ops_store.store import Store
from ops_store.team_scope import team_visible

from .files import ROLE, service_outbox, written_templates


class TemplateRow(Out):
    id: str
    version: int
    kind: Literal["document", "deck"]
    name: str
    description: str
    body: dict[str, JsonValue]


class Held(Out):
    """What an import needs to know of a template the team has."""

    id: str
    name_key: str
    version: int
    # The version the row was imported from; none once a person changed it.
    seed_version: int | None


class Offered(Out):
    """A template as a row would hold it."""

    id: str
    version: int
    kind: str
    name: str
    description: str
    preview: dict[str, JsonValue]
    body: dict[str, JsonValue]


class Imported(Out):
    added: list[str]
    updated: list[str]
    kept: list[str]
    name_taken: list[str]


class Words(TypedDict):
    """What an import or a person's save writes of a template."""

    kind: str
    name: str
    name_key: str
    description: str
    preview: dict[str, JsonValue]
    body: dict[str, JsonValue]
    seed_version: int | None
    updated_at: datetime


type Replaced = Literal["changed", "moved", "name_taken"]


def name_key(name: str) -> str:
    return name.lower()


def _of(team: str) -> tuple[sa.ColumnElement[bool], ...]:
    t = written_templates
    return (t.c.tenant_id == isolation.tenant(), t.c.team == team)


def _words(new: Offered, at: datetime, *, imported: int | None) -> Words:
    return {
        "kind": new.kind,
        "name": new.name,
        "name_key": name_key(new.name),
        "description": new.description,
        "preview": new.preview,
        "body": new.body,
        "seed_version": imported,
        "updated_at": at,
    }


async def _audit(c: AsyncConnection, team: str, actor: str, what: str, of: Offered | TemplateRow) -> None:
    await record_audit(
        c,
        service_outbox,
        tenant_id=isolation.tenant(),
        team_id=team,
        actor=actor,
        action=f"files.template.{what}",
        target_kind="written_template",
        target_id=of.id,
        summary=f"{what.capitalize()} the template {of.name}",
        detail={"version": of.version},
    )


class TemplateStore(Store):
    role = ROLE

    async def page(self, team: str, params: ListParams, *, kinds: Sequence[str] | None = None) -> ListPage:
        """The team's templates by name, without their bodies; `search` reads name and description."""
        t = written_templates
        q = sa.select(t.c.id, t.c.version, t.c.kind, t.c.name, t.c.description, t.c.preview, t.c.updated_at)
        q = q.where(*_of(team), team_visible(t))
        if kinds:
            q = q.where(t.c.kind.in_(list(kinds)))
        async with self.tx() as c:
            return await list_page(
                c,
                q,
                params,
                search=[t.c.name, t.c.description],
                sortable={"name": t.c.name_key},
                default_sort=t.c.name_key.asc(),
                key=[t.c.id],
            )

    async def one(self, team: str, template_id: str) -> TemplateRow | None:
        return await self._one(team, written_templates.c.id == template_id)

    async def named(self, team: str, name: str) -> TemplateRow | None:
        return await self._one(team, written_templates.c.name_key == name_key(name))

    async def _one(self, team: str, which: sa.ColumnElement[bool]) -> TemplateRow | None:
        t = written_templates
        q = sa.select(t.c.id, t.c.version, t.c.kind, t.c.name, t.c.description, t.c.body)
        async with self.tx() as c:
            return await one(c, q.where(*_of(team), team_visible(t), which), TemplateRow)

    async def add(self, team: str, new: Offered, *, actor: str, at: datetime) -> bool:
        """Adds a template a person made; False when the team has one of that name."""
        t = written_templates
        row = {"tenant_id": isolation.tenant(), "team": team, "id": new.id, "version": new.version}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    words = _words(new, at, imported=None)
                    await c.execute(sa.insert(t).values(**row, **words, created_by=actor, created_at=at))
            except IntegrityError:
                return False
            await _audit(c, team, actor, "added", new)
        return True

    async def replace(self, team: str, new: Offered, *, actor: str, at: datetime) -> Replaced:
        """Writes the whole template over the version before `new.version`. From then on it is the team's own, and an
        import leaves it alone."""
        t = written_templates
        statement = sa.update(t).where(*_of(team), team_visible(t), t.c.id == new.id, t.c.version == new.version - 1)
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    changed = await c.execute(statement.values(**_words(new, at, imported=None), version=new.version))
            except IntegrityError:
                return "name_taken"
            if not changed.rowcount:
                return "moved"
            await _audit(c, team, actor, "changed", new)
        return "changed"

    async def remove(self, team: str, row: TemplateRow, *, actor: str) -> bool:
        """Deletes the template as it was read; False when it moved on. Documents made from it hold their own words."""
        t = written_templates
        async with self.tx() as c:
            gone = await c.execute(
                sa.delete(t).where(*_of(team), team_visible(t), t.c.id == row.id, t.c.version == row.version)
            )
            if gone.rowcount:
                await _audit(c, team, actor, "deleted", row)
        return bool(gone.rowcount)

    async def take(self, team: str, offered: Sequence[Offered], *, actor: str, at: datetime) -> Imported:
        """Adds each template the team has none of, and brings one the team has not changed up to a newer version. Each
        row added or updated is written with its audit entry, all in one transaction."""
        t = written_templates
        out: dict[str, list[str]] = {"added": [], "updated": [], "kept": [], "name_taken": []}
        async with self.tx() as c:
            q = sa.select(t.c.id, t.c.name_key, t.c.version, t.c.seed_version).where(*_of(team), team_visible(t))
            held = {row.id: row for row in await rows(c, q, Held)}
            names = {row.name_key for row in held.values()}
            for new in offered:
                words = _words(new, at, imported=new.version)
                if (row := held.get(new.id)) is None:
                    what = await self._insert(c, team, new, words, names=names, actor=actor, at=at)
                elif row.seed_version is None or row.seed_version >= new.version:
                    what = "kept"
                else:
                    what = await self._update(c, team, row, words)
                out[what].append(new.id)
                if what == "added":
                    names.add(name_key(new.name))
                if what in ("added", "updated"):
                    await _audit(c, team, actor, what, new)
        return Imported.model_validate(out)

    async def _insert(
        self,
        c: AsyncConnection,
        team: str,
        new: Offered,
        words: Words,
        *,
        names: set[str],
        actor: str,
        at: datetime,
    ) -> Literal["added", "kept", "name_taken"]:
        t = written_templates
        if words["name_key"] in names:
            return "name_taken"
        row = {"tenant_id": isolation.tenant(), "team": team, "id": new.id, "version": new.version}
        try:
            async with self.attempt(c):
                await c.execute(sa.insert(t).values(**row, **words, created_by=actor, created_at=at))
        except IntegrityError:
            # Another run added it first, or the team's own template has the name.
            there = await c.execute(sa.select(t.c.id).where(*_of(team), team_visible(t), t.c.id == new.id))
            return "name_taken" if there.first() is None else "kept"
        return "added"

    async def _update(
        self, c: AsyncConnection, team: str, row: Held, words: Words
    ) -> Literal["updated", "kept", "name_taken"]:
        """Takes the newer words only while the row is still as it was read. The row takes the version it was sent with,
        so a template read from one team and imported into another is ordered by one number."""
        t = written_templates
        version = max(row.version + 1, words["seed_version"] or 0)
        as_read = (t.c.id == row.id, t.c.version == row.version, t.c.seed_version == row.seed_version)
        statement = sa.update(t).where(*_of(team), team_visible(t), *as_read).values(**words, version=version)
        try:
            async with self.attempt(c):
                changed = await c.execute(statement)
        except IntegrityError:
            return "name_taken"
        return "updated" if changed.rowcount else "kept"
