"""A settings change rebuilds in the background, by failure mode: a save that waits for the rebuild, a rebuild that
reads files again when only splitting changed, a rebuild that cannot be stopped, a sync running beside it, and a
cancel of a run that is not running."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.service import KnowledgeService
from ops_kb.store import KnowledgeStore
from ops_service_kit.errors import NotFound
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import Serving, kb_client, sync_run
from .pdfs import HARDSHIP, RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_sync import file_source, upload


class HeldReadings(LocalReadings):
    """Answers each reading only once `release` is set, so a test can act while a rebuild is mid-way."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.release = asyncio.Event()
        self.release.set()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        del pictures
        await self.release.wait()
        return await super().reading(tenant, team, file_id, ocr=ocr)


async def finished(client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    for _ in range(200):
        run = data(await client.get(f"/v1/sync-runs/{run_id}"))
        if run["status"] not in ("queued", "running"):
            return run
        await asyncio.sleep(0.02)
    raise AssertionError("the rebuild never finished")


def held(engine: AsyncEngine, tenant: str) -> tuple[httpx.AsyncClient, HeldReadings]:
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    readings = HeldReadings(intake)
    return kb_client(engine, tenant, files=intake, readings=readings), readings


async def two_files(client: httpx.AsyncClient) -> dict[str, Any]:
    src = await file_source(client)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "rates.pdf", RATES)
    await sync_run(client, src["id"])
    return src


async def test_a_split_change_rebuilds_in_the_background_from_stored_readings(engine: AsyncEngine, tenant: str) -> None:
    client, readings = held(engine, tenant)
    async with client:
        src = await two_files(client)
        reads = len(readings.reads)
        saved = data(
            await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["fixed"], "size": 150}})
        )
        assert saved["rebuild"] is not None and saved["rebuild"]["trigger"] == "settings", saved["rebuild"]
        run = await finished(client, saved["rebuild"]["id"])
        assert (run["status"], run["counts"]["rebuilt"], run["counts"]["total"]) == ("success", 2, 2), run
        assert run["finishedAt"]
        assert len(readings.reads) == reads, "a split change reads no file again"
        assert data(await client.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False
        items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        assert {i["version"] for i in items} == {"v1"}, "a rebuild keeps each item's version"
        unchanged = data(await client.patch(f"/v1/sources/{src['id']}", json={"name": "Renamed"}))
        assert unchanged["rebuild"] is None


async def test_a_running_rebuild_holds_off_a_sync_and_stops_when_cancelled(engine: AsyncEngine, tenant: str) -> None:
    client, readings = held(engine, tenant)
    async with client:
        src = await two_files(client)
        readings.release.clear()
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
        run_id = saved["rebuild"]["id"]
        opened = data(await client.get(f"/v1/sources/{src['id']}"))
        assert opened["rebuild"] and opened["rebuild"]["id"] == run_id, (
            "the source's page does not say it is being rebuilt"
        )
        listed = data(await client.get("/v1/sources"))["data"]
        assert next(s for s in listed if s["id"] == src["id"])["running"] is True
        assert data(await client.post(f"/v1/sync-runs/{run_id}/cancel"))["cancelledBy"]
        readings.release.set()
        run = await finished(client, run_id)
        assert run["status"] == "cancelled" and run["counts"]["checked"] < run["counts"]["total"], run
        again = await client.post(f"/v1/sync-runs/{run_id}/cancel")
        assert again.status_code == 409 and again.json()["error"]["code"] == "run_not_running", again.text
        assert data(await client.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is True
        assert (await sync_run(client, src["id"]))["status"] == "success", "the lease is released"


async def test_settings_saved_during_a_rebuild_are_rebuilt_when_it_ends(engine: AsyncEngine, tenant: str) -> None:
    """A second save before the first rebuild has ended is rebuilt too; otherwise its items would wait for the next sync
    under the old settings (an AI step approved just after a save would write nothing)."""
    client, readings = held(engine, tenant)
    async with client:
        src = await two_files(client)
        readings.release.clear()
        first = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))["rebuild"]
        later = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 500}}))
        readings.release.set()
        for run_id in (first["id"], later["rebuild"]["id"]):
            assert (await finished(client, run_id))["status"] == "success"
        assert data(await client.get(f"/v1/sources/{src['id']}"))["reindexNeeded"] is False


