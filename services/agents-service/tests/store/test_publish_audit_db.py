"""A publish and its audit entry on PostgreSQL and SQL Server, by failure mode: two reviewers decide one request at the
same moment and both are recorded; two publishes of one draft at the same moment both say they made it live; a version
goes live, or a web chat serves another one, though its entry could not be written."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api import engine_lifecycle
from ops_agents.api.deps import Runtime
from ops_agents.store import publish_log
from ops_agents.store.agent_registry import AgentRegistry, digest_of
from ops_agents.store.outbox import agents_outbox
from ops_agents.store.tenancy import SYSTEM_ROLE, current_tenant, tenant_scope
from ops_agents.store.widget_deployments import WidgetDeployments
from ops_store import isolation

from .test_publish_at_once import DONE_S, _queued  # pyright: ignore[reportPrivateUsage]
from .test_stale_saves import url  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)

TEAM = "team_ops"


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:  # noqa: F811
    e = create_async_engine(url)
    yield e
    await e.dispose()


async def _written(engine: AsyncEngine) -> list[tuple[str, dict[str, Any]]]:
    """Read as the relay does: the service's own role may write its outbox and not read it."""
    q = (
        sa.select(agents_outbox.c.actor, agents_outbox.c.payload)
        .where(agents_outbox.c.tenant_id == current_tenant())
        .order_by(agents_outbox.c.created_at)
    )
    async with isolation.system_tx(engine, "the test reads the entries", role=SYSTEM_ROLE) as c:
        rows = (await c.execute(q)).all()
    return [(str(actor), payload) for actor, payload in rows if "action" in payload]


async def _entries(engine: AsyncEngine) -> list[tuple[str, str]]:
    return [(actor, str(payload["action"])) for actor, payload in await _written(engine)]


async def _details(engine: AsyncEngine) -> list[dict[str, Any]]:
    return [payload["detail"] for _, payload in await _written(engine)]


async def test_two_reviewers_deciding_at_once_leave_one_decision(engine: AsyncEngine) -> None:
    reg = AgentRegistry(engine)
    with tenant_scope(tenant := f"t-{uuid4().hex[:8]}"), isolation.scope(tenant, TEAM):
        asked = await reg.open_request("workflow", "wf_1", 2, note="", by="p@x", body={}, approved=False)
        decided = await asyncio.gather(
            reg.decide_request(asked.id, "approved", "a@x", None),
            reg.decide_request(asked.id, "rejected", "b@x", "No limit"),
        )
        winner = ("a@x", "publish.approved") if decided[0] else ("b@x", "publish.rejected")
        assert sorted(decided) == [False, True]
        assert await _entries(engine) == [("p@x", "publish.requested"), winner]


async def test_two_publishes_of_one_draft_at_once_leave_one_entry(engine: AsyncEngine) -> None:
    rt = cast(Runtime, SimpleNamespace(db=engine))
    wid = f"loan_intake_{uuid4().hex[:8]}"
    d: dict[str, Any] = {"schemaVersion": 2, "id": wid, "name": "Loan intake", "nodes": [], "connections": {}}
    with tenant_scope(tenant := f"t-{uuid4().hex[:8]}"), isolation.scope(tenant, TEAM):
        await engine_lifecycle.definitions(rt).publish(
            wid, name="Loan intake", definition=d, digest=digest_of(d), now="n", by="p@x", team=TEAM
        )
        reg = AgentRegistry(engine)
        first, second = [
            await reg.open_request(engine_lifecycle.KIND, wid, 1, note="", by=by, body={}, approved=True)
            for by in ("p@x", "q@x")
        ]
        async with isolation.request_transaction():
            await engine_lifecycle.approve(rt, first, "p@x")
            # The other publish starts while the first is uncommitted, and waits for it.
            other = asyncio.create_task(engine_lifecycle.approve(rt, second, "q@x"))
            assert await _queued(engine, 1), "the second publish did not meet the first"
        await asyncio.wait_for(other, DONE_S)
        published = [(who, action) for who, action in await _entries(engine) if action == "publish.published"]
        assert published == [("p@x", "publish.published")]


async def test_a_version_whose_entry_cannot_be_written_does_not_go_live(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_: Any, **__: Any) -> str:
        raise RuntimeError("the outbox refused the entry")

    reg = AgentRegistry(engine)
    with tenant_scope(tenant := f"t-{uuid4().hex[:8]}"), isolation.scope(tenant, TEAM):
        aid = await reg.create({"name": "Payee checker", "role": "Checks"}, by="p@x", team_id=TEAM)
        chats, did = WidgetDeployments(engine), f"wd_{uuid4().hex[:8]}"
        chat = {"id": did, "team_id": TEAM, "name": "Branch chat", "agent_id": aid, "agent_version": 1, "paused": False}
        await chats.add(chat | {"origins": [], "created_by": "p@x", "created_at": "n", "updated_at": "n"})
        with monkeypatch.context() as broken:
            broken.setattr(publish_log, "record_audit", refuse)
            with pytest.raises(RuntimeError):
                await reg.publish(aid, 1, by="p@x", review_id="r1")
            with pytest.raises(RuntimeError):
                await chats.update(did, by="p@x", agent_version=None)
        assert (await chats.get(did) or {})["agent_version"] == 1
        assert (await reg.row(aid)).published_version is None
        await reg.publish(aid, 1, by="p@x", review_id="r1")
        assert (await reg.row(aid)).published_version == 1
        assert await _entries(engine) == [("p@x", "publish.published")]
        second = await reg.save(aid, {"name": "Payee checker", "role": "Checks payees"}, by="p@x")
        await reg.publish(aid, second, by="p@x", review_id="r2")
        assert (await _details(engine))[-1] == {
            "summary": "Published agent Payee checker v2, which replaced v1",
            "name": "Payee checker",
            "fromVersion": 1,
            "toVersion": 2,
            "reviewId": "r2",
        }
        await chats.update(did, by="p@x", agent_version=None, origins=["https://staff.example"])
        assert (await _details(engine))[-1]["summary"] == (
            "Changed web chat Branch chat: serves the latest version instead of v1; allowed on other websites"
        )
