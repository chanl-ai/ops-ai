"""Table rows as the default split of a file source, by failure mode: items built before they recorded their settings
that are never rebuilt once the default gains `table_rows`, a base that saved the old default pinning new sources to it,
the switch back to the old split, and the knowledge schedule that moves existing sources over: one that never upgrades
a source saved with the old steps, starts a run on every pass for an item that cannot be rebuilt, queues every
rebuild of a team at once, or leaves a document card naming the pieces the rows replaced; two rebuilds whose writes
deadlock; and one that cannot tell a person's choice of steps from the old default, so a rollback or a choice is undone
on the next pass.
The schedule is driven as its background process runs it (`keep_syncing`), one pass at a time, over a real store."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from ops_identity.fastapi import DEV_TEAM
from ops_kb import jobs, schedule
from ops_kb.agents import StaticAgents
from ops_kb.files import KnowledgeFiles
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import (
    CardWrite,
    ChunkRow,
    ItemRow,
    PieceWrite,
    heartbeats,
    kb_bases,
    kb_items,
    kb_jobs,
    kb_runs,
    kb_sources,
    outbox_relay,
)
from ops_kb.store.vectors import PgVectorStore
from ops_service_kit.http import JsonValue
from ops_service_kit.narrow import json_object
from ops_service_kit.settings import Settings
from ops_store import background, isolation
from ops_store.job_runner import JobRunner
from ops_store.team_scope import acting_as

from .conftest import kb_client, sync_run, written
from .pdfs import HARDSHIP
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rebuild import finished
from .test_settings_audit import AuditLog
from .test_sync import file_source, upload
from .test_sync_settings import base, texts
from .vectors_fake import ConceptEmbedder

SWITCH = "OPS_KB_TABLE_ROWS_DEFAULT"
LEGACY = ["structure", "context_headers"]
WITH_ROWS = ["structure", "context_headers", "table_rows"]
# Two rows that differ by a number: a table kept whole in its text puts both fees in one piece.
FEES = (
    "Fees by currency.\n\n| Currency | Fee | Settles |\n|---|---|---|\n"
    "| Swiss franc 1 | fee 21 dollars | in 1 days |\n"
    "| Swiss franc 4 | fee 51 dollars | in 2 days |\n"
    "| Euro 2 | fee 32 dollars | in 3 days |"
)
ASK = "what is the fee for Swiss franc 4"


@pytest.fixture(autouse=True)
def rows_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most of this file is about the move to rows, which the code no longer makes by itself: the switch is set on
    here, and a test that needs it off or unset says so."""
    monkeypatch.setenv(SWITCH, "true")


async def _as_first_built(engine: AsyncEngine, tenant: str, source_id: str) -> None:
    """The source and its item as they were before settings were saved and items recorded what they were built with."""
    await written(
        engine,
        tenant,
        "test: a source and item from before settings were saved",
        sa.update(kb_sources)
        .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
        .values(settings=None),
        sa.update(kb_items)
        .where(kb_items.c.tenant_id == tenant, kb_items.c.source_id == source_id)
        .values(indexed_with=None),
    )


async def _as_saved_before_table_rows(engine: AsyncEngine, tenant: str, kb_id: str) -> None:
    """The base as every one was stored before table rows: its source defaults hold the old default steps and nothing
    says a person chose them. A create that names the steps is a choice, so this cannot be made over the API."""
    await written(
        engine,
        tenant,
        "test: a base saved before table rows",
        sa.update(kb_bases)
        .where(kb_bases.c.tenant_id == tenant, kb_bases.c.id == kb_id)
        .values(settings={"sourceDefaults": {"strategies": LEGACY, "size": 400, "overlap": 40, "childSize": 120}}),
    )


async def _read_under_other_ocr(engine: AsyncEngine, tenant: str, source_id: str) -> None:
    """The source's items as they were read when the environment's OCR mode was another one."""
    await written(
        engine,
        tenant,
        "test: an item read under another OCR mode",
        sa.update(kb_items)
        .where(kb_items.c.tenant_id == tenant, kb_items.c.source_id == source_id)
        .values(read_with="reading-1:off:eng"),
    )


async def _without_file(engine: AsyncEngine, tenant: str, source_id: str) -> None:
    """The item as an app connection's fetch made it before fetched content was kept as a file."""
    await written(
        engine,
        tenant,
        "test: an item that kept no file",
        sa.update(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.source_id == source_id).values(file_id=""),
    )


async def fee_source(client: httpx.AsyncClient, kb_id: str, name: str = "Fee pages") -> dict[str, Any]:
    """A text source read by the base, with the fee table written into it as one item."""
    src = data(await client.post("/v1/sources", json={"type": "text", "name": name, "kbIds": [kb_id]}), 201)
    item = {"name": "wire-fees", "title": "Wire fees", "text": FEES}
    data(await client.post(f"/v1/sources/{src['id']}/items", json=item))
    return src


class OneTenantStore(KnowledgeStore):
    """The store the schedule visits one tenant of. A pass visits every tenant holding a source, and the sources other
    tests left in the database are stale too: their rebuilds would run before the test's own."""

    def __init__(self, engine: AsyncEngine, tenant: str) -> None:
        super().__init__(engine)
        self.only = tenant

    async def tenants(self) -> list[str]:
        return [self.only]


def beat_service(
    engine: AsyncEngine,
    tenant: str,
    intake: KnowledgeFiles,
    readings: LocalReadings | None = None,
    embedder: ConceptEmbedder | None = None,
) -> KnowledgeService:
    """The service the knowledge schedule runs on, with the environment's switch as it is when this is called. With an
    `embedder` its rebuilds embed the pieces they write, as the running service's do."""
    service = KnowledgeService(
        OneTenantStore(engine, tenant),
        intake,
        HybridRetriever(engine, embedder),
        StaticAgents(),
        readings=readings or LocalReadings(intake),
        embedder=embedder,
        vectors=PgVectorStore(engine) if embedder is not None else None,
    )
    return service


