"""Syncs and rebuilds run as leased jobs, by failure mode: work lost with its server, or shut out by the dead run's own
source lease; a clean stop that fails the run; a sync asked for mid-run lost; two servers queueing one source twice;
a worker that lost its lease still writing; a passing outage failing the run, or each try counting as a failed run; a
refusal retried; what is asked as a run starts lost with it; a crash leaving no reason; a lost job leaving its run
open; a job outside its team; the minute pass syncing inline; and a removed source leaving its jobs.

A server is the kb app with its lifespan running, which is what starts its job worker; a client without the lifespan
queues work and runs none."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from ops_identity import Auth
from ops_kb import jobs as kb_job_module
from ops_kb import service
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import end_stale_runs, run_due
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService
from ops_kb.store import KnowledgeStore, knowledge
from ops_kb.tool_sources import Answer
from ops_service_kit.settings import Settings
from ops_sources.contract import AT_ONCE
from ops_store import isolation
from ops_store.job_runner import JobRunner
from ops_store.jobs import Job, Jobs

from .conftest import intakes, read_waiting
from .pdfs import HARDSHIP, RATES, policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_schedule_health import WebPlugin
from .test_source_contract import Wiki, space
from .test_sync import file_source, upload
from .test_web_source import SITE, html

# Longer than a worker's poll (5 s) with room for a loaded machine.
WAIT_S = 40.0


class Gate(LocalReadings):
    """documents-service that holds every reading after the first `after`, once `shut`."""

    def __init__(self, intake: KnowledgeFiles) -> None:
        super().__init__(intake)
        self.opened, self.held, self.answered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.opened.set()
        self.after = 0
        self.seen = 0
        self.crash: Exception | None = None
        # Every reading asked for takes longer than the run that asked.
        self.slow = False

    def shut(self, *, after: int = 0) -> None:
        self.after, self.seen = after, 0
        self.opened.clear()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if self.crash is not None:
            raise self.crash
        if self.slow:
            self.pending[file_id] = 1
        self.seen += 1
        if not self.opened.is_set() and self.seen > self.after:
            self.held.set()
            await self.opened.wait()
            self.answered.set()
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


def _app(engine: AsyncEngine, tenant: str, files: KnowledgeFiles, readings: Gate, tools: WebPlugin | None) -> Any:
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    return create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=tools,  # type: ignore[arg-type]
                         readings=readings)  # fmt: skip


def _http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb", timeout=WAIT_S)


@asynccontextmanager
async def server(
    engine: AsyncEngine, tenant: str, files: KnowledgeFiles, readings: Gate, tools: WebPlugin | None = None
) -> AsyncGenerator[httpx.AsyncClient]:
    """A kb server with its worker running."""
    app = _app(engine, tenant, files, readings, tools)
    async with app.router.lifespan_context(app), _http(app) as client:
        intakes[client] = files
        try:
            yield client
        finally:
            readings.opened.set()


def a_while(engine: AsyncEngine) -> int:
    """Seconds that outlast a few short requests: those take longer than 3 s on a shared SQL Server."""
    return 10 if engine.dialect.name == "mssql" else 3


@asynccontextmanager
async def no_worker(
    engine: AsyncEngine, tenant: str, files: KnowledgeFiles, tools: WebPlugin | None = None
) -> AsyncGenerator[httpx.AsyncClient]:
    """The kb routes with no lifespan: what is asked for is queued and stays queued."""
    async with _http(_app(engine, tenant, files, Gate(files), tools)) as client:
        intakes[client] = files
        yield client


async def until(what: str, check: Callable[[], Coroutine[Any, Any, Any]], seconds: float = WAIT_S) -> Any:
    end = time.monotonic() + seconds
    got: Any = None
    while time.monotonic() < end:
        if got := await check():
            return got
        await asyncio.sleep(0.05)
    raise AssertionError(f"{what}: not seen in {seconds} s; last {got!r}")


async def run_of(client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    return data(await client.get(f"/v1/sync-runs/{run_id}"))


async def ended(client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    async def over() -> dict[str, Any] | None:
        run = await run_of(client, run_id)
        return run if run["status"] not in ("queued", "running") else None

    return await until(f"run {run_id} ends", over)


async def runs_of(client: httpx.AsyncClient, source_id: str) -> list[dict[str, Any]]:
    return data(await client.get(f"/v1/sources/{source_id}/runs"))["data"]


async def two_files(client: httpx.AsyncClient) -> str:
    """A file source holding two synced files, made on a server."""
    src = await file_source(client)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "rates.pdf", RATES)
    asked = await client.post(f"/v1/sources/{src['id']}/sync")
    assert asked.is_success, asked.text
    await ended(client, asked.json()["data"]["id"])
    return str(src["id"])


async def queued_rebuild(client: httpx.AsyncClient, source_id: str) -> dict[str, Any]:
    saved = data(await client.patch(f"/v1/sources/{source_id}", json={"ingest": {"size": 300}}))
    assert saved["rebuild"] is not None, saved
    return saved["rebuild"]


async def items_of(client: httpx.AsyncClient, source_id: str) -> list[tuple[str, str]]:
    held = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return sorted((i["id"], i["processedAt"]) for i in held)


def _files(client_dir: Path) -> KnowledgeFiles:
    return KnowledgeFiles(client_dir)


def store_client(engine: AsyncEngine, tenant: str, files: KnowledgeFiles) -> KnowledgeService:
    """The service as the minute pass holds it."""
    return KnowledgeService(KnowledgeStore(engine), files, HybridRetriever(engine), StaticAgents(),
                            readings=LocalReadings(files))  # fmt: skip


later: Any = knowledge  # what the store does not hold yet


async def jobs(engine: AsyncEngine, tenant: str) -> list[Any]:
    with isolation.tenant_wide("test: read a tenant's jobs", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            return list((await c.execute(sa.select(later.kb_jobs).where(later.kb_jobs.c.tenant_id == tenant))).all())


async def set_jobs(engine: AsyncEngine, tenant: str, **values: Any) -> None:
    """What time or a lost worker does to a job row."""
    with isolation.tenant_wide("test: age a tenant's jobs", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            await c.execute(sa.update(later.kb_jobs).where(later.kb_jobs.c.tenant_id == tenant).values(**values))


async def goes_quiet(engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server that runs the tenant's job stops answering and its lease on the job has run out. It looks for no work
    and renews nothing: a server still polling takes its own lapsed job back before a second one has started."""
    [owner] = {j.claimed_by for j in await jobs(engine, tenant) if j.status == "claimed"}
    claim, renew = Jobs.claim, Jobs.renew

    async def claim_of_others(self: Jobs, *args: Any, **kwargs: Any) -> Job | None:
        return None if self.owner == owner else await claim(self, *args, **kwargs)

    async def renew_of_others(self: Jobs, job: Job) -> bool:
        return True if self.owner == owner else await renew(self, job)

    monkeypatch.setattr(Jobs, "claim", claim_of_others)
    monkeypatch.setattr(Jobs, "renew", renew_of_others)
    await set_jobs(engine, tenant, lease_expires_at=0.0)


