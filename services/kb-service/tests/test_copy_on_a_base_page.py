"""A base's page says what that base's search does: a document one base answers from can be left out of another, a
copy outside a base's scope takes no part, one search over two bases gives a text once, and a copy whose newer file
cannot be read never leaves the text with no answer."""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_base_sources, kb_bases, kb_chunks, kb_items, kb_sources
from ops_store import isolation

from .pdfs import DAMAGED_PDF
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
from .test_sync import upload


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


async def test_a_text_answers_once_while_one_copy_has_a_newer_file_that_cannot_be_read(
    client: httpx.AsyncClient,
) -> None:
    kb = await base_of(client)
    old, new = await two_copies(client, kb)
    await upload(client, old, "late.html", DAMAGED_PDF)
    data(await client.post(f"/v1/sources/{old}/sync"))

    [broken], [whole] = await items_of(client, old), await items_of(client, new)
    assert (broken["status"], broken["version"], whole["status"]) == ("failed", "v1", "indexed"), (broken, whole)
    answering = await passages(client, kb)
    assert len(answering) == 1 and answering[0] in (broken["id"], whole["id"]), answering


DOCUMENTS, OTHER_ACCOUNTS = 400, 200
# Each other account holds the documents whose id ends below this, as copies of this account's rows.
EACH = "030"


def rows_visited(plan: dict[str, Any]) -> int:
    """The rows every node of a run plan read, kept or not. A lookup that finds nothing still counts once."""
    read = sum(plan.get(k, 0) for k in ("Actual Rows", "Rows Removed by Filter", "Rows Removed by Join Filter"))
    return max(1, round(read)) * round(plan["Actual Loops"]) + sum(rows_visited(p) for p in plan.get("Plans", []))


async def seeded_among_other_accounts(
    engine: AsyncEngine, tenant: str, shared: int, retrieval: dict[str, Any] | None = None
) -> tuple[str, str, list[str]]:
    """A source of `DOCUMENTS` documents, each with one piece, feeding one base, among other accounts' copies of the
    same rows. The first `shared` documents hold their text two by two; every other text is one document's. The source,
    the base and the documents."""
    store = KnowledgeStore(engine)
    source, base = source_row(tenant, "team_ops", "Site"), base_row(tenant, "team_ops", "Claims")
    base["retrieval"] = retrieval or {}
    with isolation.scope(tenant, "team_ops"):
        await store.create_source(source, [])
        await store.create_base(base, [source["id"]])
    # Numbered ids, so each other account holds the same documents on every run.
    items: list[dict[str, Any]] = [
        item_row(source["id"], f"Page {n}")
        | {"id": f"item_{n:012d}", "content_digest": f"text-{n // 2 if n < shared else n}", "chunk_count": 1}
        for n in range(DOCUMENTS)
    ]
    await insert_rows(engine, tenant, "team_ops", kb_items, *items)
    piece = {"version": 1, "position": 0, "title": "Page", "section": "", "tokens": 1, "text": "Claims."}
    pieces = [piece | {"id": f"chk_{i['id'][5:]}", "item_id": i["id"], "metadata": {"region": "uk"}} for i in items]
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
    return source["id"], base["id"], [i["id"] for i in items]


@contextlib.contextmanager
def ran_with(engine: AsyncEngine, word: str) -> Generator[list[tuple[str, Any]]]:
    """The statements holding `word` that `engine` runs inside the block, with their parameters."""
    ran: list[tuple[str, Any]] = []

    def keep(_conn: Any, _cursor: Any, statement: str, parameters: Any, _context: Any, _many: bool) -> None:
        if word in statement:
            ran.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", keep)
    try:
        yield ran
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", keep)


async def visited(engine: AsyncEngine, tenant: str, statement: str, parameters: Any) -> int:
    with isolation.scope(tenant, "team_ops"):
        async with KnowledgeStore(engine).tx() as c:
            explained = await c.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", parameters)
            [plan] = explained.scalar_one()
    return rows_visited(plan["Plan"])


@pytest.mark.postgresql_only("reads PostgreSQL's query plan (EXPLAIN, ANALYZE)")
async def test_a_sources_copies_are_read_without_pairing_every_text_with_every_document(
    engine: AsyncEngine, tenant: str
) -> None:
    """With other accounts in the tables the planner expects about one row for this one, so a join on the digests
    reads every document once for every text. A text one document holds is no copy of anything and is not returned."""
    store = KnowledgeStore(engine)
    source, _, items = await seeded_among_other_accounts(engine, tenant, shared=40)

    with isolation.scope(tenant, "team_ops"), ran_with(engine, "content_digest") as ran:
        found = await store.text_copies(tenant, source_id=source)
    [(statement, parameters)] = ran

    assert sorted(c.id for c in found) == items[:40]
    assert await visited(engine, tenant, statement, parameters) < 20 * DOCUMENTS
    with isolation.scope(tenant, "team_ops"):
        named = await store.text_copies(tenant, item_ids=[items[0], items[-1]])
    assert sorted(c.id for c in named) == items[:2]


SOURCES, BASES, TEXTS, SHARED = 20, 10, 40, 20


@pytest.mark.postgresql_only("reads PostgreSQL's query plan (EXPLAIN, ANALYZE)")
async def test_a_sources_copies_are_read_in_step_with_the_answer_for_an_account_the_statistics_do_not_know(
    engine: AsyncEngine, tenant: str
) -> None:
    """Statistics taken before an account wrote its rows leave the planner expecting about one of each, so it rescans
    whatever it joins once per row. Every base here reads every source, which makes each rescan a long one."""
    await seeded_among_other_accounts(engine, f"other-{tenant}", shared=0)
    store = KnowledgeStore(engine)
    sources = [source_row(tenant, "team_ops", f"Site {n}") for n in range(SOURCES)]
    bases = [base_row(tenant, "team_ops", f"Desk {n}") for n in range(BASES)]
    with isolation.scope(tenant, "team_ops"):
        for source in sources:
            await store.create_source(source, [])
        for base in bases:
            await store.create_base(base, [s["id"] for s in sources])
    items: list[dict[str, Any]] = [
        item_row(source["id"], f"Page {n}")
        | {"content_digest": f"same-{n}" if at < 2 and n < SHARED else f"own-{at}-{n}", "chunk_count": 1}
        for at, source in enumerate(sources)
        for n in range(TEXTS)
    ]
    await insert_rows(engine, tenant, "team_ops", kb_items, *items)

    with isolation.scope(tenant, "team_ops"), ran_with(engine, "kb_") as ran:
        found = await store.text_copies(tenant, source_id=sources[0]["id"])

    assert len(found) == 2 * SHARED * BASES
    read = {"kb_items" in statement: await visited(engine, tenant, statement, p) for statement, p in ran}
    assert read[True] < 5 * (len(items) + len(found)), read
    # Who reads what can still be rescanned once per link, never once per document.
    assert sum(read.values()) - read[True] < 2 * SOURCES * BASES * (SOURCES + BASES), read


@pytest.mark.postgresql_only("reads PostgreSQL's query plan (EXPLAIN, ANALYZE)")
async def test_a_base_with_a_condition_reads_only_the_pieces_of_the_documents_it_compares(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    by_region = {"filters": {"conditions": [{"key": "region", "op": "exists"}]}}
    _, base, _ = await seeded_among_other_accounts(engine, tenant, shared=2, retrieval=by_region)

    with ran_with(engine, "kb_chunks.metadata") as ran:
        data(await client.get(f"/v1/knowledge-bases/{base}/documents"))

    assert ran, "the page judged the base's condition"
    assert sum([await visited(engine, tenant, *one) for one in ran]) < 40