async def one_pass(service: KnowledgeService, monkeypatch: pytest.MonkeyPatch) -> None:
    """One pass of the knowledge schedule as its background process runs it, over the service's tenant. The process ends
    itself after the last step of the pass, so a test sees exactly one and the rebuilds it started keep running."""
    stop = asyncio.Event()
    last = schedule.purge_scores

    async def then_stop(svc: KnowledgeService, now: datetime) -> int:
        try:
            return await last(svc, now)
        finally:
            stop.set()

    monkeypatch.setattr(schedule, "purge_scores", then_stop)
    try:
        await asyncio.wait_for(schedule.keep_syncing(service, stop), timeout=20)
    finally:
        monkeypatch.setattr(schedule, "purge_scores", last)


def job_worker(service: KnowledgeService) -> JobRunner:
    """The job runner a server runs, over this service."""
    return jobs.worker(service, beats=heartbeats(service.store.engine))


async def _jobs_in(service: KnowledgeService, *states: str) -> int:
    """How many of the tenant's jobs are in one of these states."""
    tenant = cast(OneTenantStore, service.store).only
    count = sa.select(sa.func.count()).select_from(kb_jobs)
    count = count.where(kb_jobs.c.tenant_id == tenant, kb_jobs.c.status.in_(states))
    with isolation.tenant_wide("test: count the jobs", tenant_id=tenant):
        async with isolation.isolated_tx(service.store.engine) as c:
            return int((await c.execute(count)).scalar_one())


async def settled(service: KnowledgeService) -> None:
    """The rebuilds a pass queued, and any they queued in turn, run to their end."""
    async with background.supervisor():
        worker = job_worker(service)
        for _ in range(1500):
            await worker.pump()
            await worker.drain()
            if not await _jobs_in(service, "queued", "claimed"):
                return
            await asyncio.sleep(0.02)
    raise AssertionError("the queued rebuilds never ended")


