"""Whether the work a chat hands on, to a helper agent or a workflow, reaches the tool gateway as test or as live, which
picks the app account it uses, by failure mode: a helper's change is made in the other kind once it is approved, also
when its approval is renewed; a helper that another process goes on with takes the other kind, or one made before
threads kept their kind does; a test chat's helper counts as a task the agent did; and a workflow is started in the
other kind, or takes it after its review. tools-service is faked at its HTTP edge."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.api import child_runs
from ops_agents.api.sweeper import sweep_once
from ops_agents.store.graphs import StoredThread, graph_threads
from ops_agents.store.leases import db_now, thread_leases
from ops_engine.store.tables import engine_runs
from ops_service_kit.settings import Settings
from tests.api.test_action_roles import REVIEWER
from tests.api.test_team_default_agent import URL, ask, say
from tests.api.test_whom_a_tool_call_acts_for import (
    READ,
    REFUND_CHECK,
    WRITE,
    Tools,
    _auth,  # pyright: ignore[reportPrivateUsage]
)
from tests.conftest import SEED, FakeGraphModels, empty_engine, started
from tests.engine.test_lifecycle_rights import ADMIN
from tests.saves import save_agent

ASKED, HELPER = "ag_branch", "ag_dispute"
WRITTEN, APPROVED = "request_document", "approval of request_document"


class Office:
    """agents-service on one database and one checkpoint store, started again as a restart does."""

    def __init__(self, engine: AsyncEngine, url: str) -> None:
        self.engine, self.settings = engine, Settings(database_url=url, seed_dir=SEED)
        self.saver, self.tools = InMemorySaver(), Tools()
        # What stands before the tools service's answer, for a test that acts while a call is under way.
        self.held: Callable[[httpx.Request], Awaitable[httpx.Response]] | None = None

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        return await self.held(request) if self.held else self.tools.handler(request)

    def open(self) -> Any:
        gateway = httpx.AsyncClient(transport=httpx.MockTransport(self._answer), base_url="http://tools")
        auth = _auth(self.settings)
        return started(
            self.engine, self.settings, FakeGraphModels(), checkpointer=self.saver, gateway=gateway, auth=auth
        )


@pytest.fixture
async def office(database_url: str) -> AsyncIterator[Office]:
    async with empty_engine(database_url) as engine:
        yield Office(engine, database_url)


async def live_or_test_chat(c: AsyncClient, kind: str) -> str:
    """A chat of `kind` with the team's default agent, which may ask every other agent of the team."""
    assert (await c.put(URL, json={"agentId": ASKED}, headers=ADMIN)).status_code == 200
    body: dict[str, Any] = {"agentId": ASKED, "kbIds": [], "test": kind == "test"}
    made = await c.post("/v1/chat/threads", json=body, headers=ADMIN)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def _approve(c: AsyncClient, thread: str) -> None:
    decided = await c.post(f"/reviews/{thread}/decision", json={"decision": "approved"}, headers=REVIEWER)
    assert decided.status_code == 200, decided.text


async def children(app: FastAPI, parent: str, graph: str = "agent_wrapper") -> list[StoredThread]:
    return [t for t in await app.state.runtime.graph_store.thread_rows(graph) if t.parent_thread_id == parent]


def hold(app: FastAPI, agent: str, tool: str) -> None:
    catalog = app.state.runtime.catalog
    at = next(i for i, a in enumerate(catalog.agents) if a.id == agent)
    catalog.agents[at] = catalog.agents[at].model_copy(update={"tools": [*catalog.agents[at].tools, tool]})


@pytest.mark.parametrize("renewed", [False, True], ids=["in time", "renewed"])
@pytest.mark.parametrize("kind", ["test", "live"])
async def test_a_helpers_approved_change_is_of_its_chats_kind_and_made_once(
    office: Office, kind: str, renewed: bool
) -> None:
    async with office.open() as (_, c):
        thread = await live_or_test_chat(c, kind)
        await say(c, thread, ask(HELPER, WRITE), ADMIN)
        assert office.tools.kinds == [], "the helper's change waits for its review"
    # Decided on a service started since, with nothing of the asking turn in memory.
    async with office.open() as (_, c):
        office.tools.late = int(renewed)
        await _approve(c, thread)
        once = [(APPROVED, kind), (WRITTEN, kind)]
        assert office.tools.kinds == (once * 2 if renewed else once)
        # The same answer again, as a page that lost the first one sends it.
        await _approve(c, thread)
        assert office.tools.kinds == (once * 2 if renewed else once), "one decision makes one change"
        # The helper's thread is a task it did only when the chat is not a test, in the list and on its own page.
        listed = (await c.get("/v1/agents", params={"ids": HELPER}, headers=ADMIN)).json()["data"]["data"]
        own = (await c.get(f"/v1/agents/{HELPER}", headers=ADMIN)).json()["data"]
        done = int(kind == "live")
        assert ([a["tasks24h"] for a in listed], own["tasks24h"]) == ([done], done)


