"""Deleting a base takes the pages and documents sources it made for itself, by failure mode: one another base of the
team also reads, one another team's base reads (the caller cannot see that link), and one that is syncing. A deleted
base's id is not issued again, whichever team asks."""

from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

TEAM = "team_ops"
JAMES = "james@harborpine.example"
PAGE = {"title": "Per diem", "text": "40 a day."}


async def travel(client: httpx.AsyncClient) -> tuple[str, str]:
    """A base with one written page: (its id, its pages source's id)."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Travel", "owner": JAMES}), 201)
    data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=PAGE), 201)
    src = next(s for s in data(await client.get("/v1/sources"))["data"] if s["name"] == "Travel pages")
    return str(kb["id"]), str(src["id"])


async def test_a_pages_source_another_base_reads_stays(client: httpx.AsyncClient) -> None:
    kb, src = await travel(client)
    other = data(await client.post("/v1/knowledge-bases", json={"name": "Finance", "owner": JAMES}), 201)
    data(await client.post(f"/v1/knowledge-bases/{other['id']}/sources", json={"sourceIds": [src]}))
    assert (await client.delete(f"/v1/knowledge-bases/{kb}")).status_code == 204
    kept = data(await client.get(f"/v1/knowledge-bases/{other['id']}"))["sources"]
    assert src in {s["sourceId"] for s in kept}, kept
    data(await client.get(f"/v1/sources/{src}"))


async def test_a_builder_deleting_a_base_keeps_a_source_another_teams_base_reads(
    engine: AsyncEngine, tenant: str
) -> None:
    """A tenant-wide caller can link one team's source to another team's base; the builder deleting the first base
    cannot see that link and must not delete what the other team reads."""
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        kb, src = await travel(james)
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        risk = data(await ana.post("/v1/knowledge-bases", json={"name": "Risk", "owner": JAMES}), 201)
    store = KnowledgeStore(engine)
    await store.attach(tenant, risk["id"], [src])
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        r = await james.delete(f"/v1/knowledge-bases/{kb}")
        assert r.status_code == 204, r.text
        data(await james.get(f"/v1/sources/{src}"))
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        kept = data(await ana.get(f"/v1/knowledge-bases/{risk['id']}"))["sources"]
        assert src in {s["sourceId"] for s in kept}, kept


async def test_a_base_whose_pages_source_is_syncing_stays_for_a_retry(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    kb, src = await travel(client)
    store = KnowledgeStore(engine)
    assert await store.claim(tenant, src, owner="lease_test", seconds=60)
    r = await client.delete(f"/v1/knowledge-bases/{kb}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "sync_running", r.text
    data(await client.get(f"/v1/knowledge-bases/{kb}"))
    await store.release(tenant, src, owner="lease_test")
    assert (await client.delete(f"/v1/knowledge-bases/{kb}")).status_code == 204
    assert (await client.get(f"/v1/sources/{src}")).status_code == 404


async def test_a_renamed_base_deleted_takes_its_pages_source(client: httpx.AsyncClient) -> None:
    kb, src = await travel(client)
    data(await client.patch(f"/v1/knowledge-bases/{kb}", json={"name": "Trips"}))
    assert (await client.delete(f"/v1/knowledge-bases/{kb}")).status_code == 204
    assert (await client.get(f"/v1/sources/{src}")).status_code == 404


async def test_a_source_from_sources_named_like_the_pages_source_stays(client: httpx.AsyncClient) -> None:
    """A source someone added from Sources under the name the base's pages source would take is theirs, not the
    base's; deleting the base keeps it and what it holds."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Travel", "owner": JAMES}), 201)
    body = {"type": "text", "name": "Travel pages", "owner": JAMES, "kbIds": [kb["id"]]}
    src = data(await client.post("/v1/sources", json=body), 201)
    assert (await client.delete(f"/v1/knowledge-bases/{kb['id']}")).status_code == 204
    data(await client.get(f"/v1/sources/{src['id']}"))


async def test_a_deleted_bases_id_is_refused_when_a_base_is_made_under_it_again(client: httpx.AsyncClient) -> None:
    """The delete writes one retired row per id; a second base made under the id would fail its own delete on that row
    for good, so the create is refused with a code the caller can act on (make a new id)."""
    body = {"id": "kb_travel_a1", "name": "Travel", "owner": JAMES}
    data(await client.post("/v1/knowledge-bases", json=body), 201)
    assert (await client.delete("/v1/knowledge-bases/kb_travel_a1")).status_code == 204
    again = await client.post("/v1/knowledge-bases", json=body)
    assert again.status_code == 409 and again.json()["error"]["code"] == "id_retired", again.text
    listed = data(await client.get("/v1/knowledge-bases"))["data"]
    assert "kb_travel_a1" not in {b["id"] for b in listed}, listed


async def test_an_id_another_team_holds_is_refused_as_id_taken(engine: AsyncEngine, tenant: str) -> None:
    """The id is unique in the tenant but the caller sees only its own team's bases, so the insert finds the clash;
    it must still say `id_taken` (make a new id), never a bare conflict a caller reads as a name to change."""
    body = {"id": "kb_held_a1", "name": "Travel", "owner": JAMES}
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        data(await james.post("/v1/knowledge-bases", json=body), 201)
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        again = await ana.post("/v1/knowledge-bases", json={**body, "name": "Risk"})
        assert again.status_code == 409 and again.json()["error"]["code"] == "id_taken", again.text


async def test_an_id_another_team_deleted_is_refused_too(engine: AsyncEngine, tenant: str) -> None:
    """The retired row is one per id in the tenant, not per team: a check that reads only the caller's team lets the id
    through, and the delete of that second base then fails on the first one's row."""
    body = {"id": "kb_shared_a1", "name": "Travel", "owner": JAMES}
    async with _signed_in(engine, tenant, JAMES, TEAM, {TEAM: "builder"}) as james:
        data(await james.post("/v1/knowledge-bases", json=body), 201)
        assert (await james.delete("/v1/knowledge-bases/kb_shared_a1")).status_code == 204
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        again = await ana.post("/v1/knowledge-bases", json={**body, "name": "Risk"})
        assert again.status_code == 409 and again.json()["error"]["code"] == "id_retired", again.text