async def settings_runs(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    runs = data(await client.get(f"/v1/sources/{source_id}/runs"))["data"]
    return [r for r in runs if r["trigger"] == "settings"]


async def test_items_with_no_recorded_settings_are_rebuilt_once_the_default_gains_table_rows(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such an item was split with the defaults of its day; read against today's it looks up to date and never
    rebuilds, so its tables stay in one piece."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as before:
        src = await file_source(before)
        await upload(before, src["id"], "hardship.pdf", HARDSHIP)
        await sync_run(before, src["id"])
        await _as_first_built(engine, tenant, src["id"])
        assert data(await before.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False
    monkeypatch.setenv(SWITCH, "true")
    async with kb_client(engine, tenant, files=intake) as after:
        assert data(await after.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is True
        await sync_run(after, src["id"])
        assert data(await after.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False


async def test_a_base_that_saved_the_old_default_does_not_pin_new_sources_to_it(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    """Every base saved the default steps with its settings, so each one held the old list; read as a choice, it would
    keep every new source of an existing base off table rows. The base is planted in the database: the same steps sent
    over the API are a person's choice (the test below), and this one pinned them as the old default."""
    kb_id = await base(client, "Fee schedules")
    await _as_saved_before_table_rows(engine, tenant, kb_id)
    shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fee sheets", "kbIds": [kb_id]}), 201)
    assert shown["sourceDefaults"]["strategies"] == WITH_ROWS
    assert src["ingest"]["strategies"] == [*WITH_ROWS, "card"]


async def test_switching_the_default_off_gives_a_new_source_the_old_split(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way back if row pieces answer worse in production: a setting, with no code change."""
    steps: dict[str, list[str]] = {}
    for flag in ("true", "false"):
        monkeypatch.setenv(SWITCH, flag)
        async with kb_client(engine, tenant) as client:
            made = data(await client.post("/v1/sources", json={"type": "push", "name": f"Fees {flag}"}), 201)
            steps[flag] = made["ingest"]["strategies"]
    assert steps == {"true": [*WITH_ROWS, "card"], "false": [*LEGACY, "card"]}


@pytest.mark.postgresql_only("asks the keyword lane, which SQL Server does not have")
async def test_the_schedule_moves_a_source_saved_with_the_old_steps_to_table_rows_and_back_with_the_switch(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A preset change re-indexes nothing: a source saved with the old steps keeps them, and its table keeps both
    fees in one piece, until the schedule saves the new steps and rebuilds it, in the audit log as the schedule's
    change. Turned off, the same pass puts it back at once, though the last rebuild was moments ago."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        kb_id = await base(old, "Wire fees")
        src = await fee_source(old, kb_id)
        assert src["ingest"]["strategies"] == [*LEGACY, "card"]
        whole = (await texts(old, kb_id, ASK))[0]
    assert "fee 21 dollars" in whole and "fee 51 dollars" in whole, whole

    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as new:
        shown = data(await new.get(f"/v1/sources/{src['id']}"))
        row = (await texts(new, kb_id, ASK))[0]
        runs = await settings_runs(new, src["id"])
    assert shown["ingest"]["strategies"] == [*WITH_ROWS, "card"], shown["ingest"]
    assert (shown["ingest"]["preset"], shown["reindexNeeded"]) == ("documents", False), shown
    assert "fee 51 dollars" in row and "fee 21 dollars" not in row, row
    assert len(runs) == 1, f"the second pass started another run: {runs}"

    monkeypatch.setenv(SWITCH, "false")
    service = beat_service(engine, tenant, intake)
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as back:
        shown = data(await back.get(f"/v1/sources/{src['id']}"))
        again = (await texts(back, kb_id, ASK))[0]
    # With the switch off the old steps are the default, so they read as Documents and not as Email templates.
    assert (shown["ingest"]["strategies"], shown["ingest"]["preset"], shown["reindexNeeded"]) == (
        [*LEGACY, "card"],
        "documents",
        False,
    ), shown
    assert "fee 21 dollars" in again and "fee 51 dollars" in again, again

    log = AuditLog()
    relay = outbox_relay(engine, {"platform": log.client()})
    while await relay.once():
        pass
    moved = [e for e in log.about(src["id"]) if e["payload"]["action"] == "knowledge.source.settings"]
    assert [e["actor"] for e in moved] == ["knowledge schedule", "knowledge schedule"], moved


class BrokenReadings(LocalReadings):
    """Fails to read the files named in `broken`, as a document the split cannot take does."""

    broken: frozenset[str] = frozenset()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if file_id in self.broken:
            raise RuntimeError("the reading cannot be split")
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_source_whose_items_cannot_be_rebuilt_starts_no_run_on_the_passes_after(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item that fails to rebuild, or has no stored file to rebuild from, stays built under the old settings, so
    each pass would find it again and start a run: one a minute for ever. The one with no file still gets its steps.
    The stopped run says which document stopped it and the kind of error, never the error's own text."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        kb_id = await base(old, "Wire fees")
        failing = await fee_source(old, kb_id, "Fee pages")
        no_file = await fee_source(old, kb_id, "Fee pages from an app")
        item = data(await old.get(f"/v1/sources/{failing['id']}/items"))["data"][0]
        file_id = item["fileId"]
    await _as_first_built(engine, tenant, failing["id"])
    await _without_file(engine, tenant, no_file["id"])

    monkeypatch.setenv(SWITCH, "true")
    readings = BrokenReadings(intake)
    readings.broken = frozenset({file_id})
    service = beat_service(engine, tenant, intake, readings)
    # The queue tries a crashed rebuild again: at once here, not after the backoff's minutes.
    monkeypatch.setattr(jobs, "BACKOFF_S", (0.0, 0.0, 0.0))
    await one_pass(service, monkeypatch)
    await settled(service)
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        failing_runs = await settings_runs(client, failing["id"])
        no_file_runs = await settings_runs(client, no_file["id"])
        no_file_steps = data(await client.get(f"/v1/sources/{no_file['id']}"))["ingest"]["strategies"]
    assert len(failing_runs) == 1, f"a run on every pass: {failing_runs}"
    assert failing_runs[0]["status"] == "failed", failing_runs
    reasons = [
        (e.get("errorClass"), e.get("message"), e.get("itemId"), e.get("itemTitle")) for e in failing_runs[0]["errors"]
    ]
    assert reasons == [("RuntimeError", "The rebuild stopped on an unexpected error.", item["id"], item["title"])]
    assert "cannot be split" not in str(failing_runs[0]), "the run carries the error's own text"
    assert no_file_runs == [] and no_file_steps == [*WITH_ROWS, "card"], (no_file_runs, no_file_steps)


async def test_a_pass_that_finds_nothing_to_rebuild_reads_no_document(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass runs every minute: it asks which splits the documents of each source have, not for the documents."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    async with kb_client(engine, tenant, files=intake) as client:
        kb_id = await base(client, "Wire fees")
        for n in range(2):
            await fee_source(client, kb_id, f"Fee pages {n}")
    service = beat_service(engine, tenant, intake)
    await schedule.rebuild_stale(service)
    read: list[int] = []
    items = service.store.items

    async def counted(*args: Any, **kwargs: Any) -> list[ItemRow]:
        found = await items(*args, **kwargs)
        read.append(len(found))
        return found

    monkeypatch.setattr(service.store, "items", counted)
    started = await schedule.rebuild_stale(service)
    assert (started, read) == ([], []), (started, read)


async def test_the_schedule_queues_one_rebuild_of_a_team_at_a_time_on_two_servers(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every source is stale after a deploy. Queued together, a team's rebuilds would hold up the syncs it asks for
    after them. Two servers' passes at the same moment queue one for the team, and the next follows once it ended;
    another team's rebuild does not wait for it."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    fraud = {"X-Team-Id": "team_fraud"}
    async with kb_client(engine, tenant, files=intake) as client:
        kb_id = await base(client, "Wire fees")
        mine = [(await fee_source(client, kb_id, f"Fee pages {n}"))["id"] for n in range(3)]
        made = {"name": "Fraud fees", "owner": "maya@harborpine.example"}
        theirs = data(await client.post("/v1/knowledge-bases", json=made, headers=fraud), 201)["id"]
        page = {"title": "Fees", "text": "## Fees\n\n| Item | Fee |\n| --- | --- |\n| Wire | 30 |\n| Card | 5 |"}
        added = await client.post(f"/v1/knowledge-bases/{theirs}/pages", json=page, headers=fraud)
        assert added.is_success, added.text
        [other] = [s["id"] for s in data(await client.get("/v1/sources", headers=fraud))["data"]]
    for source_id in (*mine, other):
        await _as_first_built(engine, tenant, source_id)

    async def rebuilds() -> list[str]:
        r = kb_runs
        q = sa.select(r.c.source_id).where(r.c.tenant_id == tenant, r.c.trigger == "settings").order_by(r.c.started_at)
        with isolation.tenant_wide("test: the rebuilds queued", tenant_id=tenant):
            async with isolation.isolated_tx(engine) as c:
                return [str(i) for i in (await c.execute(q)).scalars()]

    servers = [beat_service(engine, tenant, intake) for _ in range(2)]
    seen: list[tuple[int, int]] = []
    for _ in range(3):
        await asyncio.gather(*(schedule.rebuild_stale(s) for s in servers))
        ran = await rebuilds()
        seen.append((sum(i in mine for i in ran), ran.count(other)))
        await settled(servers[0])
    async with kb_client(engine, tenant, files=intake) as client:
        left = [i for i in mine if data(await client.get(f"/v1/sources/{i}"))["reindexNeeded"]]
    assert (seen, left) == ([(1, 1), (2, 1), (3, 1)], []), (seen, left)


async def test_a_card_kept_for_the_same_text_points_its_claims_at_the_rows_that_replaced_the_table(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A card is kept while the document's text is the same, and a split does not change the text; its claims name the
    pieces of the old split, and the piece that held the table is withdrawn for its rows. A claim quoting two cells of
    a row has no piece that holds it whole, so it is dropped, and the rebuild's log counts the cards that lost one."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant, files=intake) as old:
        kb_id = await base(old, "Wire fees")
        src = await fee_source(old, kb_id)
        approved = data(await old.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await finished(old, approved["rebuild"]["id"])
        item_id = data(await old.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
        with acting_as(DEV_TEAM):
            item = (await store.items(tenant, item_id=item_id))[0]
            table_piece = (await store.chunks(tenant, item_id))[0].id
            claim: dict[str, JsonValue] = {
                "text": "Swiss franc 4 costs 51 dollars.",
                "pieceId": table_piece,
                "page": None,
                "quote": "fee 51 dollars",
            }
            across_cells: dict[str, JsonValue] = {
                "text": "Swiss franc 4 costs 51 dollars and settles in 2 days.",
                "pieceId": table_piece,
                "page": None,
                "quote": "fee 51 dollars | in 2 days",
            }
            card = CardWrite(
                type="Fee list", author="", doc_date="", summary="Wire fees.", claims=[claim, across_cells]
            )
            await store.put_card(
                tenant, item.team_id, item_id, version=item.version, digest=item.content_digest, card=card
            )
    monkeypatch.setenv(SWITCH, "true")
    async with kb_client(engine, tenant, files=intake) as new:
        saved = data(await new.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": [*WITH_ROWS, "card"]}}))
        run = await finished(new, saved["rebuild"]["id"])
    with acting_as(DEV_TEAM):
        live = {c.id for c in await store.chunks(tenant, item_id)}
        kept = await store.card(tenant, item_id)
    assert kept is not None and kept.claims, kept
    assert [json_object(c)["pieceId"] in live for c in kept.claims] == [True], (kept.claims, live)
    assert [json_object(c)["quote"] for c in kept.claims] == ["fee 51 dollars"], kept.claims
    assert any(line.startswith("Kept cards that dropped a claim") and line.endswith(": 1.") for line in run["log"]), (
        run["log"]
    )


async def steps_of(client: httpx.AsyncClient, source_id: str) -> list[str]:
    return list(data(await client.get(f"/v1/sources/{source_id}"))["ingest"]["strategies"])


async def chosen(client: httpx.AsyncClient, source_id: str, steps: list[str]) -> None:
    """A person's save of the source's split steps, with the rebuild it starts run to its end."""
    saved = data(await client.patch(f"/v1/sources/{source_id}", json={"ingest": {"strategies": steps}}))
    if saved["rebuild"]:
        await finished(client, saved["rebuild"]["id"])


async def moved_by_the_schedule(engine: AsyncEngine, source_id: str) -> int:
    """How many settings changes the schedule made on the source, as the audit log received them."""
    log = AuditLog()
    relay = outbox_relay(engine, {"platform": log.client()})
    while await relay.once():
        pass
    return len([e for e in log.about(source_id) if e["actor"] == "knowledge schedule"])


async def test_a_source_a_person_set_back_to_the_old_steps_is_not_upgraded_again_but_one_never_upgraded_is(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schedule cannot tell a person's choice of the old steps from the old default, so the per-source rollback
    (Table rows off) was saved to table rows again within a minute while the switch is on. The upgrade is one step per
    source: a source it already moved stays where the person put it, and another with the old steps is still moved."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        kb_id = await base(old, "Wire fees")
        first = await fee_source(old, kb_id, "Fee pages")
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        assert await steps_of(client, first["id"]) == [*WITH_ROWS, "card"], "the first pass upgrades it"
        await chosen(client, first["id"], [*LEGACY, "card"])
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        second = await fee_source(old, kb_id, "Fee pages 2")
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        now = {"first": await steps_of(client, first["id"]), "second": await steps_of(client, second["id"])}
    assert now == {"first": [*LEGACY, "card"], "second": [*WITH_ROWS, "card"]}, now


async def test_a_process_with_the_switch_on_and_one_with_it_off_do_not_undo_each_other_every_pass(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During a deploy or a rollback two processes hold different switches: each pass of one flipped the source the
    other had just flipped, a rebuild a minute for ever. Each direction runs once per source."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        src = await fee_source(old, await base(old, "Wire fees"))
    off = beat_service(engine, tenant, intake)
    monkeypatch.setenv(SWITCH, "true")
    on = beat_service(engine, tenant, intake)
    for service in (on, off, on, off, on, off):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        steps = await steps_of(client, src["id"])
    assert (steps, await moved_by_the_schedule(engine, src["id"])) == ([*LEGACY, "card"], 2)


async def test_a_source_made_after_the_change_and_left_on_the_old_steps_by_choice_stays_there(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source made while the switch is on already follows the default, so the old steps on it are a person's
    choice, not the old default the schedule moves."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    async with kb_client(engine, tenant, files=intake) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        await chosen(client, src["id"], [*LEGACY, "card"])
    service = beat_service(engine, tenant, intake)
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        steps = await steps_of(client, src["id"])
    assert (steps, await moved_by_the_schedule(engine, src["id"])) == ([*LEGACY, "card"], 0)


async def test_table_rows_a_person_chose_after_the_schedule_reverted_a_source_stay_while_the_switch_is_off(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way back (switch off) reverts a source once; the person who then turns Table rows on for it is not
    reverted on the next pass."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        src = await fee_source(old, await base(old, "Wire fees"))
    off = beat_service(engine, tenant, intake)
    monkeypatch.setenv(SWITCH, "true")
    on = beat_service(engine, tenant, intake)
    for service in (on, off):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        assert await steps_of(client, src["id"]) == [*LEGACY, "card"], "the way back reverted it"
        await chosen(client, src["id"], [*WITH_ROWS, "card"])
    for _ in range(2):
        await one_pass(off, monkeypatch)
        await settled(off)
    async with kb_client(engine, tenant, files=intake) as client:
        steps = await steps_of(client, src["id"])
    assert (steps, await moved_by_the_schedule(engine, src["id"])) == ([*WITH_ROWS, "card"], 2)


async def test_table_rows_turned_off_in_a_base_stay_off_after_a_reload_and_a_new_source_gets_the_old_steps(
    client: httpx.AsyncClient,
) -> None:
    """The console saves the old steps for the switch off, which is also what every base held before table rows, so the
    read took them for the old default and the base read back on: it could not be turned off, and its new sources still
    got rows. Turned on again, it reads on."""
    kb_id = await base(client, "Fee schedules")
    data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"strategies": LEGACY}}))
    shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fee sheets", "kbIds": [kb_id]}), 201)
    assert shown["sourceDefaults"]["strategies"] == LEGACY, shown["sourceDefaults"]
    assert "table_rows" not in src["ingest"]["strategies"], src["ingest"]
    data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"strategies": WITH_ROWS}}))
    assert data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sourceDefaults"]["strategies"] == WITH_ROWS


async def test_a_source_the_schedule_left_alone_is_not_moved_when_a_person_later_saves_the_old_steps(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a move wrote the mark, so a source on other steps (or on rows) carried none, and the old steps a person
    saved on it afterwards were taken for the old default and moved to rows within a minute."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        kb_id = await base(old, "Wire fees")
        made = {"type": "text", "name": "Fee pages", "kbIds": [kb_id], "ingest": {"strategies": ["fixed"]}}
        src = data(await old.post("/v1/sources", json=made), 201)
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        await chosen(client, src["id"], [*LEGACY, "card"])
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        steps = await steps_of(client, src["id"])
    assert (steps, await moved_by_the_schedule(engine, src["id"])) == ([*LEGACY, "card"], 0)


async def test_the_schedule_leaves_a_source_a_run_holds_and_moves_it_once_the_run_ends(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass saved a source's config with no lease, so a tool source's running sync, which saves the config it read
    before whole, erased the mark and the person's rollback was undone. A source a run holds waits for the next pass."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        src = await fee_source(old, await base(old, "Wire fees"))
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    held = await service.take_lease(tenant, src["id"])
    assert held is not None
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        while_held = await steps_of(client, src["id"])
    await held.release()
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        after = await steps_of(client, src["id"])
    assert (while_held, after) == ([*LEGACY, "card"], [*WITH_ROWS, "card"])


async def test_a_mark_is_saved_on_the_source_as_it_is_under_the_lease_not_as_the_pass_listed_it(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass lists every source and then visits them one by one, so a sync can save its place in a source's config
    after the list was read and before the pass takes the lease. The mark is built from the row read under the lease:
    built from the listed row it wrote that save away. The listed row is handed to `upgrade_split` after the save."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        src = await fee_source(old, await base(old, "Wire fees"))
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    with acting_as(DEV_TEAM):
        [listed] = await service.store.sources(tenant, [src["id"]])
    with isolation.scope(tenant, str(listed.team_id)):
        await service.store.update_source(tenant, src["id"], {"config": {**(listed.config or {}), "cursor": "page-7"}})
        await service.upgrade_split(Who(tenant, "knowledge schedule", str(listed.team_id)), listed, rebuild=False)
    with acting_as(DEV_TEAM):
        [after] = await service.store.sources(tenant, [src["id"]])
    assert after.config is not None and "tableRowsMoved" in after.config, after.config
    assert after.config.get("cursor") == "page-7", after.config


@pytest.mark.parametrize("path", ["deploy/fly/fly.toml", "deploy/fly/staging/kb.toml", "deploy/fly/staging/apps.py"])
def test_a_fresh_deploy_reads_the_switch_off(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Row pieces reach a deploy only once the table eval shows they score no lower, so each deploy file names the
    switch off and kb-service reads it so. The value is read from the file as the process would receive it."""
    text = (Path(__file__).resolve().parents[3] / path).read_text()
    [value] = re.findall(rf'{SWITCH}"?\s*[=:]\s*"([^"]*)"', text)
    monkeypatch.setenv(SWITCH, value)
    assert Settings().kb_table_rows_default is False, (path, value)


def test_an_install_with_no_deploy_file_reads_the_switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The code default is off as the deploy files are, so a stack started without them (a local one, a new install)
    keeps the old split too: a new source made there gets rows only where the variable says true."""
    monkeypatch.delenv(SWITCH)
    assert Settings().kb_table_rows_default is False


async def test_a_change_of_the_ocr_mode_starts_no_rebuild_from_the_schedule(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item read under another OCR mode is stale by the rule that shows Re-index needed, so the pass started a run
    for it: one OPS_KB_OCR change re-read every file of every tenant. It stays for a save or a sync, as it was."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    async with kb_client(engine, tenant, files=intake) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        await _read_under_other_ocr(engine, tenant, src["id"])
        service = beat_service(engine, tenant, intake)
        for _ in range(2):
            await one_pass(service, monkeypatch)
            await settled(service)
        runs = await settings_runs(client, src["id"])
        shown = data(await client.get(f"/v1/sources/{src['id']}"))
    assert runs == [] and shown["reindexNeeded"] is True, (runs, shown["reindexNeeded"])


async def test_a_base_made_while_the_switch_is_off_shows_the_old_steps_as_its_source_defaults(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base's source defaults were fixed text with table rows in it, so the base page and Add source showed rows
    while the kill switch gave every new source the old steps."""
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant) as client:
        kb_id = await base(client, "Wire fees")
        shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert shown["sourceDefaults"]["strategies"] == LEGACY, shown["sourceDefaults"]


async def test_a_source_the_schedule_moved_carries_its_mark_and_a_second_pass_starts_no_run(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The moved-once guarantee on stored state alone, with no search, so it also runs on SQL Server: the mark is in the
    source's config and the pass after it finds nothing to rebuild."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        src = await fee_source(old, await base(old, "Wire fees"))
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    for _ in range(2):
        await one_pass(service, monkeypatch)
        await settled(service)
    with acting_as(DEV_TEAM):
        [row] = await KnowledgeStore(engine).sources(tenant, [src["id"]])
    async with kb_client(engine, tenant, files=intake) as client:
        runs = await settings_runs(client, src["id"])
        steps = await steps_of(client, src["id"])
    assert row.config is not None and "tableRowsMoved" in row.config, row.config
    assert (steps, len(runs)) == ([*WITH_ROWS, "card"], 1), (steps, runs)


def shape(chunks: list[ChunkRow]) -> list[tuple[int, str, int | None, str, dict[str, JsonValue] | None]]:
    return [(c.position, c.section, c.page, c.text, c.metadata) for c in chunks]


async def test_the_pieces_a_rebuild_writes_are_those_a_new_source_writes(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source moved to table rows is split again from its stored reading, and a new one from the file read: if the two
    paths differed in a piece's text, section, kind or order, a base would answer differently for the same document
    depending on when its source was made."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    store = KnowledgeStore(engine)
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake) as old:
        moved = await fee_source(old, await base(old, "Wire fees"))
    monkeypatch.setenv(SWITCH, "true")
    service = beat_service(engine, tenant, intake)
    await one_pass(service, monkeypatch)
    await settled(service)
    async with kb_client(engine, tenant, files=intake) as client:
        fresh = await fee_source(client, await base(client, "Wire fees again"))
        assert await steps_of(client, moved["id"]) == await steps_of(client, fresh["id"])
        ids = [data(await client.get(f"/v1/sources/{s['id']}/items"))["data"][0]["id"] for s in (moved, fresh)]
    with acting_as(DEV_TEAM):
        upgraded, new = [shape(await store.chunks(tenant, item_id)) for item_id in ids]
    assert not any("fee 21 dollars" in c[3] and "fee 51 dollars" in c[3] for c in new), "a row is a piece of its own"
    assert upgraded == new, (upgraded, new)


@pytest.mark.postgresql_only("asks the keyword and meaning lanes, which SQL Server does not have")
async def test_a_question_asked_while_a_moved_source_waits_for_its_vectors_is_answered_by_the_row(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild withdraws the table's piece and writes its rows, and the rows are embedded after that. In
    between the rows have no meaning vector, so the keyword lane has to answer, and never with the withdrawn piece;
    afterwards every unit of the base is embedded."""
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        has_vectors = await PgVectorStore(engine).ready()
    if not has_vectors:
        if os.environ.get("CI"):
            pytest.fail("The test database has no kb_unit_vectors: its PostgreSQL lacks pgvector.")
        pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    embedder = ConceptEmbedder()
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant, files=intake, embedder=embedder) as old:
        kb_id = await base(old, "Wire fees")
        src = await fee_source(old, kb_id)
    monkeypatch.setenv(SWITCH, "true")
    gate = asyncio.Event()
    embed_now = KnowledgeService.embed_now

    async def held_embed(self: KnowledgeService, tenant_id: str) -> int:
        if tenant_id == tenant:
            await gate.wait()
        return await embed_now(self, tenant_id)

    monkeypatch.setattr(KnowledgeService, "embed_now", held_embed)
    service = beat_service(engine, tenant, intake, embedder=embedder)
    await one_pass(service, monkeypatch)
    try:
        async with kb_client(engine, tenant, files=intake, embedder=embedder) as client:
            working = asyncio.create_task(settled(service))
            for _ in range(500):
                runs = await settings_runs(client, src["id"])
                if runs and runs[0]["counts"].get("rebuilt"):
                    break  # the rows are written and their embedding is held
                await asyncio.sleep(0.02)
            else:
                raise AssertionError("the rebuild never reached its embedding")
            body = {"kbIds": [kb_id], "question": ASK}
            found = data(await client.post("/v1/knowledge-bases/search", json=body))
            waiting = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["embedding"]
            gate.set()
            await working
            done = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["embedding"]
    finally:
        # A failed check above must not leave the held rebuild holding the source's lease.
        gate.set()
    assert "keyword" in found["lanes"]["ran"], found["lanes"]
    shown = [p["text"] for p in found["passages"]]
    assert any("fee 51 dollars" in t for t in shown), shown
    assert not any("fee 21 dollars" in t and "fee 51 dollars" in t for t in shown), "the withdrawn table piece answered"
    assert waiting["embedded"] < waiting["units"], waiting
    assert done["embedded"] == done["units"] > 0, done


async def test_table_rows_a_person_turns_on_for_a_base_read_back_on_while_the_switch_is_off(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An install with the switch off still shows Table rows on a base's settings. The person who turns it on and
    saves reads it back on, and the base's next source splits tables by row."""
    monkeypatch.setenv(SWITCH, "false")
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    async with kb_client(engine, tenant, files=intake) as client:
        kb_id = await base(client, "Fee schedules")
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"strategies": WITH_ROWS}}))
        shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sourceDefaults"]["strategies"]
        body = {"type": "push", "name": "Fee sheets", "kbIds": [kb_id]}
        src = data(await client.post("/v1/sources", json=body), 201)
    seen = (shown, "table_rows" in src["ingest"]["strategies"])
    assert seen == (WITH_ROWS, True), f"the base's steps read back, and whether its new source splits by row: {seen}"


async def test_a_base_that_holds_rows_only_as_the_default_follows_the_switch_when_it_goes_off(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A base made while rows are the default saves them with the rest of its settings. Nobody chose them, so with the
    switch off it reads the old steps and its new source gets them, while a base a person then turns on keeps rows."""
    async with kb_client(engine, tenant) as client:
        kb_id = await base(client, "Fee schedules")
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant) as client:
        shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sourceDefaults"]["strategies"]
        src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fee sheets", "kbIds": [kb_id]}), 201)
        assert (shown, "table_rows" in src["ingest"]["strategies"]) == (LEGACY, False), (shown, src["ingest"])
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"strategies": WITH_ROWS}}))
        assert data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sourceDefaults"]["strategies"] == WITH_ROWS


async def test_table_rows_a_person_turned_on_stay_on_when_another_setting_of_the_base_is_saved(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save that names no steps keeps what the base had: with the switch off, a save of the passage size alone
    must not drop the record that a person turned Table rows on, or the base reads back off."""
    monkeypatch.setenv(SWITCH, "false")
    async with kb_client(engine, tenant) as client:
        kb_id = await base(client, "Fee schedules")
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"strategies": WITH_ROWS}}))
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"sourceDefaults": {"size": 500}}))
        shown = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["sourceDefaults"]
    assert (shown["strategies"], shown["size"]) == (WITH_ROWS, 500), shown


