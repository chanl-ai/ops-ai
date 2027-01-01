"""Readings, extractions and packet splits as jobs (`/v1/jobs`), by failure mode: a failed reading whose job shows the
exception text or the file's text kept beside it; a person of another team who lists, opens or tries again this
team's reading; a try again that queues the reading twice, or under other settings than it was asked with; an
extraction or a split that is not listed, or offers a try again or a stop that nothing behind it does; and every
team's jobs listed for a person who reads activity in one team only.

The seam is the process, as in test_reading_jobs.py: a reading is asked for through its own route, its job row is left
as lost workers leave it, and the job is read back through `/v1/jobs`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import Header, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.readings import WORKER_LOST
from ops_documents.store.jobs import READING, documents_jobs
from ops_documents.store.readings import documents_readings
from ops_identity import Principal, current_caller, current_principal
from ops_service_kit.jobs import UNKNOWN_ERROR_MESSAGE
from ops_store import isolation
from ops_store.jobs import FAILED

from .conftest import OPS, Make, Service
from .test_document_types import Prices
from .test_extractions import Floor, Models
from .test_job_outcomes import job_of, lose_job
from .test_picture_reading import PICTURES
from .test_reading_jobs import Wire, process, queued, readings_of
from .test_split_access import BODY
from .test_splits import INITIAL, KINDS, PDF, Edge, all_read, settled, start, teach

RISK = {"X-Team-Id": "team_risk"}
# What a reader raised, as a job row keeps it, with a line of the page it was reading.
RAW = "PdfReadError: /var/lib/files/t_9/8841.bin xref damaged at byte 4471 near 'Wire 250,000.00 to account 2290-17'"
RAW_PARTS = ("PdfReadError", "/var/lib/files", "byte 4471", "250,000.00", "2290-17")
# The file `queued` stores.
NAME = "slides.pdf"


async def listed(c: httpx.AsyncClient, headers: dict[str, str] = OPS, **params: str) -> dict[str, Any]:
    r = await c.get("/v1/jobs", params=params, headers=headers)
    assert r.status_code == 200, r.text
    page: dict[str, Any] = r.json()["data"]
    return page


async def lost_reading(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine, pages: int = 1
) -> tuple[Service, str, Wire]:
    """A team_ops reading of `pages` picture pages that ended failed because its job's workers were lost past the
    limit, in a running process: the process, the file's id and the model edge, which was never asked. The reading
    ends failed once `ended_failed` has looked at it."""
    seed, fid = await queued(make, monkeypatch, pages=pages)
    await lose_job(engine, seed.tenant)
    wire = Wire("a diagram")
    live = process(make, seed, wire)
    await readings_of(live).jobs.pump()  # a running server's next look for work fails the job
    await readings_of(live).drain()
    return live, fid, wire


async def ended_failed(c: httpx.AsyncClient, fid: str) -> None:
    """The reading as its asker reads it back: looking at it ends a reading whose job failed."""
    seen = await c.get(f"/v1/documents/readings/{fid}", params=PICTURES, headers=OPS)
    assert seen.status_code == 200 and seen.json()["data"]["status"] == "failed", seen.text


async def keep_raw_text(engine: AsyncEngine, tenant: str) -> None:
    """The tenant's reading and its job hold `RAW` as their stored error, as an unexpected failure leaves them."""
    with isolation.tenant_wide("test: store a raw error on a tenant's reading and job", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as conn:
            for t in (documents_readings, documents_jobs):
                changed = await conn.execute(sa.update(t).where(t.c.tenant_id == tenant).values(error=RAW))
                assert changed.rowcount == 1, t.name


def account_admin(svc: Service) -> None:
    """The caller becomes the workspace's admin: Admin in every team, acting in team_ops."""

    async def as_admin(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        p = Principal(
            kind="person", sub="usr_priya", email="priya@harborpine.example", name="priya", tenant_id=svc.tenant,
            team_id="team_ops", team_ids=["team_ops"], roles={"team_ops": "admin"}, scopes=[],
            auth_method="session", security_team="team_security", access={"*": ["admin"]},
        )  # fmt: skip
        isolation.enter_caller(p, dev=False)
        return p

    svc.app.dependency_overrides[current_caller] = as_admin
    svc.app.dependency_overrides[current_principal] = as_admin


async def test_a_failed_reading_shows_its_code_and_none_of_its_text(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    live, fid, _ = await lost_reading(make, monkeypatch, engine)
    async with live.client as c:
        await ended_failed(c, fid)
        await keep_raw_text(engine, live.tenant)
        many = await c.get("/v1/jobs", headers=OPS)
        assert many.status_code == 200, many.text
        [found] = many.json()["data"]["data"]
        one = await c.get(f"/v1/jobs/{found['id']}", headers=OPS)
    assert one.status_code == 200 and one.json()["data"] == found, one.text
    assert found["id"].startswith("documents:reading:"), found
    assert (found["kind"], found["state"]) == ("document_reading", "failed"), found
    assert found["subject"] == {"kind": "file", "id": fid, "name": NAME}, found
    # The reading's own code with the service's sentence for it, not the shared fallback for a code nobody worded.
    assert found["error"]["code"] == WORKER_LOST, found
    assert len(found["error"]["message"]) > 10 and found["error"]["message"] != UNKNOWN_ERROR_MESSAGE, found
    for part in RAW_PARTS:
        assert part not in one.text and part not in many.text, part


async def test_a_reading_made_at_once_shows_how_long_it_took(make: Make) -> None:
    svc = make()
    async with svc.client as c:
        with isolation.tenant_wide("test: keep a reading made at once", tenant_id=svc.tenant):
            await readings_of(svc).store.put_done(
                "d" * 64, "v1", "text", facts={}, pages=[], file_id="file_quick", team="team_ops",
                actor="usr_priya", duration_ms=4200, at=datetime(2026, 12, 25, 12, 0, tzinfo=UTC),
            )  # fmt: skip
        [found] = (await listed(c, since="2026-12-01T00:00:00Z"))["data"]
    taken = datetime.fromisoformat(found["finishedAt"]) - datetime.fromisoformat(found["startedAt"])
    assert taken.total_seconds() == 4.2, found
    assert found["queuedAt"] == found["startedAt"], found


async def test_a_finished_reading_never_serves_one_instant_for_its_start_and_end(
    make: Make, engine: AsyncEngine
) -> None:
    """A text file is read in under a millisecond, and rows kept before start times were stored hold one instant
    with their duration beside it."""
    svc = make()
    at = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    async with svc.client as c:
        with isolation.tenant_wide("test: keep readings made at once", tenant_id=svc.tenant):
            for digest, took in (("e" * 64, 0), ("f" * 64, 4200)):
                await readings_of(svc).store.put_done(
                    digest, "v1", "text", facts={}, pages=[], file_id=f"file_{took}", team="team_ops",
                    actor="usr_priya", duration_ms=took, at=at,
                )  # fmt: skip
            async with isolation.isolated_tx(engine) as conn:
                t = documents_readings
                await conn.execute(sa.update(t).where(t.c.file_digest == "f" * 64).values(started_at=t.c.finished_at))
        found = (await listed(c, since="2026-12-01T00:00:00Z"))["data"]
        # Read again: the new start is after the finish the earlier attempt left, and is served as it is.
        again = at + timedelta(hours=1)
        with isolation.tenant_wide("test: start a kept reading again", tenant_id=svc.tenant):
            async with isolation.isolated_tx(engine) as conn:
                t = documents_readings
                changed = sa.update(t).where(t.c.file_digest == "e" * 64).values(status="reading", started_at=again)
                await conn.execute(changed)
        running = next(job for job in (await listed(c))["data"] if job["subject"]["id"] == "file_0")
    assert datetime.fromisoformat(running["startedAt"]) == again, running
    taken = {
        job["subject"]["id"]: datetime.fromisoformat(job["finishedAt"]) - datetime.fromisoformat(job["startedAt"])
        for job in found
    }
    assert 0 < taken["file_0"].total_seconds() < 1, found
    assert taken["file_4200"].total_seconds() == 4.2, found


async def test_another_teams_reading_is_not_listed(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    live, fid, wire = await lost_reading(make, monkeypatch, engine)
    async with live.client as c:
        await ended_failed(c, fid)
        [own] = (await listed(c))["data"]
        assert (own["subject"]["id"], own["teamId"], own["state"]) == (fid, "team_ops", "failed"), own
        theirs = await listed(c, RISK)
        assert (theirs["data"], theirs["pagination"]["total"], theirs["counts"]["byState"]) == ([], 0, {}), theirs
        opened = await c.get(f"/v1/jobs/{own['id']}", headers=RISK)
        retried = await c.post(f"/v1/jobs/{own['id']}/retry", headers=RISK)
        assert (opened.status_code, retried.status_code) == (404, 404), (opened.text, retried.text)
        assert NAME not in opened.text and NAME not in retried.text, (opened.text, retried.text)
        after = await listed(c)
    await readings_of(live).drain()
    job = await job_of(engine, live.tenant, READING)
    assert [j["state"] for j in after["data"]] == ["failed"] and job["status"] == FAILED, (after, job)
    assert wire.calls == [], "the other team's try again read the file"


async def test_trying_again_queues_the_reading_once(
    make: Make, monkeypatch: pytest.MonkeyPatch, engine: AsyncEngine
) -> None:
    live, fid, wire = await lost_reading(make, monkeypatch, engine, pages=2)
    readings = readings_of(live)

    async def not_yet(row: Any) -> None:
        return None

    async with live.client as c:
        await ended_failed(c, fid)
        [failed] = (await listed(c))["data"]
        assert (failed["state"], failed["canRetry"]) == ("failed", True), failed
        with monkeypatch.context() as held:
            held.setattr(readings, "_later", not_yet)  # every worker is busy: what is queued stays queued
            first = await c.post(f"/v1/jobs/{failed['id']}/retry", headers=OPS)
            assert first.status_code == 200, first.text
            waiting = first.json()["data"]
            assert (waiting["subject"]["id"], waiting["state"], waiting["stateReason"]) == (fid, "waiting", "worker"), (
                waiting
            )
            assert (waiting["error"], waiting["canRetry"]) == (None, False), waiting
            second = await c.post(f"/v1/jobs/{failed['id']}/retry", headers=OPS)
            assert second.status_code == 409, second.text
        await readings.jobs.pump()  # a worker is free
        await readings.drain()
        after = (await listed(c))["data"]
    # One reading, under the settings it was first asked with, read once: each page went to the model one time.
    assert sorted(page for page, _ in wire.calls) == [1, 2], wire.calls
    assert [(j["kind"], j["subject"]["id"], j["state"]) for j in after] == [("document_reading", fid, "done")], after
    assert after[0]["progress"] == {"done": 2, "total": 2, "unit": "pages"}, after
    job = await job_of(engine, live.tenant, READING)  # fails unless the tenant has exactly one reading job
    assert job["key"], job


async def test_an_extraction_and_a_split_are_listed_and_offer_no_retry_or_stop(make: Make) -> None:
    s = make(Edge(BODY, INITIAL), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(BODY, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        done = await settled(c, sid, all_read)
        assert all_read(done), done
        split = f"documents:split:{sid}"
        reads = {f"documents:extraction:{seg['extractionId']}" for seg in done["segments"] if seg["typeId"]}
        splits = (await listed(c, kind="packet_split"))["data"]
        extractions = (await listed(c, kind="document_extraction"))["data"]
        assert [(j["id"], j["kind"], j["state"]) for j in splits] == [(split, "packet_split", "done")], splits
        assert {j["id"] for j in extractions} == reads and len(reads) == len(KINDS), (extractions, reads)
        assert {(j["kind"], j["state"]) for j in extractions} == {("document_extraction", "done")}, extractions
        for j in (*splits, *extractions):
            assert j["subject"] == {"kind": "file", "id": fid, "name": "packet.pdf"}, j
            assert (j["teamId"], j["canRetry"], j["canCancel"]) == ("team_ops", False, False), j
        for job in (split, sorted(reads)[0]):
            again = await c.post(f"/v1/jobs/{job}/retry", headers=OPS)
            stop = await c.post(f"/v1/jobs/{job}/cancel", headers=OPS)
            assert (again.status_code, stop.status_code) == (409, 409), (job, again.text, stop.text)


async def test_every_teams_jobs_are_listed_only_by_who_reads_activity_in_every_team(make: Make) -> None:
    # A file no reader opens ends its reading failed inside the ask: a job with no job row.
    s = make(Models(), Floor())
    archive = b"PK\x03\x04 an archive"
    async with s.client as c:
        ours = await s.stored(archive, name="ours.zip", mime="application/octet-stream")
        theirs = await s.stored(archive, name="theirs.zip", mime="application/octet-stream", team="team_risk")
        for file_id, team in ((ours, OPS), (theirs, RISK)):
            asked = await c.post("/v1/documents/readings", json={"fileId": file_id}, headers=team)
            assert asked.status_code == 200 and asked.json()["data"]["status"] == "failed", asked.text
        # A builder holds activity.view in their own team only; the workspace's admin holds it in every team.
        refused = await c.get("/v1/jobs", params={"team": "all"}, headers=OPS)
        assert refused.status_code == 403, refused.text
        assert refused.json().get("data") is None and ".zip" not in refused.text, refused.text
        account_admin(s)
        page = await listed(c, team="all")
    assert {(j["subject"]["name"], j["teamId"]) for j in page["data"]} == {
        ("ours.zip", "team_ops"),
        ("theirs.zip", "team_risk"),
    }, page
    assert page["pagination"]["total"] == 2, page
