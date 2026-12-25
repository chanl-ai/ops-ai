"""An access request reported by a tools-service that still names the asker as the event's actor, as one under way
during an upgrade does: the run must not start as them, or the decision of an asker outside the deciding team is
lost."""

from __future__ import annotations

from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_engine.worker import Worker

from ..conftest import signed_in
from .conftest import Gateway
from .test_engine_reviewed_write import REVIEWER, finish, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from .test_tool_access_workflow import ASKER, TEAM, members_only, payload, tools_service


async def test_a_request_that_names_its_asker_as_actor_is_still_applied(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    engine: AsyncEngine,
) -> None:
    client, worker = stack
    members_only(worker, engine)
    key = f"apr_{uuid4().hex[:10]}"
    body = {
        "name": "tool_access.requested",
        "key": key,
        "teamId": "team_ops",
        "actor": ASKER,
        "payload": payload(key) | {"requestedByEmail": ASKER},
    }
    r = await client.post("/v1/events", json=body, headers=tools_service())
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    ok = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER | TEAM)
    assert ok.status_code == 200, ok.text
    done = await finish(worker, client, run_id)
    assert (done["outcome"], len(gateway.decisions.applied)) == ("granted", 1), done


async def test_the_actor_is_the_asker_whoever_the_payload_names(
    stack: tuple[httpx.AsyncClient, Worker],  # noqa: F811
    gateway: Gateway,
    engine: AsyncEngine,
) -> None:
    client, worker = stack
    members_only(worker, engine)
    key = f"apr_{uuid4().hex[:10]}"
    body = {
        "name": "tool_access.requested",
        "key": key,
        "teamId": "team_ops",
        "actor": ASKER,
        "payload": payload(key) | {"requestedByEmail": "somebody.else@example.com"},
    }
    r = await client.post("/v1/events", json=body, headers=tools_service())
    [run_id] = r.json()["data"]["runIds"]
    assert (await finish(worker, client, run_id))["status"] == "waiting"
    own = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=signed_in(ASKER))
    assert own.status_code == 403, own.text
    ok = await client.post(f"/reviews/{run_id}/decision", json={"decision": "approve"}, headers=REVIEWER | TEAM)
    assert ok.status_code == 200, ok.text