async def test_a_rebuild_whose_server_went_quiet_is_taken_over_and_finished_at_once(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _files(tmp_path)
    quiet = Gate(files)
    async with server(engine, tenant, files, quiet) as a:
        src = await two_files(a)
        quiet.shut(after=1)
        run_id = (await queued_rebuild(a, src))["id"]
        await asyncio.wait_for(quiet.held.wait(), WAIT_S)
        await goes_quiet(engine, tenant, monkeypatch)
        # The source lease of the quiet server is still live: the job takes it back, well inside its two minutes.
        async with server(engine, tenant, files, Gate(files)) as b:
            run = await ended(b, run_id)
            assert (run["status"], run["counts"]["rebuilt"], run["counts"]["total"]) == ("success", 2, 2), run
            assert [r["id"] for r in await runs_of(b, src) if r["trigger"] == "settings"] == [run_id]


async def test_a_server_that_lost_its_job_writes_nothing_when_it_wakes(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _files(tmp_path)
    quiet = Gate(files)
    async with server(engine, tenant, files, quiet) as a:
        src = await two_files(a)
        quiet.shut(after=1)
        run_id = (await queued_rebuild(a, src))["id"]
        await asyncio.wait_for(quiet.held.wait(), WAIT_S)
        await goes_quiet(engine, tenant, monkeypatch)
        async with server(engine, tenant, files, Gate(files)) as b:
            run = await ended(b, run_id)
            items = await items_of(b, src)
            quiet.opened.set()
            await asyncio.wait_for(quiet.answered.wait(), WAIT_S)
            # The woken worker has its reading; it gets a second to write what it must not.
            await asyncio.sleep(1)
            assert await items_of(b, src) == items, "the worker that lost the job wrote an item"
            assert await run_of(b, run_id) == run, "the worker that lost the job wrote the run"


async def test_a_clean_stop_gives_the_job_back_and_the_next_server_finishes_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_STOP_WAIT_S", "1")
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as a:
        src = await two_files(a)
        gate.shut(after=1)
        run_id = (await queued_rebuild(a, src))["id"]
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        app = _app(engine, tenant, files, Gate(files), None)
    async with _http(app) as reader:
        stopped = await run_of(reader, run_id)
        assert stopped["status"] in ("queued", "running"), stopped
        [job] = [j for j in await jobs(engine, tenant) if j.key == run_id]
        assert (job.status, job.attempts) == ("queued", 0), "the try was not returned"
    async with server(engine, tenant, files, Gate(files)) as b:
        run = await ended(b, run_id)
        assert (run["status"], run["counts"]["rebuilt"]) == ("success", 2), run
    # A file sync stopped part way: the try that finishes it counts what the earlier one indexed.
    held = Gate(files)
    async with server(engine, tenant, files, held) as c:
        for name, text in (("fees.pdf", "A wire costs 25 dollars."), ("cards.pdf", "A card withdraws 500 a day.")):
            await upload(c, src, name, policy_pdf(name, [("Terms", text)]))
        held.shut(after=1)
        asked = await c.post(f"/v1/sources/{src}/sync")
        run_id = asked.json()["data"]["id"]
        await asyncio.wait_for(held.held.wait(), WAIT_S)
    async with server(engine, tenant, files, Gate(files)) as b:
        counts = (await ended(b, run_id))["counts"]
        assert (counts["upserted"], counts["unchanged"]) == (2, 2), counts


async def test_sync_now_asked_twice_during_a_run_queues_one_run_that_picks_up_the_change(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src = await two_files(c)
        gate.shut()
        first = (await queued_rebuild(c, src))["id"]
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        one, two = [data(await c.post(f"/v1/sources/{src}/sync"), 202) for _ in range(2)]
        assert one["id"] == two["id"] != first and one["status"] == "queued", (one, two)

        async def one_waits() -> bool:
            return [r["status"] for r in await runs_of(c, src)].count("queued") == 1

        await until("one queued run", one_waits)
        gate.opened.set()
        one = await ended(c, one["id"])
        assert one["status"] == "success", one
        assert one["attempt"] == 1, f"waiting for the run before it used tries: {one}"
        assert one["startedAt"] >= (await ended(c, first))["finishedAt"], one


def asked_as_a_job_starts(monkeypatch: Any, ask: Callable[[], Coroutine[Any, Any, dict[str, Any]]]) -> list[str]:
    """Sends `ask` once, when a job has read its run and its source and takes the lease: the run still waits then.
    Returned is a list that then holds the id of the run the ask was given."""
    take, given, asked = KnowledgeService.take_lease, list[str](), False

    async def first(self: KnowledgeService, tenant: str, source_id: str) -> Any:
        nonlocal asked
        if service.HELD.get() is not None and not asked:
            asked = True
            # In a context of its own, as a request has: not the job's team or its hold on the run.
            given.append((await asyncio.create_task(ask(), context=contextvars.Context()))["id"])
        return await take(self, tenant, source_id)

    monkeypatch.setattr(KnowledgeService, "take_lease", first)
    return given


@pytest.mark.parametrize("change", [{"ingest": {"size": 300}}, {"parsing": {"ocr": "off"}}], ids=["split", "reading"])
async def test_settings_saved_as_a_rebuild_starts_are_the_ones_it_builds_with(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any, change: dict[str, Any]
) -> None:
    """The save joined the waiting rebuild, which had read its source and what was asked of it already: the documents
    stayed under the old settings, with no run left to change them."""
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = await two_files(c)

        async def save() -> dict[str, Any]:
            return data(await c.patch(f"/v1/sources/{src}", json=change))["rebuild"]

        given = asked_as_a_job_starts(monkeypatch, save)
        with isolation.tenant_wide("test: a rebuild of what was split otherwise", tenant_id=tenant):
            store = KnowledgeStore(engine)
            [s] = await store.sources(tenant, [src])
            who = service.Who(tenant, "knowledge schedule", str(s.team_id))
            queued = store_client(engine, tenant, files).queue_run
            first = await queued(who, s, "rebuild", trigger="settings", options={"reread": False})
        # The first run ends only once the save has its answer.
        assert (await ended(c, first))["status"] == "success"
        assert (await ended(c, given[0]))["status"] == "success"
        assert data(await c.get(f"/v1/sources/{src}"))["reindexNeeded"] is False


@pytest.mark.parametrize("kind", ["files", "app"])
async def test_a_full_sync_asked_for_as_a_sync_starts_is_a_full_one(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any, kind: str
) -> None:
    """It joined the waiting sync, which had read before that it was an ordinary one."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files), MovingWiki()) as c:  # type: ignore[arg-type]
        src = await two_files(c) if kind == "files" else data(await space(c), 201)["id"]
        await ended(c, data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"])

        async def full() -> dict[str, Any]:
            return data(await c.post(f"/v1/sources/{src}/sync", json={"full": True}), 202)

        given = asked_as_a_job_starts(monkeypatch, full)
        await ended(c, data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"])
        run = await ended(c, given[0])
        assert (run["status"], run["trigger"]) == ("success", "full"), run
        # An ordinary sync reads no unchanged file again, and lists only what changed in an app.
        did = run["counts"]["upserted"] == 2 if kind == "files" else run["counts"]["listed"] == 4
        assert did, run


async def test_a_sync_asked_for_as_the_waiting_one_starts_gets_a_run_of_its_own(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """The ask was written on a run that had started between the ask's read and its write, and nothing read it again."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files, store, started = _files(tmp_path), KnowledgeStore(engine), False

    def start(_c: object, _cursor: object, statement: str, *_: object) -> None:
        nonlocal started
        if statement.startswith("UPDATE kb_runs ") and not started:
            started = True
            await_only(store.update_run(tenant, first, {"status": "running", "attempt": 1}))

    async with no_worker(engine, tenant, files) as c:
        src = (await file_source(c))["id"]
        first = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
        event.listen(engine.sync_engine, "before_cursor_execute", start)
        try:
            second = data(await c.post(f"/v1/sources/{src}/sync", json={"full": True}), 202)["id"]
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", start)
        assert started and second != first
        held = {r["id"]: (r["status"], r["trigger"]) for r in await runs_of(c, src)}
        assert held == {first: ("running", "manual"), second: ("queued", "full")}
        assert len(await jobs(engine, tenant)) == 2


async def test_a_waiting_full_sync_stays_full_when_failed_documents_are_asked_for_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """Retry failed joins the waiting run, and a full sync reads the failed documents too."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    async with no_worker(engine, tenant, _files(tmp_path)) as c:
        src = (await file_source(c))["id"]
        made = {"name": "Lending", "owner": "james@harborpine.example", "sourceIds": [src]}
        kb = data(await c.post("/v1/knowledge-bases", json=made), 201)["id"]
        full = data(await c.post(f"/v1/sources/{src}/sync", json={"full": True}), 202)["id"]
        data(await c.post(f"/v1/knowledge-bases/{kb}/retry-failed"), 202)
        assert [(r["id"], r["trigger"]) for r in await runs_of(c, src)] == [(full, "full")]


async def test_a_sync_still_going_when_the_wait_is_up_answers_202_with_the_run_to_read(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """Refresh, Retry failed and Add documents wait for their runs together: one still held makes the answer 202 even
    though another has ended, and its run is still there to finish."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", str(a_while(engine)))
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        held = await file_source(c)
        empty = data(await c.post("/v1/sources", json={"type": "file", "name": "Empty"}), 201)
        made = {"name": "Lending", "owner": "james@harborpine.example", "sourceIds": [held["id"], empty["id"]]}
        kb = data(await c.post("/v1/knowledge-bases", json=made), 201)["id"]
        await upload(c, held["id"], "hardship.pdf", HARDSHIP)
        gate.shut()

        refresh = data(await c.post(f"/v1/knowledge-bases/{kb}/refresh"), 202)
        states = {r["sourceId"]: r["status"] for r in refresh}
        assert states == {held["id"]: "queued", empty["id"]: "success"}, refresh
        [waiting] = [r for r in refresh if r["sourceId"] == held["id"]]
        retried = data(await c.post(f"/v1/knowledge-bases/{kb}/retry-failed"), 202)
        assert "queued" in [r["status"] for r in retried], retried
        stored = await files.put("t", "team_ops", RATES, name="rates.pdf", mime="application/pdf", actor="james")
        added = data(await c.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [stored.file_id]}), 202)
        assert added["run"]["status"] == "queued", added

        gate.opened.set()
        for run_id in (waiting["id"], added["run"]["id"]):
            assert (await ended(c, run_id))["status"] == "success"


