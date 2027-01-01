"""What a search reads to answer, by failure mode: the question's words counted in passages that hold too few of them to
be returned, or counted more than once in one that is; and a base with no vector of the current model found to have none
by looking each of its chunks up in turn."""

from __future__ import annotations

import json
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.store.knowledge import ROLE, kb_chunks, kb_item_versions, kb_items, kb_unit_vectors, kb_units
from ops_kb.store.vectors import PgVectorStore
from ops_store import isolation

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_search_filters import base, pushed
from .vectors_fake import ConceptEmbedder

ASK = "outgoing domestic wire transfer fee limit"
REPAY = "You can repay all or part of your loan at any time; an early repayment charge may apply."
Statement = tuple[str, Any]
Node = dict[str, Any]


@contextmanager
def recorded(engine: AsyncEngine, holding: str) -> Generator[list[Statement]]:
    """The statements holding this text that run inside the block, each with its parameters."""
    found: list[Statement] = []

    def seen(_c: object, _cursor: object, statement: str, parameters: Any, _x: object, _many: bool) -> None:
        if holding in statement:
            found.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", seen)
    try:
        yield found
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", seen)


async def ran(engine: AsyncEngine, tenant: str, statement: Statement, *, once: bool = False) -> list[Node]:
    """Every node of the plan the statement runs with, as the role and in the scope of the search that sent it. With
    `once` each table is read a single time, so what a node ran for does not depend on the order of the joins."""

    def nodes(node: Node) -> Iterator[Node]:
        yield node
        for child in node.get("Plans", []):
            yield from nodes(child)

    sql, parameters = statement
    with isolation.tenant_wide("test: the plan of a search", tenant_id=tenant):
        async with isolation.isolated_tx(engine, role=ROLE) as c:
            if once:
                await c.exec_driver_sql("SET LOCAL enable_nestloop = off")
            [[plan]] = await c.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {sql}", parameters)
    return list(nodes(plan[0]["Plan"]))


def counts_of_words(plan: list[Node]) -> list[int]:
    """How many chunks each place of the plan that counts a chunk's words one by one ran for."""
    return [n["Actual Loops"] for n in plan if n["Node Type"] == "Function Scan" and "@@" in n.get("Filter", "")]