@pytest.mark.parametrize(
    ("chat", "row", "kind"),
    [
        ("test", "as it is", "test"),
        ("live", "as it is", "live"),
        ("test", "from before", "test"),
        ("live", "from before", "live"),
        ("live", "from before, its chat gone", "test"),
    ],
)
async def test_a_helper_another_process_goes_on_with_keeps_its_chats_kind(
    office: Office, chat: str, row: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def dies(*_: Any, **__: Any) -> AsyncIterator[Any]:
        """The process ends as the helper's run starts: its lease and journal stay, with no checkpoint."""
        for nothing in ():
            yield nothing

    async with office.open() as (app, c):
        thread = await live_or_test_chat(c, chat)
        with monkeypatch.context() as cut:
            cut.setattr(child_runs, "execute", dies)
            await say(c, thread, ask(HELPER, READ), ADMIN)
        [helper] = await children(app, thread)
        assert office.tools.kinds == [], "the helper had not started"
    t = graph_threads
    async with office.engine.begin() as conn:
        if row != "as it is":
            meta = {k: v for k, v in helper.meta_object().items() if k != "environment"}
            await conn.execute(t.update().where(t.c.id == helper.id).values(meta=meta))
        if row.endswith("gone"):
            await conn.execute(t.update().where(t.c.id == helper.id).values(parent_thread_id="th_gone"))
        lease = thread_leases.c.thread_id == helper.id
        await conn.execute(thread_leases.update().where(lease).values(expires_at=db_now(office.engine) - 1))
    async with office.open() as (app, _):
        assert len(await sweep_once(app.state.runtime)) == 1, "the helper's run was not taken over"
    assert office.tools.kinds == [("lookup_customer", kind)]


@pytest.mark.parametrize("by", [ASKED, HELPER], ids=["the chat's agent", "its helper"])
@pytest.mark.parametrize("kind", ["test", "live"])
async def test_a_workflow_run_started_from_a_chat_is_of_the_chats_kind(
    office: Office, kind: str, by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    start = "Start workflow refund_check: a refund of 250 for C-1042"
    async with office.open() as (app, c):
        definition = REFUND_CHECK.read_text().replace("get_customer", "lookup_customer")
        saved = await c.post("/v1/workflows/definitions", json={"yaml": definition}, headers=ADMIN)
        assert saved.status_code == 201, saved.text
        live = await c.post("/v1/workflows/definitions/refund_check/publish-requests", json={}, headers=ADMIN)
        assert live.status_code == 201, live.text
        # A test chat runs the saved agent, a live one the published agent the catalogue holds.
        held = (await c.get(f"/v1/agents/{ASKED}", headers=ADMIN)).json()["data"]["toolIds"]
        if by == ASKED:
            kept = await save_agent(c, ASKED, {"toolIds": [*held, "workflow:refund_check"]}, headers=ADMIN)
            assert kept.status_code == 200, kept.text
        hold(app, by, "workflow:refund_check")
        thread = await live_or_test_chat(c, kind)
        await say(c, thread, start if by == ASKED else ask(HELPER, start), ADMIN)
        async with office.engine.connect() as conn:
            runs = (await conn.execute(engine_runs.select())).all()
        assert [(r.workflow_id, r.mode, r.chat_id) for r in runs] == [("refund_check", kind, thread)]


@pytest.mark.parametrize("kind", ["test", "live"])
async def test_a_workflow_a_helper_started_goes_on_in_the_chats_kind_after_its_review(
    office: Office, kind: str
) -> None:
    start = "Start workflow dispute_email: I was charged twice for order 4411 and want the second charge reversed."
    async with office.open() as (app, c):
        thread = await live_or_test_chat(c, kind)
        await say(c, thread, ask(HELPER, start), ADMIN)
        [helper] = await children(app, thread)
        [case] = await children(app, helper.id, "dispute_email")
        before = list(office.tools.kinds)
        assert {k for _, k in before} <= {kind}, before
    async with office.open() as (_, c):
        await _approve(c, case.id)
        after = office.tools.kinds[len(before) :]
        assert after == [("approval of send_reply", kind), ("send_reply", kind)], after
