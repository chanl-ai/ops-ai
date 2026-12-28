"""The four lists on the shared list contract, each through its route, by failure mode: another tenant's or another
team's row shown; the total counting rows the caller cannot see; a page asked past the end answering empty instead
of the last page; rows that share a sort value repeated or skipped between pages; a health facet counting a base under
one health while its row says another."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore, knowledge
from ops_kb.store.document_list import document_page
from ops_kb.store.knowledge import NewBase, NewSource, kb_chunks, kb_items, kb_runs, kb_sources
from ops_service_kit.listing import ListParams
from ops_store import isolation
from ops_store.team_scope import acting_as

from .test_provisioned_bases import kb, person  # noqa: F401  # pyright: ignore[reportUnusedImport] - a fixture
from .test_team_isolation import outsider

# One moment for every seeded row, so only the primary key orders them.
AT = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)


def source_row(tenant: str, team: str, name: str) -> NewSource:
    return {
        "tenant_id": tenant,
        "id": f"src_{uuid4().hex[:12]}",
        "team_id": team,
        "type": "file",
        "name": name,
        "collection": "Policies",
        "owner": "Card operations",
        "sensitivity": "internal",
        "status": "active",
        "tags": [],
        "file_ids": [],
        "file_names": {},
        "created_by": "james@harborpine.example",
        "created_at": AT,
    }


async def _seed_sources(engine: AsyncEngine, tenant: str, team: str, *names: str) -> list[str]:
    store = KnowledgeStore(engine)
    made = [source_row(tenant, team, n) for n in names]
    with isolation.scope(tenant, team):
        for row in made:
            await store.create_source(row, [])
    return [r["id"] for r in made]


async def insert_rows(engine: AsyncEngine, tenant: str, team: str, table: sa.Table, *rows: dict[str, Any]) -> list[str]:
    """Rows written as `team` in `tenant`, with no check that their source is that team's: a stray row the list's own
    predicates must leave out."""
    with isolation.scope(tenant, team):
        async with KnowledgeStore(engine).tx() as c:
            for row in rows:
                await c.execute(sa.insert(table).values(tenant_id=tenant, team_id=team, **row))
    return [r["id"] for r in rows]


def run_row(source_id: str) -> dict[str, Any]:
    return {
        "id": f"run_{uuid4().hex[:12]}",
        "source_id": source_id,
        "trigger": "manual",
        "started_at": AT,
        "duration_sec": 1.0,
        "status": "success",
        "counts": {},
        "errors": [],
        "log": [],
        "started_by": "james@harborpine.example",
    }


def item_row(source_id: str, title: str, status: str = "indexed") -> dict[str, Any]:
    return {
        "id": f"item_{uuid4().hex[:12]}",
        "source_id": source_id,
        "path": f"{title}.pdf",
        "title": title,
        "mime": "application/pdf",
        "size": 10,
        "file_id": f"file_{uuid4().hex[:12]}",
        "digest": "d",
        "version": 1,
        "status": status,
        "chunk_count": 0,
        "owner": "Card operations",
        "created_at": AT,
    }


async def _page(c: httpx.AsyncClient, path: str, **params: Any) -> dict[str, Any]:
    r = await c.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def test_sources_list_only_the_teams_rows_with_ties_ordered_by_id(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    mine = await _seed_sources(engine, tenant, "team_ops", "Rates", "Hardship", "Mortgages")
    lending = await _seed_sources(engine, tenant, "team_lending", "Lending rates")
    elsewhere = f"t_{uuid4().hex[:10]}"
    other = await _seed_sources(engine, elsewhere, "team_ops", "Other tenant rates")

    first = await _page(kb, "/v1/sources", pageSize=2)
    second = await _page(kb, "/v1/sources", pageSize=2, page=2)
    past = await _page(kb, "/v1/sources", pageSize=2, page=9)
    shown = [r["id"] for r in first["data"] + second["data"]]
    # The same created_at for all three: the newest-first list then orders them by id, descending.
    assert shown == sorted(mine, reverse=True)
    assert (first["pagination"]["total"], first["facets"]["type"]) == (3, {"file": 3})
    assert (past["pagination"]["page"], [r["id"] for r in past["data"]]) == (2, [r["id"] for r in second["data"]])

    theirs = (await kb.get("/v1/sources", headers=outsider(tenant))).json()["data"]
    assert ([r["id"] for r in theirs["data"]], theirs["pagination"]["total"]) == (lending, 1)
    another = (await kb.get("/v1/sources", headers=person(elsewhere, "james@harborpine.example", "builder"))).json()
    assert [r["id"] for r in another["data"]["data"]] == other

    site = source_row(tenant, "team_ops", "Branch pages")
    site["type"], site["status"] = "text", "paused"
    with isolation.scope(tenant, "team_ops"):
        await KnowledgeStore(engine).create_source(site, [])
    for asked in ({"type": "text"}, {"status": "paused"}):
        kept = await _page(kb, "/v1/sources", **asked)
        assert ([r["id"] for r in kept["data"]], kept["pagination"]["total"]) == ([site["id"]], 1), asked
    both = await _page(kb, "/v1/sources", type=["file", "text"])
    assert (both["pagination"]["total"], both["facets"]["type"]) == (4, {"file": 3, "text": 1})


async def _per_source_list(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
    *,
    child: str,
    table: sa.Table,
    make: Callable[[str, str], dict[str, Any]],
) -> tuple[list[str], dict[str, Any]]:
    """Three rows of one source at one moment, and rows on the same source id written as another team and in another
    tenant (where a source of that id is that tenant's own); the route must answer the three alone."""
    [sid] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    elsewhere = f"t_{uuid4().hex[:10]}"
    other = source_row(elsewhere, "team_ops", "Rates")
    with isolation.scope(elsewhere, "team_ops"):
        await KnowledgeStore(engine).create_source({**other, "id": sid}, [])
    mine = await insert_rows(engine, tenant, "team_ops", table, make(sid, "a"), make(sid, "b"), make(sid, "c"))
    await insert_rows(engine, tenant, "team_lending", table, make(sid, "d"))
    await insert_rows(engine, elsewhere, "team_ops", table, make(sid, "e"))

    path = f"/v1/sources/{sid}/{child}"
    first = await _page(kb, path, pageSize=2)
    second = await _page(kb, path, pageSize=2, page=2)
    past = await _page(kb, path, pageSize=2, page=9)
    shown = [r["id"] for r in first["data"] + second["data"]]
    assert first["pagination"]["total"] == 3
    assert (past["pagination"]["page"], [r["id"] for r in past["data"]]) == (2, [r["id"] for r in second["data"]])
    return shown, {"mine": mine, "first": first}


async def test_runs_list_only_the_sources_team_rows_newest_first_with_ties_by_id(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    def make(sid: str, n: str) -> dict[str, Any]:
        return {**run_row(sid), "status": "failed" if n == "a" else "success"}

    shown, seen = await _per_source_list(kb, engine, tenant, child="runs", table=kb_runs, make=make)
    assert shown == sorted(seen["mine"], reverse=True)
    assert seen["first"]["facets"]["status"] == {"success": 2, "failed": 1}
    source = seen["first"]["data"][0]["sourceId"]
    failed = await _page(kb, f"/v1/sources/{source}/runs", status="failed")
    assert ([r["id"] for r in failed["data"]], failed["pagination"]["total"]) == (seen["mine"][:1], 1)


async def test_items_list_only_the_sources_team_rows_oldest_first_with_ties_by_id(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    def make(sid: str, n: str) -> dict[str, Any]:
        return item_row(sid, f"Policy {n}", "reading" if n == "a" else "indexed")

    try:
        shown, seen = await _per_source_list(kb, engine, tenant, child="items", table=kb_items, make=make)
        assert shown == sorted(seen["mine"])
        # Stored as reading, shown and counted as processing.
        assert seen["first"]["facets"]["status"] == {"processing": 1, "indexed": 2}
        [source] = {r["sourceId"] for r in seen["first"]["data"]}
        reading = await _page(kb, f"/v1/sources/{source}/items", status="processing")
        assert ([r["title"] for r in reading["data"]], reading["pagination"]["total"]) == (["Policy a"], 1)
    finally:
        # A reading item's file is in no store, and the schedule picks up every tenant's waiting items.
        with isolation.scope(tenant, "team_ops"):
            async with KnowledgeStore(engine).tx() as c:
                await c.execute(
                    sa.delete(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.status == "reading")
                )


def base_row(tenant: str, team: str, name: str, *, refreshed: bool = True, template: str | None = None) -> NewBase:
    return {
        "tenant_id": tenant,
        "id": f"kb_{uuid4().hex[:12]}",
        "team_id": team,
        "name": name,
        "slug": name.lower().replace(" ", "_"),
        "description": f"{name} for the card desk",
        "color": "blue",
        "owner": "Card operations",
        "collections": [],
        "retrieval": {},
        "created_by": "james@harborpine.example",
        "created_at": AT,
        "last_refreshed_at": AT if refreshed else None,
        "template_id": template,
    }


async def test_bases_list_only_the_teams_rows_with_health_counted_and_ids_answered(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    store = KnowledgeStore(engine)
    [failing] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    await insert_rows(engine, tenant, "team_ops", kb_items, item_row(failing, "Rate sheet", "failed"))
    amber = base_row(tenant, "team_ops", "Hardship", refreshed=False)
    amber["color"] = "amber"
    made = [
        base_row(tenant, "team_ops", "Disputes", template="banking/policies"),
        amber,
        base_row(tenant, "team_ops", "Rates"),
    ]
    with isolation.scope(tenant, "team_ops"):
        for row in made:
            await store.create_base(row, [failing] if row["name"] == "Rates" else [])
    lending = base_row(tenant, "team_lending", "Lending")
    with isolation.scope(tenant, "team_lending"):
        await store.create_base(lending, [])
    elsewhere = f"t_{uuid4().hex[:10]}"
    other = base_row(elsewhere, "team_ops", "Other tenant rates")
    with isolation.scope(elsewhere, "team_ops"):
        await store.create_base(other, [])
    mine = sorted((r["id"] for r in made), reverse=True)

    first = await _page(kb, "/v1/knowledge-bases", pageSize=2)
    second = await _page(kb, "/v1/knowledge-bases", pageSize=2, page=2)
    past = await _page(kb, "/v1/knowledge-bases", pageSize=2, page=9)
    assert [r["id"] for r in first["data"] + second["data"]] == mine
    assert first["pagination"]["total"] == 3
    assert first["facets"]["health"] == {"healthy": 1, "never": 1, "degraded": 1}
    assert {r["name"]: r["health"] for r in first["data"] + second["data"]} == {
        "Disputes": "healthy",
        "Hardship": "never",
        "Rates": "degraded",
    }
    assert (past["pagination"]["page"], [r["id"] for r in past["data"]]) == (2, [r["id"] for r in second["data"]])

    # Pickers and the chat screens' labels: exact rows by id with each base's own name and colour, whatever the
    # search says, never another team's; search and the template filter.
    picked = await _page(kb, "/v1/knowledge-bases", ids=[made[1]["id"], lending["id"]], search="zzz")
    assert [(r["id"], r["name"], r["color"]) for r in picked["data"]] == [(made[1]["id"], "Hardship", "amber")]
    assert [r["name"] for r in (await _page(kb, "/v1/knowledge-bases", search="hards"))["data"]] == ["Hardship"]
    templated = await _page(kb, "/v1/knowledge-bases", templateId="banking/policies")
    assert [r["name"] for r in templated["data"]] == ["Disputes"]
    # A health chosen narrows the rows and the total, and leaves its own counts whole.
    chosen = await _page(kb, "/v1/knowledge-bases", health=["degraded", "never"])
    assert ({r["name"] for r in chosen["data"]}, chosen["pagination"]["total"]) == ({"Hardship", "Rates"}, 2)
    assert chosen["facets"]["health"] == {"healthy": 1, "never": 1, "degraded": 1}

    theirs = (await kb.get("/v1/knowledge-bases", headers=outsider(tenant))).json()["data"]
    assert ([r["id"] for r in theirs["data"]], theirs["pagination"]["total"]) == ([lending["id"]], 1)
    another = await kb.get("/v1/knowledge-bases", headers=person(elsewhere, "james@harborpine.example", "builder"))
    assert [r["id"] for r in another.json()["data"]["data"]] == [other["id"]]


async def test_the_health_facet_counts_a_base_whose_only_document_failed_as_its_row_does(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """fails-when: a base never refreshed whose one document failed is counted under "never" in the Health facet
    while its row says "degraded", so the facet and the rows give two answers for one base."""
    [scans] = await _seed_sources(engine, tenant, "team_ops", "Scans")
    await insert_rows(engine, tenant, "team_ops", kb_items, item_row(scans, "Scanned notice", "failed"))
    teller = base_row(tenant, "team_ops", "Teller", refreshed=False)
    with isolation.scope(tenant, "team_ops"):
        await KnowledgeStore(engine).create_base(teller, [scans])

    page = await _page(kb, "/v1/knowledge-bases")
    assert [(r["name"], r["health"]) for r in page["data"]] == [("Teller", "degraded")]
    assert page["facets"]["health"] == {"degraded": 1}


async def test_a_base_whose_source_cannot_sync_is_degraded_in_its_row_its_page_and_the_facet(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """fails-when: a base reads "healthy" while a source it reads fails to sync or waits for its connection to be
    signed in again; the facet and the filter count that base under another word than its row; a source someone
    paused, which cannot sync until it is resumed, keeps a base degraded; or a source made with no settings, whose
    config is stored as JSON null, makes the list an error on SQL Server."""
    broken, signed_out, fine, paused = await _seed_sources(
        engine, tenant, "team_ops", "Rates", "Notices", "Fees", "Old fees"
    )
    src = kb_sources.c
    with isolation.scope(tenant, "team_ops"):
        store = KnowledgeStore(engine)
        async with store.tx() as c:
            mine = sa.update(kb_sources).where(src.tenant_id == tenant)
            await c.execute(mine.where(src.id == broken).values(failing_since=AT, failures_in_row=3))
            await c.execute(mine.where(src.id == signed_out).values(config={"paused": "needs_reconnect"}))
            await c.execute(mine.where(src.id == fine).values(config=sa.JSON.NULL))
            await c.execute(mine.where(src.id == paused).values(failing_since=AT, status="paused"))
        both = base_row(tenant, "team_ops", "Lending desk")
        await store.create_base(both, [broken, signed_out, fine])
        await store.create_base(base_row(tenant, "team_ops", "Fee desk"), [fine, paused])

    page = await _page(kb, "/v1/knowledge-bases")
    assert {r["name"]: r["health"] for r in page["data"]} == {"Lending desk": "degraded", "Fee desk": "healthy"}
    assert page["facets"]["health"] == {"degraded": 1, "healthy": 1}
    kept = await _page(kb, "/v1/knowledge-bases", health="degraded")
    assert [r["name"] for r in kept["data"]] == ["Lending desk"]
    detail = await _page(kb, f"/v1/knowledge-bases/{both['id']}")
    assert (detail["health"], detail["healthReasons"]) == (
        "degraded",
        ["1 source failed to sync", "1 source needs its connection signed in again"],
    )


# The store's own team predicate, with the row policy widened to every team of the tenant: only the query's
# `team_visible` keeps team_lending's rows out of a team_ops page, its total and its facets.
WIDE = "test: the list query's own team predicate, with the row policy open to every team"


async def test_base_page_keeps_another_teams_rows_out_by_its_own_predicate(engine: AsyncEngine, tenant: str) -> None:
    store = KnowledgeStore(engine)
    mine = [base_row(tenant, "team_ops", "Rates"), base_row(tenant, "team_ops", "Hardship", refreshed=False)]
    with isolation.scope(tenant, "team_ops"):
        for row in mine:
            await store.create_base(row, [])
    with isolation.scope(tenant, "team_lending"):
        await store.create_base(base_row(tenant, "team_lending", "Lending"), [])
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        page = (await store.base_page(tenant, ListParams())).page
    assert [r["id"] for r in page["data"]] == sorted((r["id"] for r in mine), reverse=True)
    assert (page["pagination"]["total"], page["facets"]) == (2, {"health": {"healthy": 1, "never": 1}})


async def test_source_page_keeps_another_teams_rows_out_by_its_own_predicate(engine: AsyncEngine, tenant: str) -> None:
    mine = await _seed_sources(engine, tenant, "team_ops", "Rates", "Hardship")
    await _seed_sources(engine, tenant, "team_lending", "Lending rates")
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        page = (await KnowledgeStore(engine).source_page(tenant, ListParams())).page
    assert [r["id"] for r in page["data"]] == sorted(mine, reverse=True)
    assert (page["pagination"]["total"], page["facets"]) == (2, {"type": {"file": 2}, "status": {"active": 2}})


async def test_run_page_keeps_another_teams_rows_out_by_its_own_predicate(engine: AsyncEngine, tenant: str) -> None:
    [sid] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    mine = await insert_rows(engine, tenant, "team_ops", kb_runs, run_row(sid), run_row(sid))
    await insert_rows(engine, tenant, "team_lending", kb_runs, {**run_row(sid), "status": "failed"})
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        page, _ = await KnowledgeStore(engine).run_page(tenant, sid, ListParams())
    assert [r["id"] for r in page["data"]] == sorted(mine, reverse=True)
    assert (page["pagination"]["total"], page["facets"]) == (2, {"status": {"success": 2}})


async def test_item_page_keeps_another_teams_rows_out_by_its_own_predicate(engine: AsyncEngine, tenant: str) -> None:
    [sid] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    mine = await insert_rows(engine, tenant, "team_ops", kb_items, item_row(sid, "Rate sheet"), item_row(sid, "Fees"))
    await insert_rows(engine, tenant, "team_lending", kb_items, item_row(sid, "Lending sheet", "failed"))
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        page, _ = await KnowledgeStore(engine).item_page(tenant, sid, ListParams())
    assert [r["id"] for r in page["data"]] == sorted(mine)
    assert (page["pagination"]["total"], page["facets"]) == (2, {"status": {"indexed": 2}})


async def test_document_page_keeps_another_teams_rows_out_by_its_own_predicate(
    engine: AsyncEngine, tenant: str
) -> None:
    store = KnowledgeStore(engine)
    [sid] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    base = base_row(tenant, "team_ops", "Rates")
    with isolation.scope(tenant, "team_ops"):
        await store.create_base(base, [sid])
    mine = await insert_rows(engine, tenant, "team_ops", kb_items, item_row(sid, "Rate sheet"), item_row(sid, "Fees"))
    await insert_rows(engine, tenant, "team_lending", kb_items, item_row(sid, "Lending sheet", "failed"))
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        page, _ = await document_page(
            store, tenant, base["id"], ListParams(), freshness={sid: "fresh"}, tags={sid: ["rates"]}
        )
    assert [r["id"] for r in page["data"]] == sorted(mine)
    assert page["pagination"]["total"] == 2
    assert (page["facets"]["status"], page["facets"]["tags"]) == ({"indexed": 2}, {"rates": 2})


async def test_documents_list_only_the_bases_team_rows_with_tags_and_shown_status_faceted(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """A base's documents across two sources, with a row on the same source written as another team and in another
    tenant. Tags are the source's, several to a row: a row counts under each of its tags and once in the total."""
    store = KnowledgeStore(engine)
    cards = source_row(tenant, "team_ops", "Cards feed")
    cards["tags"] = ["cards", "disputes"]
    rules = source_row(tenant, "team_ops", "Rules feed")
    rules["tags"] = ["cards"]
    cards["collection"], rules["collection"] = "Cards", "Compliance"
    with isolation.scope(tenant, "team_ops"):
        for row in (cards, rules):
            await store.create_source(row, [])
    base = base_row(tenant, "team_ops", "Card policies")
    with isolation.scope(tenant, "team_ops"):
        await store.create_base(base, [cards["id"], rules["id"]])
    elsewhere = f"t_{uuid4().hex[:10]}"
    with isolation.scope(elsewhere, "team_ops"):
        await store.create_source({**source_row(elsewhere, "team_ops", "Cards feed"), "id": cards["id"]}, [])
    mine = await insert_rows(
        engine,
        tenant,
        "team_ops",
        kb_items,
        item_row(cards["id"], "Dispute limits"),
        item_row(cards["id"], "Chargebacks", "reading"),
        item_row(cards["id"], "Lost card"),
        item_row(rules["id"], "Complaints policy"),
    )
    await insert_rows(engine, tenant, "team_lending", kb_items, item_row(cards["id"], "Lending sheet", "failed"))
    await insert_rows(engine, elsewhere, "team_ops", kb_items, item_row(cards["id"], "Other tenant sheet", "failed"))
    path = f"/v1/knowledge-bases/{base['id']}/documents"
    try:
        first = await _page(kb, path, pageSize=2)
        second = await _page(kb, path, pageSize=2, page=2)
        past = await _page(kb, path, pageSize=2, page=9)
        assert [r["id"] for r in first["data"] + second["data"]] == sorted(mine)
        assert first["pagination"]["total"] == 4
        assert (past["pagination"]["page"], [r["id"] for r in past["data"]]) == (2, [r["id"] for r in second["data"]])
        assert first["facets"] == {
            "sourceId": {cards["id"]: 3, rules["id"]: 1},
            "status": {"indexed": 3, "processing": 1},
            "collection": {"Cards": 3, "Compliance": 1},
            "feed": {"uploaded": 4},
            "docType": {"pdf": 4},
            "freshness": {"no_schedule": 4},
            "sensitivity": {"internal": 4},
            "tags": {"cards": 4, "disputes": 3},
            "owner": {"Card operations": 4},
            "state": {"unverified": 4},
            "staleReason": {},
            "empty": {"false": 1, "true": 3},
            "unused": {"false": 4},
        }
        # A tag keeps the rows holding it; its own facet still counts every tag over the other filters.
        tagged = await _page(kb, path, tags="disputes", status="indexed")
        indexed = [mine[0], mine[2]]
        assert ([r["id"] for r in tagged["data"]], tagged["pagination"]["total"]) == (sorted(indexed), 2)
        assert tagged["facets"]["tags"] == {"cards": 3, "disputes": 2}
        assert tagged["facets"]["status"] == {"indexed": 2, "processing": 1}
        shown = await _page(kb, path, status="processing", search="charge")
        assert [r["title"] for r in shown["data"]] == ["Chargebacks"]
        assert (await _page(kb, path, tags="disputes", collection="Compliance"))["pagination"]["total"] == 0
    finally:
        with isolation.scope(tenant, "team_ops"):
            async with store.tx() as c:
                await c.execute(
                    sa.delete(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.status == "reading")
                )


async def test_a_duplicate_names_its_copy_only_when_the_callers_team_can_see_it(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """The copy a duplicate repeats is named on the list row and the detail when it is the caller's team's; another
    team's copy keeps its id but gives no title or source name."""
    [mine] = await _seed_sources(engine, tenant, "team_ops", "Rates")
    [lending] = await _seed_sources(engine, tenant, "team_lending", "Lending rates")
    [kept] = await insert_rows(engine, tenant, "team_ops", kb_items, item_row(mine, "Rate sheet"))
    [hidden] = await insert_rows(engine, tenant, "team_lending", kb_items, item_row(lending, "Lending sheet"))
    same, other = item_row(mine, "Rate sheet copy"), item_row(mine, "Lending copy")
    await insert_rows(
        engine, tenant, "team_ops", kb_items, {**same, "duplicate_of": kept}, {**other, "duplicate_of": hidden}
    )
    rows = {r["id"]: r for r in (await _page(kb, f"/v1/sources/{mine}/items"))["data"]}
    assert rows[same["id"]]["duplicateCopy"] == {"title": "Rate sheet", "sourceName": "Rates"}
    assert rows[other["id"]]["duplicateOf"] == hidden and "duplicateCopy" not in rows[other["id"]]
    detail = await _page(kb, f"/v1/items/{other['id']}")
    assert detail["duplicateOf"] == hidden and "duplicateCopy" not in detail, detail
    # The query's own predicates, with the row policy open to every team: another team's item in this team's source
    # and this team's item in another team's source are not named.
    [crossed] = await insert_rows(engine, tenant, "team_lending", kb_items, item_row(mine, "Crossed sheet"))
    [stray] = await insert_rows(engine, tenant, "team_ops", kb_items, item_row(lending, "Stray sheet"))
    with isolation.tenant_wide(WIDE, tenant_id=tenant), acting_as("team_ops"):
        named = await KnowledgeStore(engine).copy_names(tenant, [kept, hidden, crossed, stray])
    assert [c.id for c in named] == [kept]


async def test_a_documents_pieces_are_searched_and_paged_on_the_server(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """The pieces tab reads a page: a search that is not sent to SQL, a page past its size, a withdrawn piece shown or
    another item's piece mixed in each fails here."""
    [source] = await _seed_sources(engine, tenant, "team_ops", "Refund policies")
    [item, other] = await insert_rows(
        engine, tenant, "team_ops", kb_items, item_row(source, "Refunds"), item_row(source, "Fees")
    )

    def piece(of: str, at: int, text: str, *, withdrawn: bool = False) -> dict[str, Any]:
        return {
            "id": f"ch_{uuid4().hex[:12]}",
            "item_id": of,
            "version": 1,
            "position": at,
            "title": "Refunds",
            "section": f"Section {at}",
            "page": None,
            "tokens": 5,
            "text": text,
            "withdrawn_at": AT if withdrawn else None,
        }

    await insert_rows(
        engine,
        tenant,
        "team_ops",
        kb_chunks,
        piece(item, 2, "A REFUND over 500 needs a second approver."),
        piece(item, 0, "Refunds are paid in 5 days."),
        piece(item, 1, "Cards are replaced free."),
        piece(item, 3, "An old refund rule.", withdrawn=True),
        piece(other, 0, "A refund fee applies."),
    )
    first = await _page(kb, f"/v1/items/{item}/chunks", search="refund", pageSize=1)
    assert [c["text"] for c in first["data"]] == ["Refunds are paid in 5 days."]
    assert (first["pagination"]["total"], first["pagination"]["hasNext"]) == (2, True)
    second = await _page(kb, f"/v1/items/{item}/chunks", search="refund", pageSize=1, page=2)
    assert [c["index"] for c in second["data"]] == [2]
    assert (await kb.get("/v1/items/item_missing/chunks")).status_code == 404


async def test_sources_not_in_a_base_leave_out_the_attached_ones_and_count_the_rest(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    """Choosing an existing source for a base: the list leaves out what the base already reads, and its total and
    counts are of what is left. A base the person may not read, or that does not exist, answers 404."""
    rates, hardship, mortgages = await _seed_sources(engine, tenant, "team_ops", "Rates", "Hardship", "Mortgages")
    body = {"name": "Lending", "owner": "james@harborpine.example", "sourceIds": [rates, hardship]}
    made = await kb.post("/v1/knowledge-bases", json=body)
    assert made.status_code == 201, made.text
    base = made.json()["data"]["id"]

    left = await _page(kb, "/v1/sources", notInKb=base)
    assert [r["id"] for r in left["data"]] == [mortgages]
    assert (left["pagination"]["total"], left["facets"]["type"]) == (1, {"file": 1})
    assert (await _page(kb, "/v1/sources"))["pagination"]["total"] == 3, "without the filter the list is whole"

    unknown = await kb.get("/v1/sources", params={"notInKb": "kb_nothing"})
    theirs = await kb.get("/v1/sources", params={"notInKb": base}, headers=outsider(tenant))
    assert (unknown.status_code, theirs.status_code) == (404, 404), (unknown.text, theirs.text)


async def test_copies_are_the_same_when_the_sources_are_too_many_to_name_in_a_statement(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past that limit every document of the account is read, those of sources no base of this one reads among them."""
    asked, beside, elsewhere, unread = await _seed_sources(engine, tenant, "team_ops", "A", "B", "C", "D")
    store = KnowledgeStore(engine)
    with isolation.scope(tenant, "team_ops"):
        await store.create_base(base_row(tenant, "team_ops", "Claims"), [asked, beside])
        await store.create_base(base_row(tenant, "team_ops", "Quotes"), [elsewhere])
    texts = {asked: ["both", "far", "stray", "alone"], beside: ["both"], elsewhere: ["far"], unread: ["stray"]}
    rows = [
        item_row(source, f"{source} {text}") | {"content_digest": text, "chunk_count": 1}
        for source, held in texts.items()
        for text in held
    ]
    await insert_rows(engine, tenant, "team_ops", kb_items, *rows)

    for limit in (knowledge.IDS_PER_STATEMENT, 1):
        monkeypatch.setattr(knowledge, "IDS_PER_STATEMENT", limit)
        with isolation.scope(tenant, "team_ops"):
            found = await store.text_copies(tenant, source_id=asked)
        assert sorted((c.content_digest, c.source_id) for c in found) == sorted([("both", asked), ("both", beside)])