async def test_a_keyword_search_counts_the_words_of_the_chunks_it_can_return_once(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    kb = await base(client, "Payments", {"searchMode": "keyword", "rerank": False, "threshold": 0.5})
    words = ASK.split()
    first = await pushed(client, [kb], "Page 0", f"The {' '.join(words[:4])} form.")
    texts = [f"The {' '.join(words[n:])} form." for n in (1, 2)]
    texts += [f"Desk {n} has a {words[n % len(words)]} form." for n in range(40)]
    for n, text in enumerate(texts, 1):
        page = {"name": f"Page {n}", "title": f"Page {n}", "text": text}
        data(await client.post(f"/v1/sources/{first['sourceId']}/items", json=page))
    with recorded(engine, "ts_rank_cd") as searches:
        found = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": ASK}))
    reach = {"Page 0", "Page 1", "Page 2"}
    assert {p["title"] for p in found["passages"]} == reach, found["passages"]
    [search] = searches
    plan = await ran(engine, tenant, search, once=True)

    # The text match itself leaves out the chunks under the floor: none is read on, and none is counted.
    matched = sum(round(n["Actual Rows"] * n["Actual Loops"]) for n in plan if n.get("Relation Name") == "kb_units")
    most = max(counts_of_words(plan), default=0)
    assert max(matched, most) <= len(reach), f"{matched} chunks matched, {most} counted, {len(reach)} can be returned"

    # Each chunk is counted in one place, for its order, its floor and its score alike: a count made with ts_delete
    # shows no node of its own, only the text of a filter that makes it again.
    counted = sum(counts_of_words(plan))
    again = [f for n in plan for k in ("Filter", "Join Filter") if "ts_delete(" in (f := n.get(k, ""))]
    assert counted <= len(reach), f"{counted} counts for the {len(reach)} chunks that can be returned"
    assert not again, f"counted again to filter: {again}"


DOCUMENTS, CHUNKS = 40, 4000


async def grown(engine: AsyncEngine, tenant: str, item_id: str) -> None:
    """The document of one page copied to DOCUMENTS more, with CHUNKS chunks among them and the vector each has."""
    n = sa.func.generate_series(1, DOCUMENTS).table_valued("n", name="copies").render_derived()
    m = sa.func.generate_series(1, CHUNKS).table_valued("n", name="copies").render_derived()

    def named(column: sa.ColumnElement[Any], number: sa.ColumnElement[Any]) -> sa.ColumnElement[str]:
        return column + "_" + sa.func.lpad(sa.cast(number, sa.Text), 5, "0")

    def copied(table: sa.Table, item: sa.ColumnElement[Any], copies: Any, **changed: Any) -> sa.Insert:
        cols = [c for c in table.c if c.computed is None]
        rows = sa.select(*[changed.get(c.name, c) for c in cols]).select_from(table.join(copies, sa.true()))
        return table.insert().from_select(
            [c.name for c in cols], rows.where(table.c.tenant_id == tenant, item == item_id)
        )

    i, v, c, u, e = kb_items, kb_item_versions, kb_chunks, kb_units, kb_unit_vectors
    of = m.c.n % DOCUMENTS + 1
    async with engine.begin() as conn:
        for insert in (
            copied(
                i, i.c.id, n, id=named(i.c.id, n.c.n), path=named(i.c.path, n.c.n),
                content_digest=named(i.c.content_digest, n.c.n),
            ),
            copied(v, v.c.item_id, n, item_id=named(v.c.item_id, n.c.n)),
            copied(c, c.c.item_id, m, id=named(c.c.id, m.c.n), item_id=named(c.c.item_id, of), position=m.c.n),
            copied(
                u, u.c.item_id, m, id=named(u.c.id, m.c.n), chunk_id=named(u.c.chunk_id, m.c.n),
                item_id=named(u.c.item_id, of),
            ),
            copied(
                e, e.c.item_id, m, unit_id=named(e.c.unit_id, m.c.n), chunk_id=named(e.c.chunk_id, m.c.n),
                item_id=named(e.c.item_id, of),
            ),
        ):  # fmt: skip
            await conn.execute(insert)


@pytest.mark.parametrize("held", ["no vector", "vectors of another model"])
async def test_a_base_with_no_current_vector_is_found_so_without_looking_each_chunk_up(
    engine: AsyncEngine, tenant: str, tmp_path: Path, held: str
) -> None:
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        if not await PgVectorStore(engine).ready():
            pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    files, vectors = KnowledgeFiles(tmp_path), kb_unit_vectors
    async with kb_client(
        engine, tenant, files=files, readings=LocalReadings(files), embedder=ConceptEmbedder()
    ) as client:
        meaning = {"searchMode": "meaning", "rerank": False}
        embedded, waiting = await base(client, "Embedded", meaning), await base(client, "Waiting", meaning)
        page = await pushed(client, [waiting], "Repayment", REPAY)
        await grown(engine, tenant, (await pushed(client, [embedded], "Early repayment", REPAY))["id"])
        await grown(engine, tenant, page["id"])
        mine = sa.and_(vectors.c.tenant_id == tenant, vectors.c.item_id.startswith(page["id"]))
        async with engine.begin() as c:
            # Kept aside, to give one chunk its vector back below.
            last = sa.select(vectors).where(mine).order_by(vectors.c.unit_id.desc()).limit(1)
            vector = dict((await c.execute(last)).mappings().one())
            # Read as the database's text, and written as numbers.
            vector["embedding"] = json.loads(vector["embedding"])
            if held == "no vector":
                await c.execute(vectors.delete().where(mine))
            else:
                await c.execute(vectors.update().where(mine).values(model="earlier-embed"))
            # A plan reads the tables' sizes as autovacuum would leave them, whether or not it has run yet.
            for table in (kb_items, kb_item_versions, kb_chunks, kb_units, vectors):
                await c.execute(sa.text(f"ANALYZE {table.name}"))

        async def lanes() -> dict[str, Any]:
            body = {"kbIds": [waiting], "question": "early repayment of a loan"}
            return data(await client.post("/v1/knowledge-bases/search", json=body))["lanes"]

        with recorded(engine, "kb_unit_vectors") as asked:
            answer = await lanes()
        assert answer["skipped"] == [{"lane": "meaning", "reason": "no_vectors"}], answer
        plans = [await ran(engine, tenant, statement) for statement in asked]
        looked = [n["Actual Loops"] for plan in plans for n in plan if "Index" in n["Node Type"]]
        most = max(looked, default=0)
        assert asked and most < CHUNKS / 10, f"one index was read {most} times for {CHUNKS} chunks"

        # One chunk past any the search looks at first, by its id and by its place in the table.
        async with engine.begin() as c:
            await c.execute(
                vectors.delete().where(vectors.c.tenant_id == tenant, vectors.c.unit_id == vector["unit_id"])
            )
            await c.execute(vectors.insert().values(vector))
        assert (await lanes())["ran"] == ["meaning"]
