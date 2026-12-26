"""Giving an agent "all team knowledge bases" leaves a record, by failure mode: the widest grant is turned on and the
audit log says nothing, or says it again on every later save. Through the real agent routes and database."""

from __future__ import annotations

# pyright: reportPrivateUsage=false
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.store.outbox import agents_outbox, outbox_relay
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_store.audit import AUDIT_EVENT
from ops_store.outbox import add
from ops_store.testing import send_all
from tests.api.test_agent_registry import _app
from tests.api.test_agent_spec import _apply, _new_agent, _ok
from tests.api.test_registry_tenant_pins import person, started, tenants
from tests.api.test_schedule_audit import Platform
from tests.saves import save_agent

# More than one pass of the relay takes.
OLDER_EVENTS = 25


async def hand_off(database_url: str) -> list[dict[str, Any]]:
    """Sends every unsent event of the outbox to a recording platform-service; returns the audit entries posted."""
    platform = Platform()
    engine = create_async_engine(database_url)
    await send_all(outbox_relay(engine, {"platform": platform}))
    await engine.dispose()
    return [body["payload"] for _, body, _, _ in platform.posted if body["name"] == AUDIT_EVENT]


async def test_turning_on_all_team_knowledge_bases_writes_one_audit_entry(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Wealth desk")
        on: dict[str, Any] = {**view["spec"], "collections": [], "allTeamKnowledgeBases": True}
        _ok(await _apply(client, who, view, on))
        view = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
        _ok(await _apply(client, who, view, {**view["spec"], "role": "Answers wealth questions"}))
        written = await hand_off(database_url)
    # The outbox is shared with every test on this database, so only this agent's entries are counted.
    ours = [p["detail"]["allTeamKnowledgeBases"] for p in written if p["targetId"] == view["agentId"]]
    assert ours == [True], written


async def test_the_audit_entry_is_sent_behind_more_older_unsent_events_than_one_pass_takes(database_url: str) -> None:
    """One outbox holds every tenant's entries and a pass takes the oldest of them: an entry written behind another
    tenant's backlog still reaches the audit log."""
    a, other = tenants()
    engine = create_async_engine(database_url)
    with tenant_scope(other):
        async with tenant_tx(engine) as c:
            for n in range(OLDER_EVENTS):
                older: dict[str, object] = {"targetId": f"older{n}", "detail": {}}
                await add(
                    c,
                    agents_outbox,
                    tenant_id=other,
                    team_id="team_ops",
                    name=AUDIT_EVENT,
                    key=f"older{n}",
                    payload=older,
                    now=1.0 + n / 100,
                )
    await engine.dispose()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Trust desk")
        _ok(await _apply(client, who, view, {**view["spec"], "collections": [], "allTeamKnowledgeBases": True}))
        # The hand-off sends the older events too, so none is left unsent for the tests after this one.
        written = await hand_off(database_url)
    ours = [p["detail"]["allTeamKnowledgeBases"] for p in written if p["targetId"] == view["agentId"]]
    assert ours == [True], f"the entry was not sent behind {OLDER_EVENTS} older events: {len(written)} sent"


# On SQLite, as the other discard tests: on PostgreSQL the discard route cannot delete eval runs.
async def test_discarding_a_draft_that_turned_the_grant_on_logs_that_it_ended(tmp_path: Path) -> None:
    """The draft's grant is gone with the draft; a log that only says "gave" reads as still held."""
    db = str(tmp_path / "db.sqlite")
    async with _app(db) as c:
        made = _ok(await c.post("/v1/agents", json={"name": "Claims desk", "role": "Answers"}), 201)
        aid = made["id"]
        _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}), 201)
        _ok(await save_agent(c, aid, {"collections": [], "allTeamKnowledgeBases": True}))
        _ok(await c.delete(f"/v1/agents/{aid}/draft"))
        platform = Platform()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        await outbox_relay(engine, {"platform": platform}).once()
        await engine.dispose()
    written = [body["payload"] for _, body, _, _ in platform.posted if body["name"] == "audit.recorded"]
    ours = [p["detail"]["allTeamKnowledgeBases"] for p in written if p["targetId"] == aid]
    assert sorted(ours) == [False, True], written
