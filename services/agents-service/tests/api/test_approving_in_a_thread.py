"""Two people approving a held call in a thread, on PostgreSQL and SQL Server, by failure mode: each
round is approved on its own; the last approver can approve again when the gateway was away; and a second press while
the first is being sent says so."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any, TypedDict, cast

import pytest
from httpx import AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import interrupt
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api.deps import Runtime
from ops_agents.api.timers import TimerPoller
from ops_agents.graphs.sla import HumanSettings, review_loop
from ops_agents.store import reviews as review_store
from ops_agents.store.reviews import ReviewStore
from ops_policy import input_hash
from ops_service_kit.errors import ServiceUnavailable
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.conftest import SEED, FakeGraphModels, emptied, sse_events, started, step_up

JANE, LEE = "j.richardson@harborpine.example", "lee@harborpine.example"
HOLD = {"tool": "place_wire_hold", "input": {"wire_id": "W-88213", "hours": 24}, "step": "case:hold"}


class Asked(TypedDict, total=False):
    decision: dict[str, Any]


class Mint:
    """The gateway's approval tokens: `away` answers fail first, then `gate` holds the first token until it opens."""

    def __init__(self) -> None:
        self.away, self.gate = 0, asyncio.Event()
        self.waiting = asyncio.Event()
        self.hold_first = False

    async def approval(self, ask: Any) -> str:
        if self.away:
            self.away -= 1
            raise ServiceUnavailable("The tool gateway did not answer.")
        if self.hold_first:
            self.hold_first = False
            self.waiting.set()
            await self.gate.wait()
        return "token"


def asks_until_approved(settings: HumanSettings | None = None) -> Any:
    """A graph that holds one call for approval and asks again, for the same call, until it is approved. With
    `settings` its step has a time limit, after which it asks another group."""

    async def ask(state: Asked) -> Asked:
        review: Any = {"kind": "review", "node": "ask", "call": HOLD}
        return {"decision": review_loop(review, settings, interrupt) if settings else interrupt(review)}

    def next_step(state: Asked) -> str:
        return END if state.get("decision", {}).get("decision") == "approved" else "ask"

    g = StateGraph(Asked)
    g.add_node("ask", ask)  # pyright: ignore[reportUnknownMemberType]
    g.add_edge(START, "ask")
    g.add_conditional_edges("ask", next_step, ["ask", END])  # pyright: ignore[reportUnknownMemberType]
    return g.compile(checkpointer=InMemorySaver())  # pyright: ignore[reportUnknownMemberType]


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


class Desk:
    """A thread waiting for two people to approve HOLD."""

    def __init__(self, client: AsyncClient, mint: Mint, rt: Runtime) -> None:
        self.client, self.mint, self.rt, self.thread = client, mint, rt, ""

    async def ask(self, settings: HumanSettings | None = None) -> None:
        self.rt.graphs["asks_until_approved"] = asks_until_approved(settings)
        made = await self.client.post("/v1/threads", json={"graph": "asks_until_approved", "metadata": {}})
        assert made.status_code == 201, made.text
        self.thread = str(made.json()["data"]["threadId"])
        paused = await self.client.post(f"/v1/threads/{self.thread}/runs/stream", json={"input": {}})
        assert sse_events(paused.text)[-1]["data"] == {"status": "interrupted"}, paused.text

    async def decide(self, person: str, decision: str = "approved") -> Response:
        body = {"decision": decision, "stepUpToken": await step_up(self.client, person)}
        return await self.client.post(f"/reviews/{self.thread}/decision", json=body, headers={"X-Dev-User": person})

    async def status(self, person: str, decision: str = "approved") -> str:
        r = await self.decide(person, decision)
        assert r.status_code == 200, r.text
        return str(r.json()["data"]["status"])


@pytest.fixture
async def desk(url: str) -> AsyncIterator[Desk]:
    engine = create_async_engine(url)
    try:
        if engine.dialect.name == "postgresql":
            await emptied(engine)
        settings = Settings(database_url=url, seed_dir=SEED, timer_poll_seconds=0)
        async with started(engine, settings, FakeGraphModels()) as (app, c):
            rt, mint = cast(Runtime, app.state.runtime), Mint()
            rt.gateway, rt.approvals = True, cast(Any, mint)
            desk = Desk(c, mint, rt)
            await desk.ask()
            yield desk
    finally:
        await engine.dispose()


async def test_each_round_of_a_review_counts_its_own_approvals(desk: Desk) -> None:
    assert await desk.status(JANE) == "in_review"
    desk.mint.away = 1
    assert (await desk.decide(LEE)).status_code == 503
    await desk.status(JANE, "rejected")
    review = (await desk.client.get(f"/reviews/{desk.thread}")).json()["data"]
    assert (review["status"], review["approvals"]) == ("pending", []), review
    assert await desk.status(LEE) == "in_review"
    assert await desk.status(JANE) == "approved"


async def test_a_round_asked_after_a_time_limit_is_approved_on_its_own(desk: Desk) -> None:
    if desk.rt.db.dialect.name != "postgresql":
        pytest.skip("a thread's timers need PostgreSQL")
    await desk.ask(HumanSettings(sla="1s", escalateTo="supervisors"))
    assert await desk.status(JANE) == "in_review"
    await asyncio.sleep(1.1)
    assert len(await TimerPoller(desk.rt).poll_once()) == 1
    assert await desk.status(LEE) == "in_review"
    assert await desk.status(JANE) == "approved"


async def test_an_approval_from_before_the_round_is_not_one_of_its_own(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as earlier:
        earlier.setattr(review_store, "now_iso", lambda: "2026-01-05T09:00:00.000Z")
        saved = await ReviewStore(desk.rt.db).approve(
            desk.thread, str(HOLD["step"]), JANE, input_hash(cast(Any, HOLD["input"])), needed=2
        )
    assert saved == [JANE]
    assert await desk.status(LEE) == "in_review"
    assert await desk.status(JANE) == "approved"


async def test_the_last_approver_can_approve_again_when_the_gateway_was_away(desk: Desk) -> None:
    assert await desk.status(JANE) == "in_review"
    desk.mint.away = 1
    assert (await desk.decide(LEE)).status_code == 503
    assert await desk.status(LEE) == "approved"


async def test_a_second_press_while_the_first_is_sent_says_so(desk: Desk) -> None:
    assert await desk.status(JANE) == "in_review"
    desk.mint.hold_first = True
    first = asyncio.create_task(desk.decide(LEE))
    await asyncio.wait_for(desk.mint.waiting.wait(), 30)
    assert await desk.status(LEE) == "approved"
    desk.mint.gate.set()
    late = await first
    assert (late.status_code, late.json()["error"]["code"]) == (409, "run_active"), late.text
    assert late.json()["error"]["message"] == "This decision is already being sent."
    runs = (await desk.client.get(f"/v1/threads/{desk.thread}/runs")).json()["data"]
    assert [r["kind"] for r in runs] == ["input", "resume"], runs
