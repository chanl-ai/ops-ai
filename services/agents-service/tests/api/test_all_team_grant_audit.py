"""Giving an agent "all team knowledge bases" leaves a record, by failure mode: the widest grant is turned on and the
audit log says nothing, or says it again on every later save. Through the real agent routes and database."""

from __future__ import annotations

# pyright: reportPrivateUsage=false
from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.store.outbox import outbox_relay
from tests.api.test_agent_spec import _apply, _new_agent, _ok
from tests.api.test_registry_tenant_pins import person, started, tenants
from tests.api.test_schedule_audit import Platform


async def test_turning_on_all_team_knowledge_bases_writes_one_audit_entry(database_url: str) -> None:
    a, _ = tenants()
    async with started(database_url) as (client, _rt):
        who = person(a)
        view = await _new_agent(client, who, "Wealth desk")
        on: dict[str, Any] = {**view["spec"], "collections": [], "allTeamKnowledgeBases": True}
        _ok(await _apply(client, who, view, on))
        view = _ok(await client.get(f"/v1/agents/{view['agentId']}/spec", headers=who))
        _ok(await _apply(client, who, view, {**view["spec"], "role": "Answers wealth questions"}))
        platform = Platform()
        engine = create_async_engine(database_url)
        await outbox_relay(engine, {"platform": platform}).once()
        await engine.dispose()
    written = [body["payload"] for _, body, _, _ in platform.posted if body["name"] == "audit.recorded"]
    assert [p["targetId"] for p in written] == [view["agentId"]], written