async def test_two_servers_minute_passes_queue_one_run_and_one_job(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    async with no_worker(engine, tenant, files) as c:
        src = await file_source(c)
        data(await c.patch(f"/v1/sources/{src['id']}", json={"schedule": {"kind": "hourly"}}))
        now = datetime.now(UTC) + timedelta(hours=2)
        with isolation.tenant_wide("test: two minute passes", tenant_id=tenant):
            await asyncio.gather(*(run_due(store_client(engine, tenant, files), now) for _ in range(2)))
        assert [r["status"] for r in await runs_of(c, src["id"])] == ["queued"]
        assert len(await jobs(engine, tenant)) == 1


async def test_the_minute_pass_queues_a_due_source_and_reads_nothing(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    async with no_worker(engine, tenant, files) as c:
        src = await file_source(c)
        await upload_to(c, files, src["id"])
        data(await c.patch(f"/v1/sources/{src['id']}", json={"schedule": {"kind": "hourly"}}))
        before = await items_of(c, src["id"])
        with isolation.tenant_wide("test: one minute pass", tenant_id=tenant):
            await run_due(store_client(engine, tenant, files), datetime.now(UTC) + timedelta(hours=2))
        assert await items_of(c, src["id"]) == before, "the pass synced the source itself"
        assert [r["status"] for r in await runs_of(c, src["id"])] == ["queued"]
        assert [j.status for j in await jobs(engine, tenant)] == ["queued"]


async def upload_to(client: httpx.AsyncClient, files: KnowledgeFiles, source_id: str) -> None:
    stored = await files.put("t", "team_ops", HARDSHIP, name="hardship.pdf", mime="application/pdf", actor="james")
    data(await client.post(f"/v1/sources/{source_id}/files", json={"fileIds": [stored.file_id]}))


async def test_a_passing_outage_is_tried_three_times_and_counts_as_one_failed_run(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files, web = _files(tmp_path), WebPlugin()
    real = web.call

    async def down(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool.endswith("list_pages"):
            return Answer(False, code="UPSTREAM_UNREACHABLE", message="help.northbank.test did not answer")
        return await real(tenant_id, team_id, tool, args, act=act)

    async with server(engine, tenant, files, Gate(files), web) as c:
        body = {"type": "tool", "name": "Help", "config": {"plugin": "opsai.web", "source": "site",
                "values": {"start": ["https://help.northbank.test/"]}}}  # fmt: skip
        src = data(await c.post("/v1/sources", json=body), 201)["id"]
        web.call = down  # type: ignore[method-assign]
        asked = data(await c.post(f"/v1/sources/{src}/sync"), 202)

        def tried(n: int) -> Callable[[], Coroutine[Any, Any, Any]]:
            async def waiting() -> dict[str, Any] | None:
                runs = await runs_of(c, src)
                return runs[0] if runs and runs[0]["status"] == "queued" and runs[0]["attempt"] == n else None

            return waiting

        for attempt, backoff in ((1, 30), (2, 120)):
            run = await until(f"try {attempt} is queued again", tried(attempt))
            wait = datetime.fromisoformat(run["nextTryAt"].replace("Z", "+00:00")) - datetime.now(UTC)
            assert backoff - 15 < wait.total_seconds() <= backoff and run["attempts"] == 3, run
            assert data(await c.get(f"/v1/sources/{src}"))["health"]["failedRuns"] == 0, "a try counted as a run"
            await set_jobs(engine, tenant, available_at=0.0)
        run = await ended(c, asked["id"])
        assert (run["status"], run["attempt"]) == ("failed", 3), run
        assert sum("did not answer" in line for line in run["log"]) == 3, run["log"]
        assert data(await c.get(f"/v1/sources/{src}"))["health"]["failedRuns"] == 1


async def test_a_refusal_fails_on_the_first_try(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    files = _files(tmp_path)
    async with no_worker(engine, tenant, files) as c:
        stored = await files.put("t", "team_ops", HARDSHIP, name="h.pdf", mime="application/pdf", actor="james")
        body = {"type": "file", "name": "Hardship", "owner": "james@harborpine.example",
                "fileIds": [stored.file_id], "sync": True}  # fmt: skip
        src = data(await c.post("/v1/sources", json=body), 201)["id"]
        [queued] = await runs_of(c, src)
        assert queued["status"] == "queued", queued
        data(await c.post(f"/v1/sources/{src}/pause"))
    async with server(engine, tenant, files, Gate(files)) as b:
        run = await ended(b, queued["id"])
        assert (run["status"], run["attempt"]) == ("failed", 1), run
        assert "paused" in " ".join(run["log"]).lower(), run["log"]
        assert [j.status for j in await jobs(engine, tenant)] == ["failed"]


async def test_a_crash_leaves_its_class_on_the_run_and_none_of_its_text(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src = await two_files(c)
        gate.crash = KeyError("acct 4111 1111 1111 1111")
        run_id = (await queued_rebuild(c, src))["id"]

        async def reasoned() -> dict[str, Any] | None:
            run = await run_of(c, run_id)
            return run if any(e["errorClass"] == "KeyError" for e in run["errors"]) else None

        run = await until("the run names the error", reasoned)
        assert "4111" not in str(run), run
        [job] = [j for j in await jobs(engine, tenant) if j.key == run_id]
        assert "KeyError" in (job.error or "") and "4111" not in job.error, job


async def test_a_job_that_lost_five_workers_ends_its_run_with_the_reason(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = await two_files(c)
    async with no_worker(engine, tenant, files) as c:
        run_id = (await queued_rebuild(c, src))["id"]
        lost = "stopped after its worker was lost 5 or more times"
        await set_jobs(engine, tenant, status="failed", lapses=5, error=lost)
        with isolation.tenant_wide("test: one sweep", tenant_id=tenant):
            await end_stale_runs(store_client(engine, tenant, files), datetime.now(UTC))
        run = await run_of(c, run_id)
        assert run["status"] == "failed" and lost in " ".join(run["log"]).lower(), run


async def test_each_teams_job_runs_in_its_own_team(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    files = _files(tmp_path)
    teams = ("team_ops", "team_fraud")
    made: dict[str, str] = {}
    async with no_worker(engine, tenant, files) as c:
        for team in teams:
            stored = await files.put("t", team, HARDSHIP, name="h.pdf", mime="application/pdf", actor="james")
            body = {"type": "file", "name": team, "owner": "james@harborpine.example",
                    "fileIds": [stored.file_id], "sync": True}  # fmt: skip
            mine = {"X-Team-Id": team}
            made[team] = data(await c.post("/v1/sources", json=body, headers=mine), 201)["id"]
            runs = data(await c.get(f"/v1/sources/{made[team]}/runs", headers=mine))["data"]
            assert [r["status"] for r in runs] == ["queued"], runs
    async with server(engine, tenant, files, Gate(files)) as b:
        for team, other in (teams, teams[::-1]):
            mine = {"X-Team-Id": team}

            async def synced(team: str = team, mine: dict[str, str] = mine) -> dict[str, Any] | None:
                runs = data(await b.get(f"/v1/sources/{made[team]}/runs", headers=mine))["data"]
                return runs[0] if runs and runs[0]["status"] not in ("queued", "running") else None

            run = await until(f"{team}'s run ends", synced)
            assert run["status"] == "success", run
            held = data(await b.get(f"/v1/sources/{made[team]}/items", headers=mine))["data"]
            assert [i["status"] for i in held] == ["indexed"], held
            theirs = await b.get(f"/v1/sources/{made[other]}", headers=mine)
            assert theirs.status_code == 404, theirs.text
        assert sorted(j.team for j in await jobs(engine, tenant)) == sorted(teams)


async def test_removing_a_source_removes_its_jobs(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = await two_files(c)
    async with no_worker(engine, tenant, files) as c:
        await queued_rebuild(c, src)
        assert [j for j in await jobs(engine, tenant) if j.status == "queued"]
        assert (await c.delete(f"/v1/sources/{src}")).status_code == 204
        assert await jobs(engine, tenant) == []


async def queued_writes(engine: AsyncEngine, tenant: str, client: httpx.AsyncClient, *names: str) -> tuple[str, str]:
    """A push source and the run that reads `names`, each written with its web address while another run held the
    source; that hold lapses by itself."""
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Pushed"}), 201)["id"]
    with isolation.tenant_wide("test: another run holds the source", tenant_id=tenant):
        assert await KnowledgeStore(engine).claim(tenant, src, owner="lease_other", seconds=a_while(engine))
    runs = set[str]()
    for name in names:
        item = {"name": f"{name}.md", "text": f"The {name} fee is 25 dollars.", "url": f"https://bank.example/{name}"}
        runs.add(data(await client.post(f"/v1/sources/{src}/items", json=item), 202)["run"]["id"])
    assert len(runs) == 1, "writes waiting together share one run"
    return str(src), str(runs.pop())


async def addresses(client: httpx.AsyncClient, source_id: str) -> dict[str, tuple[str, str | None]]:
    held = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return {i["path"]: (i["status"], i.get("url")) for i in held}


def written(*names: str) -> dict[str, tuple[str, str | None]]:
    return {f"{n}.md": ("indexed", f"https://bank.example/{n}") for n in names}


def kept_workers(monkeypatch: Any) -> list[JobRunner]:
    """The job runners that servers started from here on make, so a test can wait for one to be done."""
    workers, make = list[JobRunner](), kb_job_module.worker

    def kept(service: KnowledgeService, **options: Any) -> JobRunner:
        workers.append(make(service, **options))
        return workers[-1]

    monkeypatch.setattr(kb_job_module, "worker", kept)
    return workers


async def test_a_queued_writes_address_survives_a_fault_while_it_is_saved(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    monkeypatch.setattr(kb_job_module, "BACKOFF_S", (0.0, 0.0, 0.0))
    workers, files = kept_workers(monkeypatch), _files(tmp_path)
    save, faults = KnowledgeStore.update_item, list[str]()

    async def once(self: KnowledgeStore, tenant_id: str, item_id: str, values: Any, **options: Any) -> bool:
        if "url" in values and not faults:
            faults.append(item_id)
            raise ConnectionError("the database dropped the connection")
        return await save(self, tenant_id, item_id, values, **options)

    monkeypatch.setattr(KnowledgeStore, "update_item", once)
    async with server(engine, tenant, files, Gate(files)) as c:
        src, run_id = await queued_writes(engine, tenant, c, "wire")
        await ended(c, run_id)
        # The worker has finished with the job, so nothing more will save the address.
        await asyncio.wait_for(workers[-1].drain(), WAIT_S)
        run = await ended(c, run_id)
        assert faults, "no store write saved an address, so the fault was never raised"
        assert await addresses(c, src) == written("wire"), f"the address sent with the write is lost: {run['status']}"
        assert run["status"] == "success", run


async def test_a_fault_after_a_run_ended_leaves_it_ended_and_the_schedule_runs_on(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    workers, files, web = kept_workers(monkeypatch), _files(tmp_path), WebPlugin()
    # A third page and a footer on all of them: the step after a website's sync then saves the repeated line.
    footer = "</p><p>Northbank Lending is authorised and regulated.</p>"
    web.pages[f"{SITE}/lending/holidays"] = html("Holidays", "A payment holiday may be agreed for three months.")
    web.pages = {url: page.replace("</p>", footer, 1) for url, page in web.pages.items()}
    save, faulted = KnowledgeStore.change_config, asyncio.Event()

    async def once(self: KnowledgeStore, tenant_id: str, source_id: str, change: Any, **options: Any) -> Any:
        # The save of the repeated lines is the one that sets them in the config it is handed.
        if change({}).get("repeats") and not faulted.is_set():
            faulted.set()
            raise ConnectionError("the database dropped the connection")
        return await save(self, tenant_id, source_id, change, **options)

    monkeypatch.setattr(KnowledgeStore, "change_config", once)
    async with server(engine, tenant, files, Gate(files), web) as c:  # type: ignore[arg-type]
        body = {"type": "tool", "name": "Help", "config": {"plugin": "opsai.web", "source": "site",
                "values": {"start": [f"{SITE}/"]}}}  # fmt: skip
        src = str(data(await c.post("/v1/sources", json=body), 201)["id"])
        data(await c.patch(f"/v1/sources/{src}", json={"schedule": {"kind": "hourly"}}))
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
        # The step after the sync has failed and the worker is done with the job, so the run shows what was left.
        await asyncio.wait_for(faulted.wait(), WAIT_S)
        await asyncio.wait_for(workers[-1].drain(), WAIT_S)
        run = await run_of(c, run_id)
        assert (run["status"], run.get("nextTryAt")) == ("success", None), "an ended run was put back"
        with isolation.tenant_wide("test: the next day's minute pass", tenant_id=tenant):
            minute = store_client(engine, tenant, files)
            minute.tools = web  # type: ignore[assignment]
            ran = await run_due(minute, datetime.now(UTC) + timedelta(hours=30))
        assert src in ran, "the source's schedule queued nothing"
        assert (await ended(c, (await runs_of(c, src))[0]["id"]))["status"] == "success"


async def test_cancelling_a_running_file_sync_ends_it_after_the_current_file(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src = (await file_source(c))["id"]
        await upload(c, src, "hardship.pdf", HARDSHIP)
        await upload(c, src, "rates.pdf", RATES)
        gate.shut()
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        gate.opened.set()
        run = await ended(c, run_id)
        assert (run["status"], gate.seen) == ("cancelled", 1), run


async def test_cancelling_a_running_tool_sync_ends_it_after_the_current_page(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files, web = _files(tmp_path), WebPlugin()
    # More pages than a run fetches at once, so a sync that went on after the stop would fetch more than that.
    web.pages |= {
        f"{SITE}/lending/page-{n}": html(f"Page {n}", f"Branch {n} opens at nine.") for n in range(2 * AT_ONCE)
    }
    held, opened, fetched = asyncio.Event(), asyncio.Event(), list[str]()
    real = web.call

    async def slow(tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool.endswith("get_page"):
            fetched.append(str(args["id"]))
            held.set()
            await opened.wait()
        return await real(tenant_id, team_id, tool, args, act=act)

    web.call = slow  # type: ignore[method-assign]
    async with server(engine, tenant, files, Gate(files), web) as c:
        body = {"type": "tool", "name": "Help", "config": {"plugin": "opsai.web", "source": "site",
                "values": {"start": ["https://help.northbank.test/"]}}}  # fmt: skip
        src = data(await c.post("/v1/sources", json=body), 201)["id"]
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
        await asyncio.wait_for(held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        opened.set()
        run = await ended(c, run_id)
        # The pages in hand are finished and no other is taken; how many are in hand depends on timing.
        assert run["status"] == "cancelled" and 1 <= len(fetched) <= AT_ONCE, (run, fetched)


async def test_a_job_waiting_for_a_held_source_keeps_its_tries_and_starts_soon_after(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = await two_files(c)
        # Another run's lease, lapsing by itself after the job has found it held.
        with isolation.tenant_wide("test: another run holds the source", tenant_id=tenant):
            assert await KnowledgeStore(engine).claim(tenant, src, owner="lease_other", seconds=6)
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]

        async def done() -> dict[str, Any] | None:
            run = await run_of(c, run_id)
            return run if run["status"] not in ("queued", "running") else None

        run = await until("the run starts soon after the source is free", done, 25)
        assert (run["status"], run["attempt"]) == ("success", 1), run


async def test_what_queued_behind_a_run_starts_when_that_run_ends(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    # A held job left to its own wait would not come back within this test.
    monkeypatch.setattr("ops_kb.jobs.HELD_WAIT_S", 600.0)
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src = await two_files(c)
        gate.shut()
        await queued_rebuild(c, src)
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]

        async def put_back() -> bool:
            return any(j.key == run_id and j.status == "queued" and j.generation for j in await jobs(engine, tenant))

        await until("the job finds the source held and waits", put_back)
        gate.opened.set()
        assert (await ended(c, run_id))["status"] == "success"


async def test_cancelling_a_sync_keeps_the_addresses_of_what_it_had_not_read(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    gate = Gate(files)
    gate.shut()
    async with server(engine, tenant, files, gate) as c:
        src, run_id = await queued_writes(engine, tenant, c, "wire", "card")
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        gate.opened.set()
        assert (await ended(c, run_id))["status"] == "cancelled"
        await ended(c, data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"])
        assert await addresses(c, src) == written("wire", "card"), "an unread document lost its address"


async def test_a_cancelled_run_that_then_hits_a_passing_fault_ends_cancelled(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    workers, files = kept_workers(monkeypatch), _files(tmp_path)
    gate = Gate(files)
    reading = gate.reading

    async def drops(*args: Any, **options: Any) -> Any:
        await reading(*args, **options)
        raise ConnectionError("documents-service dropped the connection")

    async with server(engine, tenant, files, gate) as c:
        src = await two_files(c)
        monkeypatch.setattr(gate, "reading", drops)
        gate.shut()
        run_id = data(await c.post(f"/v1/sources/{src}/sync", json={"full": True}), 202)["id"]
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        gate.opened.set()
        await asyncio.wait_for(workers[-1].drain(), WAIT_S)
        run = await run_of(c, run_id)
        assert (run["status"], run.get("nextTryAt")) == ("cancelled", None), run


class MovingWiki(Wiki):
    """The wiki with a changes cursor that moves: a change is listed only to a cursor older than it."""

    def __init__(self) -> None:
        super().__init__()
        for key, title in (("p3", "Wires"), ("p4", "Cards")):
            self.pages[key] = {"title": title, "body": f"<h1>{title}</h1><p>{title} cost 25 dollars.</p>", "v": 1}
        self.now = 1
        self.changed: dict[str, int] = {}
        self.unlisted: set[str] = set()
        self.down = False
        self.held, self.opened = asyncio.Event(), asyncio.Event()
        self.opened.set()

    def change(self, *edited: str, deleted: str) -> None:
        self.now += 1
        for key in edited:
            self.pages[key]["v"] = self.now
            self.pages[key]["body"] += "<p>Revised.</p>"
        self.deleted.append(deleted)
        self.changed |= dict.fromkeys((*edited, deleted), self.now)

    def _listed(self, key: str) -> dict[str, Any]:
        gone = {"id": key, "updated_at": "2026-11-09T00:00:00Z", "deleted": True}
        return gone if key in self.deleted else self._row(key)

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == "wiki_get_page":
            self.held.set()
            await self.opened.wait()
            return await super().call(tenant_id, team_id, tool, args, act=act)
        if self.down:
            return Answer(False, code="NOT_FOUND", message="the space did not answer")
        if tool == "wiki_list_pages":
            keys = [k for k in self.pages if k not in self.unlisted]
        else:
            since = int(str(args["cursor"]).removeprefix("c"))
            keys = [k for k, at in self.changed.items() if at > since]
        return Answer(True, {"items": [self._listed(k) for k in keys], "cursor": f"c{self.now}"})


async def test_a_cancelled_full_sync_removes_nothing_keeps_its_place_and_its_failing_streak(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    monkeypatch.setattr(kb_job_module, "BACKOFF_S", (0.0, 0.0, 0.0))
    files, wiki = _files(tmp_path), MovingWiki()
    async with server(engine, tenant, files, Gate(files), wiki) as c:  # type: ignore[arg-type]
        src = data(await space(c), 201)["id"]

        async def synced() -> str:
            run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
            return str((await ended(c, run_id))["status"])

        async def pages() -> dict[str, str]:
            held = data(await c.get(f"/v1/sources/{src}/items"))["data"]
            return {i["title"]: i["version"] for i in held}

        async def failed_in_a_row() -> int:
            return data(await c.get(f"/v1/sources/{src}"))["health"]["failedRuns"]

        assert await synced() == "success"
        wiki.down = True
        assert (await synced(), await failed_in_a_row()) == ("failed", 1)
        wiki.down = False
        # Two pages edited, one reported deleted, and one the next full listing leaves out.
        wiki.change("p2", "p3", deleted="p1")
        wiki.unlisted = {"p4"}
        wiki.held.clear()
        wiki.opened.clear()
        run_id = data(await c.post(f"/v1/sources/{src}/sync", json={"full": True}), 202)["id"]
        await asyncio.wait_for(wiki.held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        wiki.opened.set()
        assert (await ended(c, run_id))["status"] == "cancelled"
        held = await pages()
        assert "Escrow" in held, "a cancelled sync removed a page the system reported deleted"
        assert "Cards" in held, "a cancelled sync removed a page it did not see listed"
        assert await failed_in_a_row() == 1, "a cancelled sync changed the failing streak"
        assert await synced() == "success"
        assert await pages() == {"Late fees": "v2", "Wires": "v2", "Cards": "v1"}, "the next sync missed changes"


async def test_a_new_address_waits_for_the_text_it_was_written_with(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """Two documents are written again with new text and new addresses, and the run is cancelled after it read the
    first: the second keeps the address of the text that still answers until a sync reads its new text."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src, run_id = await queued_writes(engine, tenant, c, "card", "wire")
        await ended(c, run_id)
        gate.shut()
        with isolation.tenant_wide("test: another run holds the source", tenant_id=tenant):
            assert await KnowledgeStore(engine).claim(tenant, src, owner="lease_other", seconds=a_while(engine))
        for name in ("card", "wire"):
            item = {
                "name": f"{name}.md",
                "text": f"The {name} fee is 30 dollars.",
                "url": f"https://bank.example/{name}-2",
            }
            run_id = data(await c.post(f"/v1/sources/{src}/items", json=item), 202)["run"]["id"]
        await asyncio.wait_for(gate.held.wait(), WAIT_S)
        data(await c.post(f"/v1/sync-runs/{run_id}/cancel"))
        gate.opened.set()
        assert (await ended(c, run_id))["status"] == "cancelled"
        cancelled = await addresses(c, src)
        await ended(c, data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"])
        read = await addresses(c, src)
    moved = {f"{n}.md": ("indexed", f"https://bank.example/{n}-2") for n in ("card", "wire")}
    assert (cancelled, read) == ({**moved, **written("wire")}, moved)


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_the_address_of_a_change_held_for_review_follows_the_decision(
    engine: AsyncEngine, tenant: str, tmp_path: Path, decision: str
) -> None:
    """A change held for review leaves the document at the address of the text that answers. Approving it brings its
    address with it; after a rejection the document keeps its own, at later syncs and when text with no address of its
    own follows."""
    files = _files(tmp_path)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = data(await c.post("/v1/sources", json={"type": "push", "name": "Pushed"}), 201)["id"]
        base = {"name": "Fees", "owner": "james@harborpine.example", "sourceIds": [src], "sync": {"changes": "review"}}
        data(await c.post("/v1/knowledge-bases", json=base), 201)
        seen: list[str | None] = []
        for fee, address in ((25, "fees"), (30, "new-fees")):
            url = f"https://bank.example/{address}"
            item = {"name": "wire.md", "text": f"The wire fee is {fee} dollars.", "url": url}
            assert (await c.post(f"/v1/sources/{src}/items", json=item)).is_success
            seen.append((await addresses(c, src))["wire.md"][1])
        [held] = data(await c.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        data(await c.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": decision}))
        seen.append((await addresses(c, src))["wire.md"][1])
        assert (await c.post(f"/v1/sources/{src}/sync")).is_success
        seen.append((await addresses(c, src))["wire.md"][1])
        # Text sent later with no address of its own.
        item = {"name": "wire.md", "text": "The wire fee is 35 dollars."}
        assert (await c.post(f"/v1/sources/{src}/items", json=item)).is_success
        [held] = data(await c.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        data(await c.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"}))
        seen.append((await addresses(c, src))["wire.md"][1])
    after = "https://bank.example/new-fees" if decision == "approve" else "https://bank.example/fees"
    assert seen == ["https://bank.example/fees"] * 2 + [after] * 3, seen


async def test_newer_text_sent_with_no_address_does_not_take_the_one_a_held_change_came_with(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """New text and its new address are held for review. The write answers the address the document is read at, as a
    read of it does. Newer text sent with no address replaces the held change: approving it leaves the address as it
    was, since nobody approved the text the new address came with."""
    files = _files(tmp_path)
    fees, new = "https://bank.example/fees", "https://bank.example/new-fees"
    async with server(engine, tenant, files, Gate(files)) as c:
        src = data(await c.post("/v1/sources", json={"type": "push", "name": "Pushed"}), 201)["id"]
        base = {"name": "Fees", "owner": "james@harborpine.example", "sourceIds": [src], "sync": {"changes": "review"}}
        data(await c.post("/v1/knowledge-bases", json=base), 201)
        answered: list[str | None] = []
        for sent in ({"url": fees}, {"url": new}, {}):
            item = {"name": "wire.md", "text": f"The wire fee is {25 + 5 * len(answered)} dollars.", **sent}
            wrote = await c.post(f"/v1/sources/{src}/items", json=item)
            assert wrote.is_success, wrote.text
            answered.append(wrote.json()["data"]["item"]["url"])
        [held] = data(await c.get("/v1/knowledge-changes", params={"view": "open"}))["data"]
        data(await c.post("/v1/knowledge-changes/decide", json={"ids": [held["id"]], "decision": "approve"}))
        after = (await addresses(c, src))["wire.md"][1]
    assert (answered, after) == ([fees] * 3, fees), (answered, after)


async def test_a_reading_that_ends_after_its_run_brings_the_documents_new_address(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """New text and a new address are written while the file's reading takes long: the document keeps the address of
    the text that answers, and the reading that ends later brings both, with no sync in between."""
    files = _files(tmp_path)
    gate = Gate(files)
    async with server(engine, tenant, files, gate) as c:
        src = data(await c.post("/v1/sources", json={"type": "push", "name": "Pushed"}), 201)["id"]
        seen: list[tuple[str, str | None]] = []
        for fee, address in ((25, "fees"), (30, "new-fees")):
            url = f"https://bank.example/{address}"
            item = {"name": "wire.md", "text": f"The wire fee is {fee} dollars.", "url": url}
            assert (await c.post(f"/v1/sources/{src}/items", json=item)).is_success
            seen.append((await addresses(c, src))["wire.md"])
            gate.slow = True
        gate.slow = False
        service = KnowledgeService(
            KnowledgeStore(engine), files, HybridRetriever(engine), StaticAgents(), readings=gate
        )
        await read_waiting(service)
        seen.append((await addresses(c, src))["wire.md"])
    fees, new = "https://bank.example/fees", "https://bank.example/new-fees"
    assert seen == [("indexed", fees), ("processing", fees), ("indexed", new)], seen


def _renewals_fail(monkeypatch: pytest.MonkeyPatch, *, lease: int, times: int | None) -> asyncio.Event:
    """A source lease of `lease` seconds whose next `times` renewals (every one, for None) cannot reach the database.
    The event is set once one that was let through is answered."""
    renew, renewed, left = KnowledgeStore.renew, asyncio.Event(), times

    async def faulty(self: KnowledgeStore, *args: Any, **kwargs: Any) -> bool:
        nonlocal left
        if left is None or left > 0:
            left = None if left is None else left - 1
            raise ConnectionError("the database did not answer")
        held = await renew(self, *args, **kwargs)
        renewed.set()
        return held

    monkeypatch.setattr(service, "LEASE", timedelta(seconds=lease))
    monkeypatch.setattr(KnowledgeStore, "renew", faulty)
    return renewed


class SlowSite(WebPlugin):
    """A website whose page fetches wait while its documents-service is shut."""

    def __init__(self, gate: Gate) -> None:
        super().__init__()
        self.gate = gate

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool.endswith("get_page"):
            self.gate.seen += 1
            self.gate.held.set()
            await self.gate.opened.wait()
        return await super().call(tenant_id, team_id, tool, args, act=act)


async def _asked[T](client: httpx.AsyncClient, work: str, slow: Gate, before: Callable[[], T]) -> tuple[str, str, T]:
    """Starts the run and answers it with its source once it is held at its first document. `before` is called once
    the documents are in, so a lease it shortens is not used up by the syncs that put them there."""
    if work == "app sync":
        body = {"type": "tool", "name": "Help", "config": {"plugin": "opsai.web", "source": "site",
                "values": {"start": ["https://help.northbank.test/"]}}}  # fmt: skip
        source_id = str(data(await client.post("/v1/sources", json=body), 201)["id"])
    else:
        source_id = await two_files(client)
    done = before()
    slow.shut()
    if work == "rebuild":
        run_id = str((await queued_rebuild(client, source_id))["id"])
    else:
        for name in ("Desk", "Gate") if work == "sync" else ():
            await upload(client, source_id, f"{name}.pdf", policy_pdf(name, [("Hours", f"The {name} opens at nine.")]))
        run_id = str((await client.post(f"/v1/sources/{source_id}/sync")).json()["data"]["id"])
    await asyncio.wait_for(slow.held.wait(), WAIT_S)
    return source_id, run_id, done


@pytest.mark.usefixtures("no_sync_wait")
@pytest.mark.parametrize("work", ["sync", "rebuild", "app sync"])
async def test_a_renewal_that_fails_once_is_tried_again_and_the_run_ends(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: str
) -> None:
    files = _files(tmp_path)
    slow = Gate(files)
    async with server(engine, tenant, files, slow, SlowSite(slow)) as a:
        lease = a_while(engine)
        src, run_id, renewed = await _asked(a, work, slow, lambda: _renewals_fail(monkeypatch, lease=lease, times=1))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(renewed.wait(), lease + 1)
        taken = await KnowledgeStore(engine).claim(tenant, src, owner="lease_other", seconds=1)
        slow.opened.set()
        run = await until("the run ends or waits for another try", lambda: _settled(a, run_id))
    assert (run["status"], taken) == ("success", False), run


async def _settled(client: httpx.AsyncClient, run_id: str) -> dict[str, Any] | None:
    run = await run_of(client, run_id)
    return run if run["status"] not in ("queued", "running") or run.get("nextTryAt") else None


@pytest.mark.usefixtures("no_sync_wait")
@pytest.mark.parametrize("work", ["sync", "rebuild", "app sync"])
async def test_a_run_whose_lease_ran_out_stops_and_says_to_sync_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: str
) -> None:
    files = _files(tmp_path)
    slow = Gate(files)
    async with server(engine, tenant, files, slow, SlowSite(slow)) as a:
        short = a_while(engine)
        src, run_id, _ = await _asked(a, work, slow, lambda: _renewals_fail(monkeypatch, lease=short, times=None))
        store = KnowledgeStore(engine)
        await until("the lease runs out", lambda: store.claim(tenant, src, owner="lease_other", seconds=60))
        read = slow.seen
        slow.opened.set()
        run = await until("the run ends or waits for another try", lambda: _settled(a, run_id))
        assert slow.seen == read, "the run went on to another document beside the run that took the source"
        assert run["status"] == "cancelled" and "Sync again" in run["log"][-1], run
        assert not await store.claim(tenant, src, owner="lease_third", seconds=1), "it freed the other run's lease"
