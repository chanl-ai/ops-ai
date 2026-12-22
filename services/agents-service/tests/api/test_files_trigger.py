"""The Files changed trigger's collector, by failure mode: a watched folder's new file that starts no run; a removed or
too-large file that starts one; a check read twice that writes its files twice; a group that starts before its Ready
when passes, or is never listed while it waits; a folder that cannot be read and shows nowhere. Real routes and
stores on the app's own database; Files is faked at its client (the watch's events) and the collector and the batch
tick are called directly."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api import files_trigger
from ops_agents.api.batches import start_pending
from ops_agents.api.files_trigger import FilesTriggers, collect_forever
from ops_agents.api.worker import serve
from ops_agents.store.background import background_heartbeats, heartbeats
from ops_agents.store.tenancy import tenant_scope
from ops_files_client import WatchEvent, WatchInfo
from ops_service_kit.settings import Settings
from ops_store.testing import loop_reports_failure
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.conftest import SEED
from tests.engine.test_lifecycle_rights import BUILDER, TENANT

WATCH = "wat_inv"


def flow(wid: str, **params: Any) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": wid,
        "name": "Read each invoice",
        "nodes": [
            {"id": "start", "type": "ops.trigger.files", "typeVersion": 1, "parameters": {"watch": WATCH, **params}},
            {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {}},
        ],
        "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
    }


class Watch:
    """The watch's events as files-service pages them: numbered, oldest first, after a number."""

    def __init__(self) -> None:
        self.events: list[WatchEvent] = []

    def add(self, kind: str, path: str, *, file_id: str | None = None, version: int | None = 1, **more: Any) -> None:
        n = len(self.events) + 1
        self.events.append(
            WatchEvent.model_validate(
                {
                    "number": n,
                    "kind": kind,
                    "path": path,
                    "file_id": file_id,
                    "version": version,
                    "at": "2026-12-02T09:00:00Z",
                    **more,
                }
            )
        )

    async def watch_events(
        self, tenant: str, team: str, watch_id: str, *, after: int, limit: int = 500
    ) -> tuple[list[WatchEvent], int | None]:
        assert (team, watch_id) == ("team_ops", WATCH)
        page = [e for e in self.events if e.number > after][:limit]
        more = page[-1].number if len(page) == limit else None
        return page, more

    async def watch(self, tenant: str, team: str, watch_id: str) -> WatchInfo:
        return WatchInfo(id=watch_id, name="Invoices", plugin="opsai.s3", checking=False, last_event=len(self.events))


async def live(c: AsyncClient, wid: str, **params: Any) -> None:
    made = await c.post("/v1/workflows/definitions", json={"definition": flow(wid, **params)}, headers=BUILDER)
    assert made.status_code == 201, made.text
    published = await c.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=BUILDER)
    assert published.status_code == 201, published.text


def db(c: AsyncClient) -> Any:
    return c._transport.app.state.runtime.db  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue, reportPrivateUsage, reportUnknownMemberType]


async def batches(c: AsyncClient, wid: str) -> list[dict[str, Any]]:
    r = await c.get(f"/v1/workflows/{wid}/batches", headers=BUILDER)
    assert r.status_code == 200, r.text
    return list(r.json()["data"]["data"])