def _split(tenant: str, item_id: str, texts: list[str]) -> list[PieceWrite]:
    """A new split of an item: one piece per text, each searched as its own text."""
    pieces: list[PieceWrite] = []
    for position, text in enumerate(texts):
        piece_id = f"chk_{uuid4().hex[:16]}"
        pieces.append(
            {
                "tenant_id": tenant, "id": piece_id, "item_id": item_id, "version": 1, "position": position,
                "title": "Wire fees", "section": "Fees", "page": None, "page_end": None,
                "tokens": 4, "text": text, "metadata": None,
                "units": [
                    {
                        "tenant_id": tenant, "id": f"unt_{uuid4().hex[:16]}", "chunk_id": piece_id,
                        "item_id": item_id, "kind": "self", "position": 0, "heading": "Wire fees", "text": text,
                    }
                ],
            }
        )  # fmt: skip
    return pieces


async def _rebuild(store: KnowledgeStore, tenant: str, source_id: str, item_id: str, texts: list[str]) -> None:
    """A rebuild of a document's first version into one piece per text."""
    pieces = _split(tenant, item_id, texts)
    await store.reindex(tenant, item_id, {"chunk_count": len(texts)}, pieces, source_id=source_id, version=1)


# Pieces a rebuild withdraws in the tests of writes that run side by side.
DROPPED = 40


