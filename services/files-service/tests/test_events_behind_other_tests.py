"""A read request's event in an outbox that already holds other tenants' unsent events, by failure mode: the
event is never handed to agents-service because the relay's pass was filled by older events, so the read the person
asked for does not start."""

from __future__ import annotations

import time
import uuid

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_files.store.files import service_outbox
from ops_store.outbox import add
from tests import test_api
from tests.test_api import OPS, Client, _data, _upload  # pyright: ignore[reportPrivateUsage]
from tests.test_file_events import Agents, events, hand_off

client = test_api.client

# More than one pass of the relay takes.
OLDER_EVENTS = 25


async def test_a_read_request_reaches_agents_behind_another_tenants_unsent_events(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    other = f"t_{uuid.uuid4().hex[:10]}"
    an_hour_ago = time.time() - 3600
    async with engine.begin() as conn:
        for n in range(OLDER_EVENTS):
            await add(
                conn,
                service_outbox,
                tenant_id=other,
                team_id="team_ops",
                name="file.deleted",
                key=f"file_{n}",
                payload={"fileId": f"file_{n}"},
                now=an_hour_ago + n,
            )
    waiting = await events(engine, other)
    assert len(waiting) == OLDER_EVENTS and all(e["sent_at"] is None for e in waiting), waiting

    async with client() as c:
        ticket = await _upload(c)
        fid = _data(await c.post(f"/v1/files/uploads/{ticket['fileId']}/complete", headers=OPS))["file"]["id"]
        ask = {"read": "propose", "hint": "a supplier invoice", "maxPages": 4}
        posted = await c.post(f"/v1/files/{fid}/read-requests", json=ask, headers={**OPS, "Idempotency-Key": "b1"})
        agents = Agents()
        await hand_off(engine, agents)
    assert posted.status_code == 202, posted.text
    [ours] = await events(engine, tenant)
    assert ours["event_key"] == _data(posted)["key"], ours

    sent = [e for e in agents.sent if e["key"] == _data(posted)["key"]]
    assert len(sent) == 1, f"the read request's event was not handed off: {len(agents.sent)} older events were"
    payload = sent[0]["payload"]
    assert (payload["fileId"], payload["read"], payload["maxPages"]) == (fid, "propose", 4), payload
