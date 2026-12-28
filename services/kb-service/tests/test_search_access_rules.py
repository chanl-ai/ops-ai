"""Which pieces a search may return, rule by rule, on both databases: `scope.passages` (what a lane ranks) and
`scope.last_copy` (which copy of a text answers). Row security is off here, so each rule is seen to hold by itself.

Each document that breaks one rule is the later copy of a sound one. A rule missing from `passages` returns the broken
document; a rule missing from `last_copy` lets it hide the sound one. Every row exists in a second tenant too, under
the same ids and later, so a join or a filter that leaves the tenant out finds that tenant's rows."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_kb.retrieval import Scope, Search
from ops_kb.store.knowledge import (
    SKIPPED_COPY,
    UnitToSplit,
    kb_base_sources,
    kb_bases,
    kb_chunks,
    kb_item_versions,
    kb_items,
    kb_sources,
    kb_unit_vectors,
    kb_units,
    write_words,
)
from ops_kb.store.scope import in_scope, last_copy, passages
from ops_kb.store.vectors import _any_embedded, _coverage, _search
from ops_kb.words import ENGLISH
from ops_store.conformance import _policy_state, past_the_policies
from ops_store.team_scope import acting_as

from .test_list_routes import AT, base_row, item_row, source_row

# pyright: reportPrivateUsage=false

TABLES = (kb_bases, kb_sources, kb_base_sources, kb_items, kb_item_versions, kb_chunks, kb_units)
OPS, LEND = "team_ops", "team_lend"
LATER = AT + timedelta(hours=1)
PARTS = ("link", "source", "item", "piece")
# What each later copy has wrong, by the table it is wrong in.
BROKEN: dict[str, dict[str, dict[str, Any]]] = {
    "withdrawn": {"piece": {"withdrawn_at": LATER}},
    "retired": {"item": {"retired_at": LATER}},
    "skipped as a copy": {"item": {"duplicate_of": SKIPPED_COPY}},
    "not read yet": {"item": {"status": "pending"}},
    "outdated": {"item": {"outdated_at": LATER}},
    "another team's": {part: {"team_id": LEND} for part in (*PARTS, "unit", "vector")},
    **{f"another team's {part}": {part: {"team_id": LEND}} for part in PARTS},
}
MATCHES: dict[str, dict[str, Any]] = {
    "source": {"collection": "Rates", "tags": ["keep"]},
    "item": {"verified": True},
    "piece": {"metadata": {"region": "uk"}},
}


@asynccontextmanager
async def rules_alone(engine: AsyncEngine, *tables: sa.Table) -> AsyncGenerator[AsyncConnection]:
    """`past_the_policies` with the policies turned off in a transaction of its own. When one transaction turns them off
    and goes on on SQL Server, an insert of a unit's words takes 2 to 12 s against 0.03 to 0.05 s and waits on
    LCK_M_SCH_S, and a search takes 50 s and more. Other connections see the policies off meanwhile, so this is for a
    database no other test reads at the same time."""
    if engine.dialect.name != "mssql":
        async with past_the_policies(engine, *tables) as c:
            yield c
        return

    async def turn(state: str) -> None:
        async with engine.begin() as c:
            for statement in [s for t in tables for s in _policy_state(t, state)]:
                await c.execute(sa.text(statement))

    await turn("OFF")
    try:
        async with engine.begin() as c:
            yield c
    finally:
        await turn("ON")


class World:
    """One tenant's documents, each in a source of its own, all read by the base `kb`; with `vectors`, each has one;
    with a `heading`, each unit stands under it and has its words."""

    def __init__(
        self, c: AsyncConnection, tenant: str, ids: str, said: str, *, vectors: bool = False, heading: str = ""
    ) -> None:
        self.c, self.tenant, self.ids, self.said, self.vectors, self.heading = c, tenant, ids, said, vectors, heading
        self.kb, self.other_kb = f"kb_a{ids}", f"kb_b{ids}"

    def id(self, kind: str, name: str) -> str:
        return f"{kind}_{name.replace(' ', '_').replace(chr(39), '')}_{self.ids}"

    async def add(self, table: sa.Table, row: dict[str, Any]) -> None:
        await self.c.execute(sa.insert(table).values(**row))

    async def bases(self) -> None:
        for kb, team in ((self.kb, OPS), (self.other_kb, OPS)):
            await self.add(kb_bases, {**base_row(self.tenant, team, kb), "id": kb})

    async def document(
        self, name: str, text: str, at: Any, wrong: dict[str, dict[str, Any]] | None = None, *, kb: str = ""
    ) -> None:
        wrong = wrong or {}
        own = {"tenant_id": self.tenant, "team_id": OPS}
        src, item, piece = self.id("s", name), self.id("i", name), self.id("c", name)
        title = f"{self.said}{name}"
        await self.add(
            kb_sources,
            {**source_row(self.tenant, OPS, title), "id": src, "failures_in_row": 0, **wrong.get("source", {})},
        )
        link = {**own, "kb_id": kb or self.kb, "source_id": src}
        await self.add(kb_base_sources, link | wrong.get("link", {}))
        made = {"id": item, "chunk_count": 1, "content_digest": text, "processed_at": at}
        await self.add(kb_items, {**own, **item_row(src, title), **made, **wrong.get("item", {})})
        said = {"id": piece, "item_id": item, "version": 1, "position": 0, "title": title, "section": "", "tokens": 1}
        await self.add(kb_chunks, {**own, **said, "text": text, "metadata": {}, **wrong.get("piece", {})})
        unit = {"id": self.id("u", name), "chunk_id": piece, "item_id": item, "kind": "self", "position": 0}
        unit |= {**own, "heading": self.heading, "text": text, "word_language": ENGLISH, **wrong.get("unit", {})}
        await self.add(kb_units, unit)
        if self.heading and unit["word_language"]:
            await write_words(
                self.c, [UnitToSplit(self.tenant, str(unit["team_id"]), str(unit["id"]), self.heading, text)]
            )
        if self.vectors:
            vector = {**own, **EMBEDDED, "unit_id": unit["id"], "chunk_id": piece, "item_id": item, "embedded_at": at}
            await self.add(kb_unit_vectors, {**vector, "embedding": NEAR, **wrong.get("vector", {})})

    async def fill(self) -> None:
        await self.bases()
        for name, wrong in BROKEN.items():
            await self.document(f"sound {name}", name, AT)
            await self.document(name, name, LATER, wrong)
        await self.document("first", "same", AT)
        await self.document("last", "same", LATER)
        # The later copy is read by another base only, so this base still answers with its own.
        await self.document("here", "two bases", AT)
        await self.document("elsewhere", "two bases", LATER, kb=self.other_kb)
        await self.document("narrow", "narrow", AT, MATCHES)
        await self.document("narrow past review", "narrow", LATER, {"item": {"verified": True, "review_by": PAST}})
        # A unit filed under another team, whose piece is this team's.
        await self.document("stray unit", "stray unit", AT, {"unit": {"team_id": LEND}})


PAST = date(2020, 1, 1)
NEAR = [1.0, 0.0, 0.0]
EMBEDDED: dict[str, Any] = {"model": "rules-embed", "width": 3}
SOUND = {f"sound {name}" for name in BROKEN}


async def read(
    c: AsyncConnection, w: World, kb_ids: Sequence[str], how: Search, *, once: bool, team: str | None = OPS
) -> set[str]:
    with acting_as(team):
        h = passages(w.tenant, kb_ids, how).subquery("h")
        q = sa.select(h.c.title)
        rows = (await c.execute(q.where(last_copy(h, w.tenant, kb_ids, how)) if once else q)).scalars().all()
    assert len(rows) == len(set(rows)), f"returned twice: {sorted(rows)}"
    return set(rows)


async def test_a_search_returns_only_what_every_rule_lets_through(engine: AsyncEngine) -> None:
    ids = uuid4().hex[:8]
    async with rules_alone(engine, *TABLES) as c:
        w = World(c, f"t1_{ids}", ids, "")
        await w.fill()
        # The same ids in another tenant: every document sound, and later than each of the first tenant's.
        theirs = World(c, f"t2_{ids}", ids, "theirs: ")
        await theirs.bases()
        for name in (*(f"sound {n}" for n in BROKEN), *BROKEN):
            await theirs.document(name, name.removeprefix("sound "), LATER + timedelta(hours=1))
        for name, text in {"first": "same", "last": "same", "here": "two bases", "narrow": "narrow"}.items():
            await theirs.document(name, text, LATER + timedelta(hours=1))

        everything = Search(scopes={w.kb: Scope()})
        rest = {"last", "here", "narrow past review"}
        assert await read(c, w, [w.kb], everything, once=False) == SOUND | rest | {"first", "narrow"}
        assert await read(c, w, [w.kb], everything, once=True) == SOUND | rest

        # For a whole tenant no team is named, and a document whose rows name two teams is still no one's to read.
        whole = {"another team's"}
        assert await read(c, w, [w.kb], everything, once=False, team=None) == SOUND | rest | whole | {"first", "narrow"}
        assert (
            await read(c, w, [w.kb], everything, once=True, team=None)
            == (SOUND - {"sound another team's"}) | rest | whole
        )

        # What the request narrows to, on the list and on the copies: the later copy matches none of these. Each list is
        # longer than the parameters SQL Server takes in a statement.
        more_ids = [f"none_{n}" for n in range(2200)]
        asked: dict[str, dict[str, Any]] = {
            "collection": {"collection": "Rates"},
            "sources": {"source_ids": (w.id("s", "narrow"), *more_ids)},
            "documents": {"item_ids": (w.id("i", "narrow"), "with\0nul", *more_ids)},
            "tags": {"tags": ("keep", *more_ids)},
            "one of": {"conditions": (("region", "one_of", ",".join(["uk", *more_ids])),)},
            "conditions": {"conditions": (("region", "is", "uk"),)},
            "verified": {"verified_only": True},
        }
        found = {
            (label, once): await read(c, w, [w.kb], Search(scopes={w.kb: Scope()}, **more), once=once)
            for label, more in asked.items()
            for once in (False, True)
        }
        assert found == {key: {"narrow"} for key in found}

        # A base's own limits, which leave the later copy out of it.
        own = Search(scopes={w.kb: Scope(collections=("Rates", *more_ids), tags_exclude=("draft", *more_ids))})
        assert [await read(c, w, [w.kb], own, once=once) for once in (False, True)] == [{"narrow"}, {"narrow"}]

        # A text two bases hold answers once in each: the later copy hides only its own base's.
        both = Search(scopes={w.kb: Scope(), w.other_kb: Scope()})
        assert await read(c, w, [w.kb, w.other_kb], both, once=True) == SOUND | rest | {"elsewhere"}

        # No base is nothing to read, and a base whose limits are not given is refused, never read whole.
        assert await read(c, w, [], everything, once=False) == set()
        assert (await c.execute(sa.select(sa.literal(1)).where(in_scope([], everything)))).first() is None
        with pytest.raises(ValueError, match="limits"):
            await read(c, w, [w.kb, w.other_kb], everything, once=False)
        await c.execute(sa.delete(kb_bases).where(kb_bases.c.tenant_id.in_([w.tenant, theirs.tenant])))
        await c.execute(sa.delete(kb_sources).where(kb_sources.c.tenant_id.in_([w.tenant, theirs.tenant])))


@pytest.mark.postgresql_only("the vector table, which SQL Server does not have")
async def test_the_meaning_search_and_its_counts_keep_to_the_same_rules(engine: AsyncEngine) -> None:
    ids = uuid4().hex[:8]
    async with rules_alone(engine, *TABLES) as c:
        w = World(c, f"t1_{ids}", ids, "", vectors=True)
        await w.fill()
        # A vector filed under another team than its unit's, and a base that holds nothing else.
        await w.document("stray vector", "stray vector", AT, {"vector": {"team_id": LEND}})
        alone = f"kb_c{ids}"
        await w.add(kb_bases, {**base_row(w.tenant, OPS, alone), "id": alone})
        await w.document("alone", "alone", AT, {"vector": {"team_id": LEND}}, kb=alone)
        both = {part: {"team_id": LEND} for part in ("piece", "unit", "vector")}
        await w.document("piece and vector", "piece and vector", AT, both, kb=alone)
        theirs = World(c, f"t2_{ids}", ids, "theirs: ", vectors=True)
        await theirs.bases()
        await theirs.add(kb_bases, {**base_row(theirs.tenant, OPS, alone), "id": alone})
        for name in (*(f"sound {n}" for n in BROKEN), *BROKEN, "stray vector", "here"):
            await theirs.document(name, name, LATER)
        await theirs.document("alone", "alone", LATER, kb=alone)

        how = Search(scopes={w.kb: Scope()})
        # Read in full: the index returns the nearest of every tenant's vectors, and these are all as near.
        await c.execute(sa.text("SET LOCAL enable_indexscan = off"))
        for team in (OPS, None):
            for once in (False, True):
                with acting_as(team):
                    q = _search(w.tenant, [w.kb], how, NEAR, **EMBEDDED, limit=100, copies=not once).subquery()
                    found = list((await c.execute(sa.select(q.c.title))).scalars())
                assert sorted(found) == sorted(
                    await read(c, w, [w.kb], how, once=once, team=team) - {"stray vector"}
                ), (team, once)

        # Counted: every live piece of a document that was read, whether it answers or not.
        counted = len(SOUND) + len({"retired", "skipped as a copy", "outdated", "another team's source"})
        counted += len({"first", "last", "here", "narrow", "narrow past review", "stray vector"})
        for team, units in ((OPS, counted), (None, counted + len({"another team's"}))):
            with acting_as(team):
                row = (await c.execute(_coverage(w.tenant, [w.kb], **EMBEDDED))).one()
                assert (row.total, row.embedded) == (units, units - 1), team
                held = [await c.scalar(_any_embedded(w.tenant, [kb], **EMBEDDED)) for kb in (w.kb, alone)]
                assert held == [True, False], team
        await c.execute(sa.delete(kb_bases).where(kb_bases.c.tenant_id.in_([w.tenant, theirs.tenant])))
        await c.execute(sa.delete(kb_sources).where(kb_sources.c.tenant_id.in_([w.tenant, theirs.tenant])))


async def test_a_version_filed_under_another_team_does_not_name_a_passages_file(engine: AsyncEngine) -> None:
    ids = uuid4().hex[:8]
    async with rules_alone(engine, *TABLES) as c:
        w = World(c, f"t1_{ids}", ids, "")
        await w.bases()
        # Being read again: its passages are still those of the version before, whose file they name.
        await w.document("one", "one", AT, {"item": {"status": "reading"}})
        version = {"item_id": w.id("i", "one"), "version": 1, "digest": "d", "status": "current", "created_by": "x"}
        stray = {"tenant_id": w.tenant, "team_id": LEND, "file_id": "file_lend", "created_at": AT}
        await w.add(kb_item_versions, version | stray)
        # The same document of another tenant, whose version is its own team's.
        theirs = World(c, f"t2_{ids}", ids, "theirs: ")
        await theirs.bases()
        await theirs.document("one", "one", AT, {"item": {"status": "reading"}})
        sound = {"tenant_id": theirs.tenant, "team_id": OPS, "file_id": "file_theirs", "created_at": AT}
        await theirs.add(kb_item_versions, version | sound)
        how = Search(scopes={w.kb: Scope()})
        files: list[str | None] = []
        for team in (OPS, None):
            with acting_as(team):
                h = passages(w.tenant, [w.kb], how).subquery("h")
                files += (await c.execute(sa.select(h.c.file_id))).scalars()
        assert len(files) == 2 and not {"file_lend", "file_theirs"} & set(files), files
        await c.execute(sa.delete(kb_bases).where(kb_bases.c.tenant_id.in_([w.tenant, theirs.tenant])))
        await c.execute(sa.delete(kb_sources).where(kb_sources.c.tenant_id.in_([w.tenant, theirs.tenant])))


async def test_tags_and_details_that_cannot_be_read_never_pass_a_limit(engine: AsyncEngine) -> None:
    """PostgreSQL refuses to store them; SQL Server keeps both as plain text."""
    if engine.dialect.name != "mssql":
        pytest.skip("PostgreSQL refuses text that is not JSON when it is stored")
    ids = uuid4().hex[:8]
    async with rules_alone(engine, *TABLES) as c:
        w = World(c, f"t1_{ids}", ids, "")
        await w.bases()
        for name in ("tags", "tags of no list", "details"):
            await w.document(name, name, AT)
        by_id = {"tenant": w.tenant}
        cut = sa.text("UPDATE kb_sources SET tags = :cut WHERE tenant_id = :tenant AND id = :id")
        await c.execute(cut, {**by_id, "cut": '["draft"', "id": w.id("s", "tags")})
        await c.execute(cut, {**by_id, "cut": '{"draft": 1}', "id": w.id("s", "tags of no list")})
        cut = sa.text("UPDATE kb_chunks SET metadata = :cut WHERE tenant_id = :tenant AND id = :id")
        await c.execute(cut, {**by_id, "cut": '{"region": "uk"', "id": w.id("c", "details")})
        limits = {
            "a tag left out": Scope(tags_exclude=("draft",)),
            "a tag kept": Scope(tags_include=("uk",)),
            "is not": Scope(conditions=(("region", "is_not", "uk"),)),
        }
        found = {n: await read(c, w, [w.kb], Search(scopes={w.kb: s}), once=False) for n, s in limits.items()}
        assert found == {
            "a tag left out": {"details"},
            "a tag kept": {"details"},
            "is not": {"tags", "tags of no list"},
        }
        await c.execute(sa.delete(kb_bases).where(kb_bases.c.tenant_id == w.tenant))
        await c.execute(sa.delete(kb_sources).where(kb_sources.c.tenant_id == w.tenant))