async def test_two_documents_of_a_base_rebuilt_at_once_both_finish_with_their_own_pieces(
    engine: AsyncEngine, tenant: str
) -> None:
    """Two rebuilds run side by side. Each keeps one piece and replaces the rest, and each is held once it has written
    its kept piece until the other has too, so both withdraw their old pieces while the other's rows are locked. SQL
    Server reads a few ids by their keys and more of them by a scan, so each drops enough to show that."""
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant) as client:
        kb_id = await base(client, "Wire fees")
        sources = [await fee_source(client, kb_id, f"Fee pages {n}") for n in range(2)]
        items = [data(await client.get(f"/v1/sources/{s['id']}/items"))["data"][0]["id"] for s in sources]
    with acting_as(DEV_TEAM):
        for n, item_id in enumerate(items):
            first = [f"document {n} keeps this", *(f"document {n} drops piece {k}" for k in range(DROPPED))]
            await _rebuild(store, tenant, sources[n]["id"], item_id, first)

    arrived = 0
    both = asyncio.Event()

    def hold(_c: object, _cursor: object, statement: str, *_: object) -> None:
        nonlocal arrived
        if not re.match(r"UPDATE kb_chunks\b.*SET withdrawn_at", statement, re.DOTALL):
            return
        arrived += 1
        if arrived == 2:
            both.set()
        # The limit is reached only when the store lets one rebuild write at a time, so the other cannot arrive.
        with contextlib.suppress(TimeoutError):
            await_only(asyncio.wait_for(both.wait(), timeout=5))

    wanted = [[f"document {n} keeps this", f"document {n} gains this"] for n in range(2)]
    event.listen(engine.sync_engine, "before_cursor_execute", hold)
    try:
        with acting_as(DEV_TEAM):
            done = await asyncio.gather(
                *(
                    _rebuild(store, tenant, source["id"], item_id, texts_)
                    for source, item_id, texts_ in zip(sources, items, wanted, strict=True)
                ),
                return_exceptions=True,
            )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", hold)
    assert arrived >= 2, "both rebuilds withdrew their old pieces"
    assert [str(e) for e in done if e is not None] == []
    with acting_as(DEV_TEAM):
        live = [[c.text for c in await store.chunks(tenant, item_id)] for item_id in items]
    assert live == wanted


