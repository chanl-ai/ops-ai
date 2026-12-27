"""A document's trust, by failure mode: an outdated one still cited, a verified one that does not move up,
 a verification that never expires, a reader silencing a document, a flag from someone who may not raise
one, an owner never told or told twice, and the next-sync date changing its meaning."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.store.knowledge import kb_outbox
from ops_service_kit.settings import Settings
from ops_store import background, isolation

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]
from .vectors_fake import ConceptEmbedder

TEAM = "team_ops"
JAMES = "james@harborpine.example"
RAVI = "ravi@harborpine.example"
FEES = "An outgoing wire costs 30 dollars."


def today() -> date:
    return datetime.now(UTC).date()


def builder(engine: AsyncEngine, tenant: str) -> httpx.AsyncClient:
    """The dev builder, on the app that indexes what is pushed."""
    return kb_client(engine, tenant, JAMES)


def as_role(engine: AsyncEngine, tenant: str, role: str) -> httpx.AsyncClient:
    return _signed_in(engine, tenant, RAVI, TEAM, {TEAM: role})


async def base_with(
    client: httpx.AsyncClient, *documents: tuple[str, str], name: str = "Payments"
) -> tuple[str, dict[str, str]]:
    """A base fed by a text source holding `documents` (title, body), added in that order: (base id, ids by title)."""
    base = data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": JAMES}), 201)
    body = {"type": "text", "name": f"{name} pages", "owner": JAMES, "kbIds": [base["id"]]}
    src = data(await client.post("/v1/sources", json=body), 201)
    ids: dict[str, str] = {}
    for title, text in documents:
        page = {"name": f"{title.lower().replace(' ', '-')}.md", "title": title, "text": f"# {title}\n\n{text}"}
        ids[title] = data(await client.post(f"/v1/sources/{src['id']}/items", json=page))["item"]["id"]
    return str(base["id"]), ids


async def queried(client: httpx.AsyncClient, kb_id: str, question: str) -> list[str]:
    found = data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))
    return [c["documentTitle"] for c in found["chunks"]]


async def searched(client: httpx.AsyncClient, kb_id: str, question: str, **extra: Any) -> list[str]:
    body = {"kbIds": [kb_id], "question": question} | extra
    return [p["title"] for p in data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]]


async def item(client: httpx.AsyncClient, item_id: str) -> dict[str, Any]:
    return data(await client.get(f"/v1/items/{item_id}"))


async def verify(client: httpx.AsyncClient, item_id: str, **extra: Any) -> None:
    data(await client.post(f"/v1/items/{item_id}/verify", json={"verified": True} | extra))


async def events(engine: AsyncEngine, tenant: str, name: str) -> int:
    q = sa.select(sa.func.count()).where(kb_outbox.c.tenant_id == tenant, kb_outbox.c.name == name)
    with isolation.tenant_wide("test: count a tenant's events", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            return int((await c.execute(q)).scalar_one())


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_an_outdated_document_leaves_search_and_the_test_sheet_until_the_mark_is_cleared(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        marked = await james.put(f"/v1/items/{ids['Wire fees']}/outdated", json={"note": "2025 schedule"})
        assert marked.status_code == 200, marked.text
        assert await searched(james, kb_id, "outgoing wire costs") == []
        assert await queried(james, kb_id, "outgoing wire costs") == []
        cleared = await james.delete(f"/v1/items/{ids['Wire fees']}/outdated")
        assert cleared.status_code == 200, cleared.text
        assert await searched(james, kb_id, "outgoing wire costs") == ["Wire fees"]


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_a_verified_document_passes_its_equal_and_never_one_scoring_over_15_percent_higher(
    engine: AsyncEngine, tenant: str
) -> None:
    better = ("Wire cutoff", "A domestic wire sent after the 5 pm cutoff goes out the next business day.")
    weaker = ("Parcel desk", "Domestic parcels sent before the 5 pm cutoff leave that day.")
    cutoff = "domestic wire sent after the 5 pm cutoff"
    hybrid = kb_client(engine, tenant, JAMES, embedder=ConceptEmbedder())
    async with hybrid as james:
        far_id, far = await base_with(james, better, weaker, name="Cutoffs")
        found = data(await james.post(f"/v1/knowledge-bases/{far_id}/query", json={"question": cutoff}))["chunks"]
        scores = {c["documentTitle"]: c["score"] for c in found}
        assert scores["Wire cutoff"] > 1.15 * scores["Parcel desk"], scores
        await verify(james, far["Parcel desk"])
        assert await queried(james, far_id, cutoff) == ["Wire cutoff", "Parcel desk"]
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Fees one", FEES), ("Fees two", FEES))
        first, second = await queried(james, kb_id, "outgoing wire costs dollars")
        await verify(james, ids[second])
        assert await queried(james, kb_id, "outgoing wire costs dollars") == [second, first]
        assert await searched(james, kb_id, "outgoing wire costs dollars") == [second, first]


async def test_verify_dates_the_next_review_from_the_bases_period_or_the_date_given(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES), ("Card limits", "A debit card withdraws 500 a day."))
        await verify(james, ids["Wire fees"])
        assert (await item(james, ids["Wire fees"]))["reviewDue"][:10] == str(today() + timedelta(days=365))
        until = str(today() + timedelta(days=30))
        await verify(james, ids["Card limits"], until=until)
        assert (await item(james, ids["Card limits"]))["reviewDue"][:10] == until


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_a_verification_past_its_review_date_reads_expired_and_stops_lifting_the_document(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Fees one", FEES), ("Fees two", FEES))
        first, second = await queried(james, kb_id, "outgoing wire costs")
        await verify(james, ids[second], until=str(today() - timedelta(days=1)))
        shown = await item(james, ids[second])
        assert "expired" in shown["state"].lower() and shown["verifiedAt"], shown
        assert shown["freshness"] == "stale" and "review" in shown["staleReason"].lower(), shown
        assert await queried(james, kb_id, "outgoing wire costs") == [first, second]


async def test_the_review_date_sits_beside_the_next_sync_date_and_does_not_replace_it(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        due = str(today() + timedelta(days=10))
        changed = await james.patch(f"/v1/items/{ids['Wire fees']}/review-by", json={"reviewDue": due})
        assert changed.status_code == 200, changed.text
        shown = await item(james, ids["Wire fees"])
        assert shown["reviewDue"][:10] == due and shown["reviewBy"] == "", shown


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_a_readers_flag_asks_the_owner_and_leaves_the_document_in_answers(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
    async with as_role(engine, tenant, "viewer") as ravi:
        raised = await ravi.post(f"/v1/items/{ids['Wire fees']}/flags", json={"kind": "outdated", "note": "old"})
        assert raised.status_code in (200, 201), raised.text
        refused = [
            await ravi.put(f"/v1/items/{ids['Wire fees']}/outdated", json={}),
            await ravi.post(f"/v1/items/{ids['Wire fees']}/verify", json={"verified": True}),
            await ravi.patch(f"/v1/items/{ids['Wire fees']}/review-by", json={"reviewDue": str(today())}),
            await ravi.patch(f"/v1/knowledge-flags/{raised.json()['data']['id']}", json={"status": "dismissed"}),
        ]
        assert [r.status_code for r in refused] == [403, 403, 403, 403], [r.text for r in refused]
    async with builder(engine, tenant) as james:
        assert await searched(james, kb_id, "outgoing wire costs") == ["Wire fees"]
        assert len((await item(james, ids["Wire fees"]))["openFlags"]) == 1


async def test_an_editor_resolving_a_flag_clears_it_from_the_document(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        flag = await james.post(f"/v1/items/{ids['Wire fees']}/flags", json={"kind": "check", "note": "confirm"})
        assert flag.status_code in (200, 201), flag.text
        done = await james.patch(f"/v1/knowledge-flags/{flag.json()['data']['id']}", json={"status": "resolved"})
        assert done.status_code == 200, done.text
        assert (await item(james, ids["Wire fees"]))["openFlags"] == []


async def test_a_chat_user_and_another_team_cannot_flag_a_document(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
    async with as_role(engine, tenant, "chat_user") as chat:
        r = await chat.post(f"/v1/items/{ids['Wire fees']}/flags", json={"kind": "check"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "role_required", r.text
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        r = await ana.post(f"/v1/items/{ids['Wire fees']}/flags", json={"kind": "check"})
        assert r.status_code == 404 and r.json()["error"]["code"] != "route_not_found", r.text
    async with builder(engine, tenant) as james:
        assert (await item(james, ids["Wire fees"]))["openFlags"] == []


async def test_one_flag_tells_the_owner_once(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        flag = await james.post(f"/v1/items/{ids['Wire fees']}/flags", json={"kind": "check"})
        assert flag.status_code in (200, 201), flag.text
    assert await events(engine, tenant, "knowledge.document.flagged") == 1


async def test_a_passed_review_date_tells_the_owner_once_however_often_the_pass_runs(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    every = replace(background.BY_KEY["knowledge_schedule"], every_s=0.05)
    monkeypatch.setitem(background.BY_KEY, "knowledge_schedule", every)
    files = KnowledgeFiles(tmp_path)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email=JAMES, tenant_id=tenant)
    app = create_kb_app(
        engine,
        auth=auth,
        files=files,
        agents=StaticAgents(),
        readings=LocalReadings(files),
        embedder=ConceptEmbedder(),
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb")
    async with app.router.lifespan_context(app), http as james:
        _, ids = await base_with(james, ("Wire fees", FEES))
        await verify(james, ids["Wire fees"], until=str(today() - timedelta(days=1)))
        for _ in range(100):
            if await events(engine, tenant, "knowledge.document.review_due"):
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.5)  # several more passes
    assert await events(engine, tenant, "knowledge.document.review_due") == 1


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_a_verified_only_search_leaves_out_what_nobody_verified(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Fees one", FEES), ("Fees two", FEES))
        await verify(james, ids["Fees two"])
        assert await searched(james, kb_id, "outgoing wire costs", verifiedOnly=True) == ["Fees two"]
