"""The Files changed trigger's collector, by failure mode: a watched folder's new file that starts no run; a removed or
too-large file that starts one; a check read twice that writes its files twice; a group that starts before its Ready
when passes, or is never listed while it waits; a folder that cannot be read and shows nowhere. Real routes and
stores on the app's own database; Files is faked at its client (the watch's events) and the collector and the batch
tick are called directly."""

from __future__ import annotations

import asyncio
from typing import Any

from httpx import AsyncClient

from ops_agents.api.batches import start_pending
from ops_agents.api.files_trigger import FilesTriggers, collect_forever
from ops_agents.store.tenancy import tenant_scope
from ops_files_client import WatchEvent
from ops_store.testing import loop_reports_failure
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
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
    watch.add("new", "Oct/a.pdf", file_id="file_a")
    watch.add("changed", "Oct/b.pdf", file_id="file_b", version=2)
    watch.add("removed", "Oct/c.pdf", file_id="file_c")
    watch.add("failed", "Oct/big.pdf", version=None, code="too_large", reason="Larger than 25 MB")
    watch.add("renamed", "Oct/b-final.pdf", file_id="file_b", version=2)
    triggers = FilesTriggers(db(c), watch)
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
    watch.add("new", "In/Batch001/a.pdf", file_id="file_a")
    watch.add("new", "In/Batch001/b.pdf", file_id="file_b")
    watch.add("new", "In/Batch002/c.pdf", file_id="file_c")
    triggers = FilesTriggers(db(c), watch)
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