async def test_a_rebuild_longer_than_its_lease_never_overlaps_a_sync_and_is_not_ended_as_stale(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lease was taken once for 15 minutes and never renewed: a 20-minute rebuild lost it, a sync ran beside it,
    the stale sweep ended it as stopped, and its release then cleared the lease the sync held. A rebuild seen finished
    must also have freed its source: the work after it (embedding the new pieces) is slowed here to show any gap."""
    # The lease is renewed every third of it, so a renewal may come two thirds of it late before the lease lapses:
    # a second here. At 0.3 s that was 0.2 s, less than a busy machine holds one database write back.
    lease = timedelta(seconds=1.5)
    monkeypatch.setattr("ops_kb.service.LEASE", lease)
    embed_now = KnowledgeService.embed_now

    async def slow_embed(self: KnowledgeService, tenant: str) -> int:
        await asyncio.sleep(0.5)
        return await embed_now(self, tenant)

    monkeypatch.setattr(KnowledgeService, "embed_now", slow_embed)
    client, readings = held(engine, tenant)
    store = KnowledgeStore(engine)
    async with client:
        src = await two_files(client)
        readings.release.clear()
        rebuild = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))["rebuild"]
        try:
            for _ in range(3):
                # Longer in all than one lease, so a lease never renewed has lapsed by the last round, and each round
                # longer than the time between two renewals: the running rebuild keeps renewing its own.
                await asyncio.sleep(lease.total_seconds() * 0.4)
                with isolation.tenant_wide("test: the stale-run sweep", tenant_id=tenant):
                    assert await store.end_stale_runs(tenant, reason="stopped") == 0
        finally:
            readings.release.set()
        run = await finished(client, rebuild["id"])
        assert run["status"] == "success", run
        assert (await sync_run(client, src["id"]))["status"] == "success"


async def test_a_lease_is_released_only_by_its_holder(engine: AsyncEngine, tenant: str) -> None:
    client, _ = held(engine, tenant)
    store = KnowledgeStore(engine)
    async with client:
        src = await two_files(client)
    with isolation.tenant_wide("test: two holders of one lease", tenant_id=tenant):
        assert await store.claim(tenant, src["id"], owner="lease_a", seconds=0.01)
        await asyncio.sleep(0.05)
        assert await store.claim(tenant, src["id"], owner="lease_b", seconds=60), "a lapsed lease is taken over"
        await store.release(tenant, src["id"], owner="lease_a")
        assert not await store.claim(tenant, src["id"], owner="lease_c", seconds=60), "a's release left b's lease"
        assert not await store.renew(tenant, src["id"], owner="lease_a", seconds=60)


async def test_turning_on_repeated_line_removal_drops_them_without_another_sync(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The rebuild a settings save starts drops the lines the last sync counted as repeated; a sync made while the
    setting was off counted none, so the line every page shares stays in every passage until the next sync."""
    # Imported here: that module imports `finished` from this one.
    from .test_web_source import SITE, WebPlugin, html  # noqa: PLC0415

    line = "Call the depot desk on 0800 111 222"
    web = WebPlugin()
    web.pages = {
        f"{SITE}/depots/{n}": html(f"Depot {n}", f"Depot {n} opens at {n + 5} in the morning for buses.</p><p>{line}")
        for n in range(3)
    }
    files = KnowledgeFiles(tmp_path)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=web,  # type: ignore[arg-type]
                        readings=LocalReadings(files))  # fmt: skip

    async def settled(client: httpx.AsyncClient, source_id: str, saved: dict[str, Any]) -> None:
        if saved["rebuild"] is not None:
            await finished(client, saved["rebuild"]["id"])
        for run in data(await client.get(f"/v1/sources/{source_id}/runs"))["data"]:
            await finished(client, run["id"])

    async def passages(client: httpx.AsyncClient, source_id: str) -> list[str]:
        items = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
        details = [data(await client.get(f"/v1/items/{i['id']}"))["detail"] for i in items]
        return [c["text"] for d in details for c in d["chunks"]]

    async with Serving(app, base_url="http://kb") as client:
        config = {"plugin": "opsai.web", "source": "site", "values": {"start": [f"{SITE}/"]}}
        src = data(
            await client.post("/v1/sources", json={"type": "tool", "name": "Depot pages", "config": config}), 201
        )
        off = data(await client.patch(f"/v1/sources/{src['id']}", json={"cleaning": {"siteRepeats": False}}))
        await settled(client, src["id"], off)
        assert data(await client.post(f"/v1/sources/{src['id']}/sync"))["counts"]["upserted"] == 3
        before = await passages(client, src["id"])
        assert sum(line in text for text in before) == 3, before
        on = data(await client.patch(f"/v1/sources/{src['id']}", json={"cleaning": {"siteRepeats": True}}))
        await settled(client, src["id"], on)
        after = await passages(client, src["id"])
        assert any("opens at" in text for text in after), after
        assert not any(line in text for text in after), after


async def test_an_error_after_the_last_document_names_no_document(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild that split every document and then could not mark the base refreshed: the run fails in its finish
    phase, and blames none of the documents."""

    async def refuses(self: KnowledgeStore, tenant_id: str, kb_ids: list[str]) -> None:
        raise NotFound("The knowledge base is gone.")

    client, _ = held(engine, tenant)
    async with client:
        src = await two_files(client)
        monkeypatch.setattr(KnowledgeStore, "refreshed", refuses)
        saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
        run = await finished(client, saved["rebuild"]["id"])
    seen = (run["status"], run["counts"]["rebuilt"], [(e["phase"], e.get("itemId")) for e in run["errors"]])
    assert seen == ("failed", 2, [("finish", None)]), run
