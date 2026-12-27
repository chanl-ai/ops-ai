"""Retiring documents and cleaning up a base's list, by failure mode: a retired document still cited or brought back by
a new version, a restore that loses what the document had, a bulk action that skips the access check or the limit, a
retire racing a sync, a reader retiring, and an export that runs formulas or leaves its filter."""

from __future__ import annotations

import csv
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore

from .test_bases_and_sources import data
from .test_doc_trust import FEES, as_role, base_with, builder, item, queried, searched, verify
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

CARDS = "A debit card withdraws 500 a day."
ASK = "outgoing wire costs"


async def retire(client: httpx.AsyncClient, item_id: str) -> None:
    r = await client.put(f"/v1/items/{item_id}/retired")
    assert r.status_code == 200, r.text


async def rows(client: httpx.AsyncClient, kb_id: str, **params: Any) -> list[str]:
    page = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents", params=params))
    return sorted(d["title"] for d in page["data"])


async def exported(client: httpx.AsyncClient, kb_id: str, **params: Any) -> str:
    r = await client.get(f"/v1/knowledge-bases/{kb_id}/documents", params={"format": "csv"} | params)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv"), r.text
    return r.text


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_a_retired_document_is_not_cited_until_it_is_restored(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        await retire(james, ids["Wire fees"])
        assert await searched(james, kb_id, ASK) == []
        assert await queried(james, kb_id, ASK) == []
        restored = await james.delete(f"/v1/items/{ids['Wire fees']}/retired")
        assert restored.status_code == 200, restored.text
        assert await searched(james, kb_id, ASK) == ["Wire fees"]


async def test_a_new_version_of_a_retired_document_stays_retired(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        source = (await item(james, ids["Wire fees"]))["sourceId"]
        await retire(james, ids["Wire fees"])
        page = {"name": "wire-fees.md", "title": "Wire fees", "text": "# Wire fees\n\nAn outgoing wire costs 45."}
        data(await james.post(f"/v1/sources/{source}/items", json=page))
        assert await searched(james, kb_id, ASK) == []
        assert await rows(james, kb_id, state="retired") == ["Wire fees"]


async def test_a_restore_gives_back_the_same_version_and_verification(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        await verify(james, ids["Wire fees"])
        before = await item(james, ids["Wire fees"])
        await retire(james, ids["Wire fees"])
        data(await james.delete(f"/v1/items/{ids['Wire fees']}/retired"))
        after = await item(james, ids["Wire fees"])
    kept = ("version", "verified", "verifiedBy", "verifiedAt", "chunks")
    assert [after.get(k) for k in kept] == [before.get(k) for k in kept]


async def test_the_list_hides_retired_documents_until_they_are_asked_for(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES), ("Card limits", CARDS))
        await retire(james, ids["Wire fees"])
        assert await rows(james, kb_id) == ["Card limits"]
        assert await rows(james, kb_id, state="retired") == ["Wire fees"]


async def test_the_list_narrows_to_one_owners_documents_and_counts_each_owner(engine: AsyncEngine, tenant: str) -> None:
    maya = "maya@harborpine.example"
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES), ("Card limits", CARDS))
        data(await james.put(f"/v1/items/{ids['Wire fees']}/owner", json={"owner": maya}))
        page = data(await james.get(f"/v1/knowledge-bases/{kb_id}/documents", params={"owner": maya}))
    assert [d["title"] for d in page["data"]] == ["Wire fees"], page
    assert page["facets"]["owner"][maya] == 1 and sum(page["facets"]["owner"].values()) == 2, page["facets"]


async def test_one_bulk_call_verifies_and_reassigns_every_document_named(engine: AsyncEngine, tenant: str) -> None:
    maya = "maya@harborpine.example"
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES), ("Card limits", CARDS))
        chosen = list(ids.values())
        data(await james.post("/v1/items/bulk", json={"ids": chosen, "action": "verify"}))
        data(await james.post("/v1/items/bulk", json={"ids": chosen, "action": "owner", "owner": maya}))
        for item_id in chosen:
            shown = await item(james, item_id)
            assert shown["verified"] is True and shown["owner"] == maya, shown


async def test_a_bulk_retire_checks_every_id_and_refuses_another_teams(engine: AsyncEngine, tenant: str) -> None:
    ana = ("ana@harborpine.example", "team_risk", {"team_risk": "builder"})
    async with _signed_in(engine, tenant, *ana) as other:
        _, theirs = await base_with(other, ("Risk limits", CARDS))
    async with builder(engine, tenant) as james:
        _, mine = await base_with(james, ("Wire fees", FEES))
        body = {"ids": [mine["Wire fees"], theirs["Risk limits"]], "action": "retire"}
        done = await james.post("/v1/items/bulk", json=body)
        assert done.status_code == 200 and theirs["Risk limits"] in done.text and "not_found" in done.text, done.text
        assert (await item(james, mine["Wire fees"]))["state"] == "retired"
    async with _signed_in(engine, tenant, *ana) as other:
        assert (await item(other, theirs["Risk limits"]))["state"] != "retired"


async def test_a_bulk_call_over_the_limit_changes_nothing(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        many = [ids["Wire fees"], *(f"itm_{n:012d}" for n in range(200))]
        r = await james.post("/v1/items/bulk", json={"ids": many, "action": "retire"})
        assert r.status_code == 400, r.text
        assert await rows(james, kb_id) == ["Wire fees"]


async def test_a_viewer_and_another_team_cannot_retire_a_document(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
    async with as_role(engine, tenant, "viewer") as ravi:
        one = await ravi.put(f"/v1/items/{ids['Wire fees']}/retired")
        many = await ravi.post("/v1/items/bulk", json={"ids": [ids["Wire fees"]], "action": "retire"})
        assert (one.status_code, many.status_code) == (403, 403), (one.text, many.text)
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        r = await ana.put(f"/v1/items/{ids['Wire fees']}/retired")
        assert r.status_code == 404 and r.json()["error"]["code"] != "route_not_found", r.text
    async with builder(engine, tenant) as james:
        assert await rows(james, kb_id) == ["Wire fees"]


async def test_a_retire_during_a_sync_of_its_source_is_refused(engine: AsyncEngine, tenant: str) -> None:
    store = KnowledgeStore(engine)
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        source = (await item(james, ids["Wire fees"]))["sourceId"]
        assert await store.claim(tenant, source, owner="lease_test", seconds=60)
        r = await james.put(f"/v1/items/{ids['Wire fees']}/retired")
        assert r.status_code == 409 and r.json()["error"]["code"] == "sync_running", r.text
        await store.release(tenant, source, owner="lease_test")
        await retire(james, ids["Wire fees"])


async def test_an_exported_title_cannot_run_as_a_formula(engine: AsyncEngine, tenant: str) -> None:
    title = '=HYPERLINK("http://evil.example","open")'
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, (title, FEES))
        cells = [c for row in csv.reader((await exported(james, kb_id)).splitlines()) for c in row]
    assert f"'{title}" in cells and title not in cells, cells


async def test_an_export_holds_only_the_filtered_rows_of_the_callers_team(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES), ("Card limits", CARDS))
        out = await exported(james, kb_id, search="Card")
        assert "Card limits" in out and "Wire fees" not in out, out
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        r = await ana.get(f"/v1/knowledge-bases/{kb_id}/documents", params={"format": "csv"})
        assert r.status_code == 404, r.text
