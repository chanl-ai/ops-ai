"""Sync runs and rebuilds as jobs (`/v1/jobs`), by failure mode: a running run that does not say how far it is, whose
team's it is, on which source or who started it; a failed run whose job shows its stored error text; a person of
another team who lists, opens, tries again or stops this team's run; a sync that left documents unread shown as
finished whole; and a stop that goes around the run's own cancel."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.people import StaticPeople
from ops_kb.store.knowledge import kb_runs
from ops_service_kit.jobs import UNKNOWN_ERROR_CODE

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_list_routes import insert_rows, run_row
from .test_provisioned_bases import kb  # noqa: F401  # pyright: ignore[reportUnusedImport] - a fixture
from .test_rebuild import finished, held, two_files
from .test_source_operations import synced
from .test_sync import file_source
from .test_team_isolation import outsider

JAMES = "james@harborpine.example"
# What a reader and a site answered, as a run stores it in `errors[].message` and `log`.
RAW = "PdfReadError: /var/lib/files/t_9/rates.pdf xref table damaged at byte 4471"
RAW_LOG = "ConnectionError: https://intranet.bank.test/policies answered 500 <html>session 9902 expired</html>"
RAW_PARTS = ("PdfReadError", "/var/lib/files", "byte 4471", "ConnectionError", "intranet.bank.test", "<html>")


def job(run_id: str) -> str:
    return f"kb:{run_id}"


def a_run(source_id: str, **values: Any) -> dict[str, Any]:
    """A run of `source_id` started now, as the service writes one; `values` replace what the test is about."""
    return {**run_row(source_id), "started_at": datetime.now(UTC), **values}


async def listed(c: httpx.AsyncClient, who: dict[str, str] | None = None) -> dict[str, Any]:
    r = await c.get("/v1/jobs", headers=who)
    assert r.status_code == 200, r.text
    page: dict[str, Any] = r.json()["data"]
    return page


async def test_a_running_rebuild_shows_its_progress_team_source_and_who_started_it(
    engine: AsyncEngine, tenant: str
) -> None:
    async with kb_client(engine, tenant, people=StaticPeople({JAMES: "James Okafor"})) as c:
        src = await file_source(c)
        counts = {"total": 40, "checked": 12, "rebuilt": 11, "reading": 0, "failed": 1, "skipped": 0}
        going = a_run(src["id"], trigger="settings", status="running", counts=counts, started_by=JAMES)
        nightly = a_run(src["id"], trigger="schedule", started_by="knowledge schedule", finished_at=datetime.now(UTC))
        await insert_rows(engine, tenant, DEV_TEAM, kb_runs, going, nightly)
        jobs = {j["id"]: j for j in (await listed(c))["data"]}
        assert set(jobs) == {job(going["id"]), job(nightly["id"])}, jobs
        running = jobs[job(going["id"])]
        assert (running["kind"], running["state"]) == ("knowledge_rebuild", "running"), running
        assert running["progress"] == {"done": 12, "total": 40, "unit": "documents"}, running
        assert running["subject"] == {"kind": "source", "id": src["id"], "name": src["name"]}, running
        assert (running["teamId"], running["startedBy"]["name"]) == (DEV_TEAM, "James Okafor"), running
        # A sync the schedule started names no person: the stored "knowledge schedule" is not somebody to show.
        assert jobs[job(nightly["id"])]["startedBy"] is None, jobs[job(nightly["id"])]


async def test_a_failed_sync_shows_its_code_and_none_of_its_stored_error_text(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    src = await file_source(client)
    line = {"itemId": "itm_1", "itemTitle": "rates.pdf", "phase": "parse", "errorClass": "parse", "message": RAW}
    failed = a_run(src["id"], status="failed", errors=[line], log=[RAW_LOG], finished_at=datetime.now(UTC))
    await insert_rows(engine, tenant, DEV_TEAM, kb_runs, failed)
    one = await client.get(f"/v1/jobs/{job(failed['id'])}")
    assert one.status_code == 200, one.text
    found = one.json()["data"]
    assert (found["kind"], found["state"]) == ("knowledge_sync", "failed"), found
    # The service's own code and sentence for a failed sync, not the shared fallback for a code nobody worded.
    assert found["error"]["code"] != UNKNOWN_ERROR_CODE and len(found["error"]["message"]) > 10, found
    many = await client.get("/v1/jobs")
    assert [j["error"] for j in many.json()["data"]["data"]] == [found["error"]], many.text
    for part in RAW_PARTS:
        assert part not in one.text and part not in many.text, part


async def test_another_teams_person_neither_lists_opens_retries_nor_stops_the_run(
    kb: httpx.AsyncClient,  # noqa: F811
    engine: AsyncEngine,
    tenant: str,
) -> None:
    src = data(await kb.post("/v1/sources", json={"type": "file", "name": "Card PDFs", "owner": JAMES}), 201)
    failed = a_run(src["id"], status="failed", finished_at=datetime.now(UTC))
    going = a_run(src["id"], trigger="settings", status="running", counts={"total": 2, "checked": 0})
    await insert_rows(engine, tenant, "team_ops", kb_runs, failed, going)
    own = await listed(kb)
    assert {(j["id"], j["teamId"]) for j in own["data"]} == {
        (job(failed["id"]), "team_ops"),
        (job(going["id"]), "team_ops"),
    }, own
    omar = outsider(tenant)
    theirs = await listed(kb, omar)
    assert (theirs["data"], theirs["pagination"]["total"], theirs["counts"]["byState"]) == ([], 0, {}), theirs
    opened = await kb.get(f"/v1/jobs/{job(failed['id'])}", headers=omar)
    retried = await kb.post(f"/v1/jobs/{job(failed['id'])}/retry", headers=omar)
    stopped = await kb.post(f"/v1/jobs/{job(going['id'])}/cancel", headers=omar)
    assert (opened.status_code, retried.status_code, stopped.status_code) == (404, 404, 404), (
        opened.text,
        retried.text,
        stopped.text,
    )
    runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert len(runs) == 2, "the other team's try again made a run"
    assert [r.get("cancelledBy") for r in runs] == [None, None], "the other team's stop reached the run"


async def test_a_sync_that_left_documents_unread_is_done_with_some_failed(client: httpx.AsyncClient) -> None:
    # One PDF indexed and one damaged: shown as plainly done, nobody looks for the document that is missing.
    src, _ = await synced(client)
    [run] = data(await client.get(f"/v1/sources/{src['id']}/runs"))["data"]
    assert run["status"] == "partial", run
    [found] = (await listed(client))["data"]
    assert (found["id"], found["kind"]) == (job(run["id"]), "knowledge_sync"), found
    assert (found["state"], found["error"]["code"]) == ("done", "some_failed"), found
    assert len(found["error"]["message"]) > 10 and run["errors"][0]["message"] not in found["error"]["message"], found


async def test_stopping_a_running_rebuild_is_the_runs_own_cancel_and_a_second_stop_is_refused(
    engine: AsyncEngine, tenant: str
) -> None:
    client, readings = held(engine, tenant)
    async with client:
        src = await two_files(client)
        readings.release.clear()
        try:
            saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
            run_id = saved["rebuild"]["id"]
            # The rebuild is waiting until a worker takes it; this stop is of one that is running.
            before = await client.get(f"/v1/jobs/{job(run_id)}")
            for _ in range(300):
                assert before.status_code == 200, before.text
                if before.json()["data"]["state"] != "waiting":
                    break
                await asyncio.sleep(0.02)
                before = await client.get(f"/v1/jobs/{job(run_id)}")
            assert (before.json()["data"]["state"], before.json()["data"]["canCancel"]) == ("running", True)
            stop = await client.post(f"/v1/jobs/{job(run_id)}/cancel")
            assert stop.status_code == 200 and stop.json()["data"]["id"] == job(run_id), stop.text
        finally:
            readings.release.set()
        run = await finished(client, run_id)
        assert (run["status"], run["cancelledBy"]) == ("cancelled", "james@harborpine.example"), run
        after = data(await client.get(f"/v1/jobs/{job(run_id)}"))
        assert (after["state"], after["canCancel"]) == ("cancelled", False), after
        again = await client.post(f"/v1/jobs/{job(run_id)}/cancel")
        assert again.status_code == 409 and again.json()["error"]["code"] == "run_not_running", again.text


async def test_a_waiting_run_is_listed_and_counted_as_waiting_and_stopped_once(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    src = await file_source(client)
    # Older than the list reaches back for finished runs: an unfinished one is listed however long it has waited.
    asked = datetime.now(UTC) - timedelta(days=90)
    waiting = a_run(src["id"], trigger="settings", status="queued", started_at=asked, counts={})
    await insert_rows(engine, tenant, DEV_TEAM, kb_runs, waiting)
    page = await listed(client)
    [found] = page["data"]
    assert (found["id"], found["state"], found["stateReason"]) == (job(waiting["id"]), "waiting", "worker"), found
    assert (found["canCancel"], found.get("startedAt"), found.get("finishedAt")) == (True, None, None), found
    assert (page["counts"]["byState"], page["pagination"]["total"]) == ({"waiting": 1}, 1), page
    stop = await client.post(f"/v1/jobs/{job(waiting['id'])}/cancel")
    assert stop.status_code == 200 and stop.json()["data"]["state"] == "cancelled", stop.text
    again = await client.post(f"/v1/jobs/{job(waiting['id'])}/cancel")
    assert again.status_code == 409 and again.json()["error"]["code"] == "run_not_running", again.text
