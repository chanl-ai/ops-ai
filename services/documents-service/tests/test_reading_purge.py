"""A team that deletes a file and uploads the same bytes again gets a fresh reading every time: the purge takes the
reading's job with it, and a new reading starts its job's tries afresh, so no earlier life counts against it.

The seam is the readings route with the job loop of the process's lifespan, and the purge a deleted file's workflow
calls (`Readings.purge`)."""

from __future__ import annotations

import pytest

from ops_documents import readings as readings_module
from ops_documents.files import Who
from ops_store import isolation

from .conftest import OPS, Make
from .test_extractions import NOTICE, Floor, Models
from .test_reading_jobs import readings_of

TEAM = "team_ops"
# More uploads than a reading's try limit (readings.MAX_TRIES).
UPLOADS = readings_module.MAX_TRIES + 2


@pytest.mark.lifespan_supervisor
async def test_the_same_bytes_uploaded_again_after_each_purge_are_read_every_time(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readings_module, "SYNC_BYTES", 10)  # read by the job loop
    s = make(Models(), Floor())
    states: list[str] = []
    async with s.client as c, s.app.router.lifespan_context(s.app):
        for _ in range(UPLOADS):
            fid = await s.stored(NOTICE)
            asked = await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
            assert asked.status_code in (200, 202), asked.text
            await readings_of(s).drain()
            got = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
            states.append(got["status"])
            with isolation.scope(s.tenant, TEAM):
                assert await readings_of(s).purge(Who(tenant_id=s.tenant, team=TEAM, actor="x"), fid) == 1
    assert states == ["done"] * UPLOADS, f"each upload's reading after a purge: {states}"