async def test_a_document_rebuilt_and_deleted_at_once_ends_deleted(engine: AsyncEngine, tenant: str) -> None:
    """A rebuild is held where it withdraws its old pieces while its document is deleted. A delete that takes the
    pieces before the document's row holds what the rebuild needs and waits for what the rebuild holds."""
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        item_id = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
    with acting_as(DEV_TEAM):
        first = [f"drops piece {k}" for k in range(DROPPED)]
        await _rebuild(store, tenant, src["id"], item_id, first)

    rebuilding, deleting = asyncio.Event(), asyncio.Event()

    def hold(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.startswith("DELETE FROM kb_items "):
            deleting.set()
        if re.match(r"UPDATE kb_chunks\b.*SET withdrawn_at", statement, re.DOTALL):
            rebuilding.set()
            # The limit is reached when the delete waits for the rebuild before it takes anything.
            with contextlib.suppress(TimeoutError):
                await_only(asyncio.wait_for(deleting.wait(), timeout=5))

    async def delete() -> int:
        await asyncio.wait_for(rebuilding.wait(), timeout=60)
        return await store.remove_items(tenant, [item_id])

    event.listen(engine.sync_engine, "before_cursor_execute", hold)
    try:
        with acting_as(DEV_TEAM):
            done = await asyncio.gather(
                _rebuild(store, tenant, src["id"], item_id, ["gains this"]),
                delete(),
                return_exceptions=True,
            )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", hold)
    assert [str(e) for e in done if isinstance(e, BaseException)] == []
    assert done[1] == 1
    with acting_as(DEV_TEAM):
        assert await store.chunks(tenant, item_id) == []


async def test_a_rebuild_sends_its_withdrawals_to_sql_server_together(engine: AsyncEngine, tenant: str) -> None:
    """One statement per piece sent one at a time is one round trip per piece, and the document stays locked for all of
    them."""
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        item_id = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
    with acting_as(DEV_TEAM):
        first = [f"drops piece {k}" for k in range(DROPPED)]
        await _rebuild(store, tenant, src["id"], item_id, first)

    sent: list[tuple[bool, bool]] = []

    def seen(_c: object, cursor: object, statement: str, _p: object, _x: object, many: bool) -> None:
        if re.match(r"UPDATE kb_chunks\b.*SET withdrawn_at", statement, re.DOTALL):
            sent.append((many, bool(getattr(cursor, "fast_executemany", False))))

    event.listen(engine.sync_engine, "after_cursor_execute", seen)
    try:
        with acting_as(DEV_TEAM):
            await _rebuild(store, tenant, src["id"], item_id, ["gains this"])
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", seen)
    assert sent == [(True, engine.dialect.name == "mssql")]


async def test_a_change_of_collection_while_a_document_is_rebuilt_waits_for_it_and_both_finish(
    engine: AsyncEngine, tenant: str
) -> None:
    """A change of a source's collection rewrites the passages of its documents. It takes each document's row before
    its passages, as a rebuild does; taking passages first, the two hold one passage each and wait for the other."""
    store = KnowledgeStore(engine)
    keeps = [f"keeps {k}" for k in range(DROPPED)]
    async with kb_client(engine, tenant) as client:
        kb_id = await base(client, "Wire fees")
        source = (await fee_source(client, kb_id))["id"]
        item = data(await client.get(f"/v1/sources/{source}/items"))["data"][0]["id"]
        with acting_as(DEV_TEAM):
            await _rebuild(store, tenant, source, item, [*keeps, *(f"drops {k}" for k in range(DROPPED))])
        moving, started = asyncio.Event(), asyncio.Event()
        moved = 0

        def hold(_c: object, _cur: object, statement: str, *_: object) -> None:
            if re.match(r"UPDATE kb_chunks\b", statement) and "metadata" in statement and "section" not in statement:
                moving.set()

        def after(_c: object, _cur: object, statement: str, *_: object) -> None:
            nonlocal moved
            if re.match(r"UPDATE kb_chunks\b", statement) and "section" in statement:
                moved += 1
                if moved == 1:
                    started.set()
                    # The rebuild holds one kept passage; the change starts and takes what it can.
                    with contextlib.suppress(TimeoutError):
                        await_only(asyncio.wait_for(moving.wait(), timeout=5))
                    await_only(asyncio.sleep(0.5))

        async def rebuild() -> None:
            with acting_as(DEV_TEAM):
                await _rebuild(store, tenant, source, item, list(reversed(keeps)))

        async def change() -> int:
            await started.wait()
            return (await client.patch(f"/v1/sources/{source}", json={"collection": "Lending"})).status_code

        event.listen(engine.sync_engine, "before_cursor_execute", hold)
        event.listen(engine.sync_engine, "after_cursor_execute", after)
        try:
            done = await asyncio.gather(rebuild(), change(), return_exceptions=True)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", hold)
            event.remove(engine.sync_engine, "after_cursor_execute", after)
    assert done == [None, 200], done


async def test_a_sensitivity_change_whose_passages_could_not_be_written_is_not_half_saved(
    engine: AsyncEngine, tenant: str
) -> None:
    """A source and its passages each hold the sensitivity a condition reads. When writing the passages fails, the
    source keeps the old value with them, and saving again changes both."""
    failing = True

    def fail(_c: object, _cur: object, statement: str, *_: object) -> None:
        if failing and re.match(r"UPDATE kb_chunks\b", statement) and "metadata" in statement:
            raise RuntimeError("the passages could not be written")

    async with kb_client(engine, tenant) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
        change = {"sensitivity": "confidential"}

        async def held() -> tuple[str, set[str]]:
            with acting_as(DEV_TEAM):
                pieces = await KnowledgeStore(engine).chunks(tenant, item)
            shown = str(data(await client.get(f"/v1/sources/{src['id']}"))["sensitivity"])
            return shown, {str((p.metadata or {}).get("sensitivity")) for p in pieces}

        before = await held()
        event.listen(engine.sync_engine, "before_cursor_execute", fail)
        try:
            with contextlib.suppress(RuntimeError):
                assert (await client.patch(f"/v1/sources/{src['id']}", json=change)).status_code == 500
            failed = await held()
            failing = False
            assert (await client.patch(f"/v1/sources/{src['id']}", json=change)).status_code == 200
            again = await held()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", fail)
    assert (failed, again) == (before, ("confidential", {"confidential"})), before


async def test_withdrawals_and_deletes_take_their_row_locks_in_key_order(engine: AsyncEngine, tenant: str) -> None:
    """Two writers that take the same rows in one order wait in turn. A rebuild reads the pieces it withdraws in
    whatever order the database gives, and a delete is handed its documents in any order."""
    store = KnowledgeStore(engine)
    async with kb_client(engine, tenant) as client:
        src = await fee_source(client, await base(client, "Wire fees"))
        item_id = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]
    with acting_as(DEV_TEAM):
        first = [f"drops piece {k}" for k in range(DROPPED)]
        await _rebuild(store, tenant, src["id"], item_id, first)

    ran: dict[str, list[str]] = {}
    together: dict[str, bool] = {}

    def seen(_c: object, cursor: object, statement: str, parameters: Any, _x: object, many: bool) -> None:
        found = re.match(r"UPDATE (kb_chunks|kb_items)\b.*SET (withdrawn_at|title)", statement, re.DOTALL)
        if found and many:
            # Positional on both drivers: one sequence of values for each set.
            ran[found[1]] = [next(str(v) for v in each if str(v).startswith(("chk_", "item_"))) for each in parameters]
            together[found[1]] = bool(getattr(cursor, "fast_executemany", False))

    handed = ["item_c", "item_a", "item_d", "item_b"]
    # After the run, when the cursor shows how the driver sent it.
    event.listen(engine.sync_engine, "after_cursor_execute", seen)
    try:
        with acting_as(DEV_TEAM):
            await _rebuild(store, tenant, src["id"], item_id, ["gains this"])
            await store.remove_items(tenant, handed)
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", seen)
    assert together == dict.fromkeys(("kb_chunks", "kb_items"), engine.dialect.name == "mssql")
    assert len(ran["kb_chunks"]) == DROPPED
    assert ran == {"kb_chunks": sorted(ran["kb_chunks"]), "kb_items": sorted(handed)}
