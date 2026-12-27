"""A member removed from a team is reported to the services that hold their records there, by failure mode:
the removal reports nothing, so tools-service keeps their own accounts on the team's apps; the report is written apart
from the removal, so one can commit without the other; and the relay sends it to a service that does not act on it, or
to none, or under another tenant or team than the removal's."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_platform.store.relay import SCOPES, platform_relay
from ops_platform.store.tables import platform_outbox

from .conftest import Platform, SignInRig
from .test_members import as_admin, join, member_rows


async def test_a_removal_reports_member_removed_with_the_person_and_team(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    builder = await join(platform, admin, "builder")
    [row] = await member_rows(platform, h, role="builder")
    r = await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [row["id"]]})
    assert r.json()["data"]["updated"] == [row["id"]], r.text
    async with platform.engine.connect() as c:
        found = (
            await c.execute(sa.select(platform_outbox).where(platform_outbox.c.tenant_id == admin.tenant_id))
        ).mappings()
        events = [dict(e) for e in found]
    assert [(e["name"], e["team_id"], e["payload"]) for e in events] == [
        ("member.removed", h["X-Team-Id"], {"personId": builder.user_id})
    ], events


class Client:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any], str, str]] = []

    async def post(self, path: str, body: dict[str, Any], *, tenant: str, team: str) -> dict[str, Any]:
        self.sent.append((path, body, tenant, team))
        return {}


async def test_the_relay_sends_each_event_to_the_services_that_act_on_it_in_its_tenant_and_team(
    engine: AsyncEngine,
) -> None:
    tools, agents = Client(), Client()
    send = platform_relay(engine, {"tools": tools, "agents": agents}).send
    body = {"name": "member.removed", "key": "mem_1:t", "teamId": "team_ops", "payload": {"personId": "usr_1"}}
    await send({"tenantId": "t_1", "body": body})
    await send({"tenantId": "t_1", "body": {**body, "name": "team.renamed"}})
    assert tools.sent == [("/v1/platform-events", body, "t_1", "team_ops")]
    assert agents.sent == []


async def test_an_ai_risk_review_request_starts_agents_services_review_workflow(engine: AsyncEngine) -> None:
    """Sent anywhere but agents-service's service events, no review reaches the Reviews queue and the project waits
    for good; the agents client's token must hold events:emit there, or agents-service answers 401."""
    tools, agents = Client(), Client()
    send = platform_relay(engine, {"tools": tools, "agents": agents}).send
    body = {"name": "risk_review.requested", "key": "rr_1", "teamId": "team_ops", "payload": {"reviewId": "rr_1"}}
    await send({"tenantId": "t_1", "body": body})
    assert agents.sent == [("/v1/events", body, "t_1", "team_ops")] and tools.sent == []
    assert "events:emit" in SCOPES["agents"]


async def test_the_relay_reads_the_outbox_as_this_service_and_delivers_the_removal(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    await join(platform, admin, "builder")
    [row] = await member_rows(platform, h, role="builder")
    await platform.public.post("/v1/settings/members/delete", headers=h, json={"ids": [row["id"]]})
    tools = Client()
    # Every due row, not one batch: other tests' events (each API key write is one) can fill the first.
    relay, delivered = platform_relay(platform.engine, {"tools": tools}), 0
    while sent := await relay.once():
        delivered += sent
    assert delivered >= 1 and [s[1]["name"] for s in tools.sent if s[2] == admin.tenant_id] == ["member.removed"]


async def created(rig: SignInRig) -> set[str]:
    async with rig.engine.connect() as c:
        q = sa.select(platform_outbox.c.team_id).where(
            platform_outbox.c.tenant_id == rig.tenant, platform_outbox.c.name == "team.created"
        )
        return {str(t) for t in (await c.execute(q)).scalars()}


async def test_a_new_team_reports_team_created_in_the_transaction_that_makes_it(signin: SignInRig) -> None:
    # PV2: each service writes the new team's defaults when it hears this; the relay sends it to tools-service
    # and agents-service.
    before = await created(signin)
    lead = f"lead@{signin.zone}"
    await signin.person(lead)
    made = await signin.public.post(
        "/v1/settings/teams", json={"name": "Claims desk", "admin": lead}, headers=signin.admin
    )
    assert made.status_code == 201, made.text
    team = str(made.json()["data"]["id"])
    assert await created(signin) - before == {team}
    tools, agents = Client(), Client()
    send = platform_relay(signin.engine, {"tools": tools, "agents": agents}).send
    await send({"tenantId": signin.tenant, "body": {"name": "team.created", "key": team, "teamId": team}})
    assert [s[3] for s in tools.sent] == [team] and [s[3] for s in agents.sent] == [team]
