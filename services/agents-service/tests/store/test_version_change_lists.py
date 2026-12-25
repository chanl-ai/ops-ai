"""A version's change list names what differs from the version before it, whatever the saves in between did."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.skills import SkillRegistry
from ops_agents.store.widgets import WidgetRegistry
from ops_service_kit.http import Json
from ops_store import isolation

TEAM = "team_cards"


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


@pytest.fixture
def tenant() -> str:
    return f"t_{uuid4().hex[:10]}"


def _agent() -> Json:
    return {"name": f"Card desk {uuid4().hex[:6]}", "role": "Answers card questions", "model": "fast"}


def _skill() -> Json:
    tag = uuid4().hex[:6]
    return {"name": f"Refunds {tag}", "slug": f"refunds-{tag}", "instructions": "Refund in full.", "guardrails": []}


def _widget() -> Json:
    return {"name": f"Order card {uuid4().hex[:6]}", "useWhen": "An order is shown", "tree": {}, "sample": {}}


async def test_an_agent_change_made_and_undone_in_one_draft_lists_only_no_changes(
    engine: AsyncEngine, tenant: str
) -> None:
    agents = AgentRegistry(engine)
    with isolation.scope(tenant, TEAM):
        spec = _agent()
        aid = await agents.create(spec, by="builder", team_id=TEAM)
        await agents.publish(aid, 1, by="builder", review_id="r1")
        n = await agents.save(aid, {**spec, "modelSettings": {"temperature": 0.7}}, by="builder")
        await agents.save(aid, spec, by="builder")
        listed = (await agents.version(aid, n)).changes
    assert listed == ["No changes"]


async def test_a_skill_draft_lists_every_change_since_the_last_version_even_after_an_empty_save(
    engine: AsyncEngine, tenant: str
) -> None:
    skills = SkillRegistry(engine)
    with isolation.scope(tenant, TEAM):
        body = _skill()
        sid = await skills.create(body, owner_team=TEAM, team_id=TEAM, origin="team", by="builder", published=True)
        first: Json = {**body, "instructions": "Refund within 30 days."}
        second: Json = {**first, "guardrails": ["Never refund twice"]}
        n = await skills.save_draft(sid, first, by="builder", note="")
        await skills.save_draft(sid, second, by="builder", note="")
        await skills.save_draft(sid, second, by="builder", note="")
        saved = await skills.version(sid, n)
        assert saved is not None
        listed = saved.changes
    assert listed == ["Changed instructions", "Changed guardrails"]


async def test_a_widget_draft_lists_every_change_since_the_last_version_even_after_an_empty_save(
    engine: AsyncEngine, tenant: str
) -> None:
    widgets = WidgetRegistry(engine)
    wid = f"wd_{uuid4().hex[:8]}"
    with isolation.scope(tenant, TEAM):
        body = _widget()
        await widgets.create(wid, body, team_id=TEAM, by="builder")
        await widgets.publish(wid, 1, by="builder", review_id="r1")
        first: Json = {**body, "useWhen": "An order is shown with its items"}
        second: Json = {**first, "sample": {"total": 12}}
        n = await widgets.save_draft(wid, first, by="builder")
        await widgets.save_draft(wid, second, by="builder")
        await widgets.save_draft(wid, second, by="builder")
        saved = await widgets.version(wid, n)
        assert saved is not None
        listed = saved.changes
    assert listed == ["Changed use-when line", "Changed sample"]


async def test_an_agent_never_published_lists_only_created_after_edits(engine: AsyncEngine, tenant: str) -> None:
    agents = AgentRegistry(engine)
    with isolation.scope(tenant, TEAM):
        spec = _agent()
        aid = await agents.create(spec, by="builder", team_id=TEAM)
        n = await agents.save(aid, {**spec, "modelSettings": {"temperature": 0.7}}, by="builder")
        listed = (await agents.version(aid, n)).changes
    assert n == 1
    assert listed == ["Created"]
