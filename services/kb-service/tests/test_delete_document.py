"""Deleting one document, by failure mode: another team's document reached by id, a viewer deleting one, its pieces
left in a base it feeds, and a sync bringing it back (a file a source holds is read again; a page a site still links is
fetched again until its tombstone is lifted)."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]
from .test_schedule_health import kb, site, web  # noqa: F401  # pyright: ignore[reportUnusedImport]
from .test_web_source import SITE, WebPlugin

TEAM = "team_ops"
JAMES = "james@harborpine.example"
FEES = {"name": "wire-fees.md", "title": "Wire fees", "text": "# Wire fees\n\nAn outgoing wire costs 30 dollars."}
LIMITS = {
    "name": "card-limits.md",
    "title": "Card limits",
    "text": "# Card limits\n\nA debit card withdraws 500 a day.",
}


async def pages(client: httpx.AsyncClient, kb_ids: list[str]) -> tuple[str, str]:
    """A text source feeding `kb_ids`, holding Wire fees and Card limits: (its id, Wire fees' item id)."""
    body = {"type": "text", "name": "Payments pages", "owner": JAMES, "kbIds": kb_ids}
    src = data(await client.post("/v1/sources", json=body), 201)
    fees = data(await client.post(f"/v1/sources/{src['id']}/items", json=FEES))
    data(await client.post(f"/v1/sources/{src['id']}/items", json=LIMITS))
    return str(src["id"]), str(fees["item"]["id"])


async def titles(client: httpx.AsyncClient, kb_id: str, question: str) -> set[str]:
    found = data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))
    return {c["documentTitle"] for c in found["chunks"]}


async def test_another_teams_document_answers_not_found(engine: AsyncEngine, tenant: str) -> None:
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        _, fees = await pages(james, [])
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        r = await ana.delete(f"/v1/items/{fees}")
        assert r.status_code == 404, r.text
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        data(await james.get(f"/v1/items/{fees}"))


async def test_a_viewer_cannot_delete_a_document(engine: AsyncEngine, tenant: str) -> None:
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        _, fees = await pages(james, [])
    async with _signed_in(engine, tenant, "ravi@harborpine.example", TEAM, {TEAM: "viewer"}) as ravi:
        r = await ravi.delete(f"/v1/items/{fees}")
        assert r.status_code == 403 and r.json()["error"]["code"] == "role_required", r.text
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        data(await james.get(f"/v1/items/{fees}"))


async def test_a_deleted_document_leaves_every_base_and_a_sync_does_not_read_it_again(
    client: httpx.AsyncClient,
) -> None:
    bases = [data(await client.post("/v1/knowledge-bases", json={"name": n, "owner": JAMES}), 201)["id"]
             for n in ("Payments", "Branch desk")]  # fmt: skip
    src, fees = await pages(client, bases)
    for b in bases:
        assert await titles(client, b, "outgoing wire costs") >= {"Wire fees"}
    assert (await client.delete(f"/v1/items/{fees}")).status_code == 204
    data(await client.post(f"/v1/sources/{src}/sync"))
    for b in bases:
        assert "Wire fees" not in await titles(client, b, "outgoing wire costs"), b
        assert await titles(client, b, "debit card withdraws a day") == {"Card limits"}, b
    held = {i["title"] for i in data(await client.get(f"/v1/sources/{src}/items"))["data"]}
    assert held == {"Card limits"}, held
    assert (await client.get(f"/v1/items/{fees}")).status_code == 404


async def test_a_deleted_page_stays_gone_after_a_sync_until_its_tombstone_is_lifted(
    kb: httpx.AsyncClient,  # noqa: F811
    web: WebPlugin,  # noqa: F811
) -> None:
    src = await site(kb)
    page = f"{SITE}/lending/fees"
    await kb.post(f"/v1/sources/{src['id']}/sync")
    held: list[dict[str, Any]] = data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]
    fees = next(i for i in held if i["path"] == page)
    assert (await kb.delete(f"/v1/items/{fees['id']}")).status_code == 204
    data(await kb.post(f"/v1/sources/{src['id']}/sync"))
    paths = {i["path"] for i in data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]}
    assert page not in paths and len(paths) == len(held) - 1, paths
    assert [t["id"] for t in data(await kb.get(f"/v1/sources/{src['id']}/tombstones"))] == [page]
    data(await kb.post(f"/v1/sources/{src['id']}/tombstones/lift", json={"ids": [page]}))
    data(await kb.post(f"/v1/sources/{src['id']}/sync"))
    assert page in {i["path"] for i in data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]}