async def test_a_new_file_starts_a_run_a_removed_one_does_not_and_a_check_is_read_once(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    wid = "invoice_intake"
    await live(c, wid)
    watch = Watch()
    triggers = FilesTriggers(db(c), watch)
    # The first pass takes its place at the watch's newest event.
    assert await triggers.collect_all() == 0
    watch.add("new", "Oct/a.pdf", file_id="file_a")
    watch.add("changed", "Oct/b.pdf", file_id="file_b", version=2)
    watch.add("removed", "Oct/c.pdf", file_id="file_c")
    watch.add("failed", "Oct/big.pdf", version=None, code="too_large", reason="Larger than 25 MB")
    watch.add("renamed", "Oct/b-final.pdf", file_id="file_b", version=2)
    assert await triggers.collect_all() == 4
    assert await triggers.collect_all() == 0
    with tenant_scope(TENANT):
        assert await start_pending(db(c)) == 2
    [check] = await batches(c, wid)
    page = (await c.get(f"/v1/batches/{check['id']}", headers=BUILDER)).json()["data"]
    assert (check["origin"], check["total"], page["removed"], page["failed"]) == ("check", 4, 1, 1), page
    started = sorted(r["input"]["fileId"] for r in page["rows"] if r["runId"])
    assert started == ["file_a", "file_b"], page["rows"]
    watch.add("new", "Oct/d.pdf", file_id="file_d")
    assert await triggers.collect_all() == 1
    assert [b["total"] for b in await batches(c, wid)] == [1, 4]


async def test_a_folder_that_cannot_be_read_shows_on_background(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    await live(c, "unreadable_intake")

    class Down(Watch):
        async def watch_events(
            self, tenant: str, team: str, watch_id: str, *, after: int, limit: int = 500
        ) -> tuple[list[WatchEvent], int | None]:
            raise ConnectionError("files-service is down")

    stop, running = asyncio.Event(), list[asyncio.Task[None]]()

    def trip() -> None:
        running.append(asyncio.create_task(collect_forever(db(c), Down(), stop, every_s=0.2)))

    try:
        await loop_reports_failure(c, "files_trigger", trip, within_s=10)
    finally:
        stop.set()
        await asyncio.gather(*running, return_exceptions=True)


async def test_a_group_waits_until_its_marker_then_starts_as_one_batch_named_by_it(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    wid = "claims_by_batch"
    await live(c, wid, groupBy="{batch}/*", readyWhen={"kind": "marker", "pattern": "_READY"})
    watch = Watch()
    triggers = FilesTriggers(db(c), watch)
    await triggers.collect_all()
    watch.add("new", "In/Batch001/a.pdf", file_id="file_a")
    watch.add("new", "In/Batch001/b.pdf", file_id="file_b")
    watch.add("new", "In/Batch002/c.pdf", file_id="file_c")
    await triggers.collect_all()
    waiting = (await c.get(f"/v1/workflows/{wid}/batches/waiting", headers=BUILDER)).json()["data"]["data"]
    assert sorted((g["name"], g["held"]) for g in waiting) == [("Batch001", 2), ("Batch002", 1)], waiting
    assert await batches(c, wid) == []
    watch.add("new", "In/Batch001/_READY", file_id="file_ready")
    await triggers.collect_all()
    [made] = await batches(c, wid)
    assert (made["groupName"], made["total"]) == ("Batch001", 2), made
    waiting = (await c.get(f"/v1/workflows/{wid}/batches/waiting", headers=BUILDER)).json()["data"]["data"]
    assert [g["name"] for g in waiting] == ["Batch002"], waiting


async def test_files_already_in_the_folder_when_it_goes_live_start_no_run(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    wid = "backlog_intake"
    watch = Watch()
    for n in range(3):
        watch.add("new", f"Old/{n}.pdf", file_id=f"file_old_{n}")
    await live(c, wid)
    triggers = FilesTriggers(db(c), watch)
    assert await triggers.collect_all() == 0
    watch.add("new", "New/a.pdf", file_id="file_new")
    assert await triggers.collect_all() == 1
    [made] = await batches(c, wid)
    page = (await c.get(f"/v1/batches/{made['id']}", headers=BUILDER)).json()["data"]
    assert [r["input"]["fileId"] for r in page["rows"]] == ["file_new"], page["rows"]


async def test_one_pass_reads_every_page_when_pages_add_no_row(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, _ = stack
    wid = "paged_groups"
    monkeypatch.setattr(files_trigger, "PAGE", 2)
    await live(c, wid, groupBy="{batch}/*", readyWhen={"kind": "marker", "pattern": "_READY"})
    watch = Watch()
    triggers = FilesTriggers(db(c), watch)
    await triggers.collect_all()
    for n in range(5):
        watch.add("new", f"In/B1/{n}.pdf", file_id=f"file_{n}")
    await triggers.collect_all()
    waiting = (await c.get(f"/v1/workflows/{wid}/batches/waiting", headers=BUILDER)).json()["data"]["data"]
    assert [(g["name"], g["held"]) for g in waiting] == [("B1", 5)], waiting


async def test_the_worker_starts_the_files_trigger_when_files_service_is_set(database_url: str) -> None:
    engine, stop = create_async_engine(database_url), asyncio.Event()
    # The test database is shared: a heartbeat another test's collector wrote would pass this without the worker.
    async with engine.begin() as c:
        await c.execute(sa.delete(background_heartbeats).where(background_heartbeats.c.process == "files_trigger"))
    settings = Settings(database_url=database_url, seed_dir=SEED, files_url="http://127.0.0.1:9")
    worker = asyncio.create_task(serve(settings, stop))
    try:
        for _ in range(100):
            if "files_trigger" in {b.process for b in await heartbeats(engine).read()}:
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError("the worker never wrote the files_trigger heartbeat")
    finally:
        stop.set()
        await asyncio.wait_for(worker, 30)
        await engine.dispose()
