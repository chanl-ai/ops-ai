"""What a search reads to answer, by failure mode: the question's words counted in passages that hold too few of them to
be returned, or counted more than once in one that is."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store.knowledge import ROLE
from ops_store import isolation

from .test_bases_and_sources import data
from .test_search_filters import base, pushed

ASK = "outgoing domestic wire transfer fee limit"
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
