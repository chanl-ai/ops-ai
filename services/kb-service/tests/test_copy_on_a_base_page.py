"""A base's page says what that base's search does: a document one base answers from can be left out of another, a
copy outside a base's scope takes no part, and one search over two bases gives a text once."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_base_sources, kb_bases, kb_chunks, kb_items, kb_sources
from ops_store import isolation

from .test_bases_and_sources import data
from .test_cleaning import (
    PAGE,
    QUESTION,
    base_of,
    html_file,
    items_of,
    source_in,
    synced,
    two_copies,
)
from .test_list_routes import base_row, insert_rows, item_row, source_row


async def test_a_base_page_judges_a_copy_by_that_base(client: httpx.AsyncClient) -> None:
    owner = "james@harborpine.example"
    claims, quotes = [
        data(await client.post("/v1/knowledge-bases", json={"name": n, "owner": owner}), 201)["id"]
        for n in ("Claims", "Quotes")
    ]
    shared = await source_in(client, [claims, quotes], "Help centre")
    later = await source_in(client, [claims], "Policy pages")
    for source, name in ((shared, "late.html"), (later, "late-notice.html")):
        await html_file(client, source["id"], name, PAGE)
        data(await client.post(f"/v1/sources/{source['id']}/sync"))

    [in_claims] = [
        d
        for d in data(await client.get(f"/v1/knowledge-bases/{claims}/documents"))["data"]
        if d["sourceId"] == shared["id"]
    ]
    [in_quotes] = data(await client.get(f"/v1/knowledge-bases/{quotes}/documents"))["data"]

    assert in_claims["duplicateOf"] and in_claims["warning"].startswith("Left out of search:"), in_claims
    assert "duplicateOf" not in in_quotes and "Left out" not in in_quotes.get("warning", ""), in_quotes


async def passages(client: httpx.AsyncClient, *kb_ids: str) -> list[str]:
    body = {"kbIds": list(kb_ids), "question": QUESTION}
    return [p["itemId"] for p in data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]]


async def test_a_copy_outside_the_bases_scope_does_not_hide_the_one_inside(client: httpx.AsyncClient) -> None:
    kb = await base_of(client)
    old, _ = await two_copies(client, kb)
    data(await client.patch(f"/v1/knowledge-bases/{kb}", json={"retrieval": {"scopeSourceIds": [old]}}))
    [inside] = await items_of(client, old)

    assert await passages(client, kb) == [inside["id"]]
    for listed in (f"/v1/knowledge-bases/{kb}/documents", f"/v1/sources/{old}/items"):
        for d in data(await client.get(listed))["data"]:
            assert "duplicateOf" not in d and "Left out" not in d.get("warning", ""), (listed, d)
    assert data(await client.get(f"/v1/sources/{old}"))["governance"]["duplicates"] == 0


async def test_one_search_over_two_bases_gives_a_text_once(client: httpx.AsyncClient) -> None:
    kbs = [await base_of(client, name) for name in ("Claims", "Quotes")]
    for kb, source, page in zip(kbs, ("Help centre", "Policy pages"), ("late.html", "late-notice.html"), strict=True):
        await synced(client, (await source_in(client, [kb], source))["id"], page)

    assert len(await passages(client, *kbs)) == 1
    assert [len(await passages(client, kb)) for kb in kbs] == [1, 1]


DOCUMENTS, OTHER_ACCOUNTS = 400, 200
# Each other account holds the documents whose id ends below this, as copies of this account's rows.
EACH = "030"


def rows_visited(plan: dict[str, Any]) -> int:
    """The rows every node of a run plan read, kept or not. A lookup that finds nothing still counts once."""
    read = sum(plan.get(k, 0) for k in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Join Filter"))
    return max(1, round(read)) * round(plan["Actual Loops"]) + sum(rows_visited(p) for p in plan.get("Plans", []))


@pytest.mark.postgresql_only("reads PostgreSQL's query plan (EXPLAIN, ANALYZE)")
async def test_a_sources_copies_are_read_without_pairing_every_text_with_every_document(
    engine: AsyncEngine, tenant: str
) -> None:
    """With other accounts in the tables the planner expects about one row for this one, so a join on the digests
    reads every document once for every text."""
    store = KnowledgeStore(engine)
    source, base = source_row(tenant, "team_ops", "Site"), base_row(tenant, "team_ops", "Claims")
    with isolation.scope(tenant, "team_ops"):
        await store.create_source(source, [])
        await store.create_base(base, [source["id"]])
    # Numbered ids, so each other account holds the same documents on every run.
    items: list[dict[str, Any]] = [
        item_row(source["id"], f"Page {n}") | {"id": f"item_{n:012d}", "content_digest": f"text-{n}", "chunk_count": 1}
        for n in range(DOCUMENTS)
    ]
    await insert_rows(engine, tenant, "team_ops", kb_items, *items)
    piece = {"version": 1, "position": 0, "title": "Page", "section": "", "tokens": 1, "text": "Claims."}
    pieces = [piece | {"id": f"chk_{i['id'][5:]}", "item_id": i["id"]} for i in items]
    await insert_rows(engine, tenant, "team_ops", kb_chunks, *pieces)
    async with engine.begin() as c:
        for table in (kb_bases, kb_sources, kb_base_sources, kb_items, kb_chunks):
            columns = [column.name for column in table.columns]
            few = f" AND right(t.id, 3) < '{EACH}'" if table in (kb_items, kb_chunks) else ""
            picked = ", ".join("'x_' || n || :own" if k == "tenant_id" else f't."{k}"' for k in columns)
            names = ", ".join(f'"{k}"' for k in columns)
            await c.execute(
                sa.text(
                    f"INSERT INTO {table.name} ({names}) SELECT {picked} "  # noqa: S608
                    f"FROM {table.name} t, generate_series(1, :others) n "
                    f"WHERE t.tenant_id = :own{few}"
                ),
                {"own": tenant, "others": OTHER_ACCOUNTS},
            )
        await c.execute(sa.text("ANALYZE kb_bases, kb_sources, kb_base_sources, kb_items, kb_chunks"))

    ran: list[tuple[str, Any]] = []

    def keep(_conn: Any, _cursor: Any, statement: str, parameters: Any, _context: Any, _many: bool) -> None:
        if "content_digest" in statement:
            ran.append((statement, parameters))

    with isolation.scope(tenant, "team_ops"):
        event.listen(engine.sync_engine, "before_cursor_execute", keep)
        found = await store.text_copies(tenant, source_id=source["id"])
        event.remove(engine.sync_engine, "before_cursor_execute", keep)
        [(statement, parameters)] = ran
        async with store.tx() as c:
            explained = await c.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters)
            [plan] = explained.scalar_one()

    assert len(found) == DOCUMENTS
    assert rows_visited(plan["Plan"]) < 20 * DOCUMENTS, plan
