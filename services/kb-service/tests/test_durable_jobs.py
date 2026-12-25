"""Syncs and rebuilds run as leased jobs, by failure mode: work lost with its server, or shut out by the dead run's own
source lease; a clean stop that fails the run; a sync asked for mid-run lost; two servers queueing one source twice; a
worker that lost its lease still writing; a passing outage failing the run, or each try counting as a failed run; a
refusal retried; a crash leaving no reason; a lost job leaving its run open; a job outside its team; the minute pass
syncing inline; and a removed source leaving its jobs.

A server is the kb app with its lifespan running, which is what starts its job worker; a client without the lifespan
queues work and runs none."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb import jobs as kb_job_module
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.schedule import end_stale_runs, run_due
from ops_kb.search import HybridRetriever
from ops_kb.service import KnowledgeService
from ops_kb.store import KnowledgeStore, knowledge
from ops_kb.tool_sources import Answer
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.job_runner import JobRunner

from .conftest import intakes
from .pdfs import HARDSHIP, RATES, policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_schedule_health import WebPlugin
from .test_sync import file_source, upload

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

    def shut(self, *, after: int = 0) -> None:
        self.after, self.seen = after, 0
        self.opened.clear()

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        if self.crash is not None:
            raise self.crash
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


def _store_client(engine: AsyncEngine, tenant: str, files: KnowledgeFiles) -> KnowledgeService:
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


async def test_a_rebuild_whose_server_went_quiet_is_taken_over_and_finished_at_once(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    quiet = Gate(files)
    async with server(engine, tenant, files, quiet) as a:
        src = await two_files(a)
        quiet.shut(after=1)
        run_id = (await queued_rebuild(a, src))["id"]
        await asyncio.wait_for(quiet.held.wait(), WAIT_S)
        await set_jobs(engine, tenant, lease_expires_at=0.0)
        # The source lease of the quiet server is still live: the job takes it back, well inside its two minutes.
        async with server(engine, tenant, files, Gate(files)) as b:
            run = await ended(b, run_id)
            assert (run["status"], run["counts"]["rebuilt"], run["counts"]["total"]) == ("success", 2, 2), run
            assert [r["id"] for r in await runs_of(b, src) if r["trigger"] == "settings"] == [run_id]


async def test_a_server_that_lost_its_job_writes_nothing_when_it_wakes(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    files = _files(tmp_path)
    quiet = Gate(files)
    async with server(engine, tenant, files, quiet) as a:
        src = await two_files(a)
        quiet.shut(after=1)
        run_id = (await queued_rebuild(a, src))["id"]
        await asyncio.wait_for(quiet.held.wait(), WAIT_S)
        await set_jobs(engine, tenant, lease_expires_at=0.0)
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


async def test_a_sync_still_going_when_the_wait_is_up_answers_202_with_the_run_to_read(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """Refresh, Retry failed and Add documents wait for their runs together: one still held makes the answer 202 even
    though another has ended, and its run is still there to finish."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "3")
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
            await asyncio.gather(*(run_due(_store_client(engine, tenant, files), now) for _ in range(2)))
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
            await run_due(_store_client(engine, tenant, files), datetime.now(UTC) + timedelta(hours=2))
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
            await end_stale_runs(_store_client(engine, tenant, files), datetime.now(UTC))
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


async def test_a_fault_after_a_run_ended_leaves_it_ended_and_the_schedule_runs_on(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    files = _files(tmp_path)
    faulted, workers = asyncio.Event(), list[JobRunner]()
    make = kb_job_module.worker

    def kept(service: KnowledgeService, **options: Any) -> JobRunner:
        workers.append(make(service, **options))
        return workers[-1]

    async def dropped(*_: Any) -> None:
        faulted.set()
        raise ConnectionError("the database dropped the connection")

    monkeypatch.setattr(kb_job_module, "worker", kept)
    async with server(engine, tenant, files, Gate(files)) as c:
        src = await two_files(c)
        data(await c.patch(f"/v1/sources/{src}", json={"schedule": {"kind": "hourly"}}))
        monkeypatch.setattr(KnowledgeService, "write_urls", dropped)
        run_id = data(await c.post(f"/v1/sources/{src}/sync"), 202)["id"]
        await asyncio.wait_for(faulted.wait(), WAIT_S)
        # The worker has finished with the job, so the run shows what the fault left.
        await asyncio.wait_for(workers[-1].drain(), WAIT_S)
        run = await run_of(c, run_id)
        assert run["status"] == "success", f"a fault after the run ended put it back to {run['status']}"
        with isolation.tenant_wide("test: the next day's minute pass", tenant_id=tenant):
            ran = await run_due(_store_client(engine, tenant, files), datetime.now(UTC) + timedelta(hours=30))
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
        assert (run["status"], len(fetched)) == ("cancelled", 1), run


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
