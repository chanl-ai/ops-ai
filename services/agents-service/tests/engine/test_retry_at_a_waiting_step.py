"""Retry and redrive of a Stuck run, through the worker on both databases. What must hold: a step with no answer goes
on waiting, with the time limit it had; an answer already given is used, also when the pass that carried it failed; a
step whose child runs have ended goes on; and a run moves onto the live version only when that version kept every step
the run cannot do again."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api import engine_reviews
from ops_agents.api.engine_host import rounds
from ops_agents.api.engine_resume import enqueue_resume
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import WorkflowDefinition, changed_since, parse
from ops_engine.ports import Access, AgentPort, AgentRequest, AgentResult, EnginePorts, StartedRun, ToolResult
from ops_engine.store import DefinitionStore, RunStore, StepsChangedError
from ops_engine.store.runs import Repin
from ops_engine.store.tables import engine_runs, engine_work
from ops_engine.worker import Worker
from ops_policy import input_hash
from ops_service_kit.ids import new_id
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_action_roles import stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_agent_step_reviews import FLOW as HELD_WRITE
from tests.engine.test_agent_step_reviews import TwoHeldWrites
from tests.engine.test_lifecycle_rights import BUILDER, TENANT
from tests.engine.test_worker import BASIC, CountingTools, drain, worker
from tests.run_rows import write_run

HOUR = 3600


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


def one_step(type_: str, parameters: dict[str, Any], ports: dict[str, str]) -> WorkflowDefinition:
    """Start, the step `held`, and one End per port, named by its outcome."""
    ends = [
        {"id": outcome, "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": outcome}}
        for outcome in ports.values()
    ]
    return parse(
        {
            "schemaVersion": 2,
            "id": "held_step",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {"id": "held", "type": type_, "typeVersion": 1, "parameters": parameters},
                *ends,
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "held", "port": "in"}},
                *(
                    {"from": {"node": "held", "port": port}, "to": {"node": outcome, "port": "in"}}
                    for port, outcome in ports.items()
                ),
            ],
        }
    )


ASK = one_step(
    "ops.flow.ask",
    {"prompt": "Is the refund right?", "timeoutSeconds": HOUR},
    {"replied": "answered", "timedOut": "late"},
)
WAIT_FOR = one_step(
    "ops.flow.waitFor",
    {"event": "extraction.finished", "key": "k-1", "timeoutSeconds": HOUR},
    {"ok": "answered", "timeout": "late"},
)
WAIT = one_step("ops.flow.wait", {"seconds": HOUR}, {"out": "answered"})
CHILDREN = one_step("ops.action.workflow", {"workflow": "case", "wait": True}, {"done": "answered", "error": "refused"})


class OneChild:
    """The runs a step started: one, whose status a test sets."""

    status = "running"
    begun = False

    async def start(self, *_: Any, **__: Any) -> StartedRun:
        self.begun = True
        return StartedRun("wfrun_child", True)

    async def children(self, *_: Any, **__: Any) -> list[dict[str, Any]]:
        child = {"index": 0, "runId": "wfrun_child", "status": self.status, "outcome": None, "output": None}
        return [child] if self.begun else []


class Lookup(CountingTools):
    """A read; or once `running` is set, a write the gateway is still running, and has done when it is False."""

    running: bool | None = None

    async def access(self, operation: str) -> Access:
        return "read" if self.running is None else "write"

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        if self.running:
            return ToolResult(False, pending=True)
        return await super().call(operation, input, key, generation, token)

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return None if self.running is None else ToolResult(not self.running, {"id": "C-1"}, pending=self.running)


class OneNote:
    """An agent's turn that sends one note, which needs no approval, and ends."""

    sent = 0

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.sent += 1
        return AgentResult(True, {"done": True}, text="Noted.")


class Held:
    """A run on `flow` that its worker has left waiting, then set aside as Stuck with its work rows."""

    def __init__(
        self,
        db: AsyncEngine,
        flow: WorkflowDefinition,
        tenant: str = "",
        team: str = "team_a",
        agents: AgentPort | None = None,
    ) -> None:
        self.db, self.flow, self.team, self.id = db, flow, team, new_id("wfrun")
        self.tenant = tenant or f"t-{uuid4().hex[:8]}"
        self.runs = RunStore(EngineTransactions(db))
        host = worker(db, CountingTools(), InMemorySaver()).host
        self.child, self.tools = OneChild(), Lookup()
        agents = agents or TwoHeldWrites()
        ports = EnginePorts(tools=self.tools, reviews=host.ports.reviews, agents=agents, runs=self.child)
        self.worker = Worker(replace(host, ports=ports, review_opened=rounds(db)))

    async def start(self, status: str = "waiting") -> dict[str, Any]:
        tx, flow = EngineTransactions(self.db), self.flow
        with tenant_scope(self.tenant):
            version, _ = await DefinitionStore(tx).publish(
                flow.id, name="Held", definition=flow.wire(), digest=flow.digest(), now="now", by="a@x", stage="live"
            )
            row: dict[str, Any] = {"id": self.id, "team_id": self.team, "workflow_id": flow.id, "version": version}
            row |= {"digest": flow.digest(), "run_key": self.id, "mode": "live", "created_by": "a@x"}
            await write_run(tx, row | {"input": {"customerId": "C-1", "amount": 250}})
        run = await self.go_on()
        assert run["status"] == status, run
        return run

    async def go_on(self) -> dict[str, Any]:
        await drain(self.worker)
        with tenant_scope(self.tenant):
            return await self.runs.get(self.id) or {}

    async def set_aside(self, **run: Any) -> None:
        r, w = engine_runs, engine_work
        stuck = r.update().where(r.c.id == self.id).values(status="stuck", error="Set aside.", **run)
        work = w.update().where(w.c.run_id == self.id, w.c.status == "queued").values(status="stuck", attempts=4)
        # In the run's tenant: SQL Server's row policies hide every row from a connection that names none.
        with tenant_scope(self.tenant):
            async with EngineTransactions(self.db).tenant_tx() as c:
                assert (await c.execute(stuck)).rowcount == 1, "the run was not set aside"
                await c.execute(work)

    async def set_work(self, kind: str, **values: Any) -> None:
        """Writes `values` on the run's work rows of one kind."""
        w = engine_work
        with tenant_scope(self.tenant):
            async with EngineTransactions(self.db).tenant_tx() as c:
                q = w.update().where(w.c.run_id == self.id, w.c.kind == kind).values(**values)
                assert (await c.execute(q)).rowcount, f"the run has no {kind} row"

    async def answer(self, waiting: dict[str, Any], resume: dict[str, Any]) -> bool:
        with tenant_scope(self.tenant):
            return (await enqueue_resume(self.db, self.id, waiting, resume))[1]

    async def onto(self, newer: WorkflowDefinition) -> None:
        """Redrives the run onto `newer`, published as the live version."""
        tx = EngineTransactions(self.db)
        with tenant_scope(self.tenant):
            version, _ = await DefinitionStore(tx).publish(
                newer.id, name="Held", definition=newer.wire(), digest=newer.digest(), now="now", by="a@x", stage="live"
            )
            rerun = frozenset(changed_since(self.flow, newer))
            nodes = frozenset(n.id for n in newer.nodes)
            onto = Repin(version, newer.digest(), rerun, nodes, newer.wires())
            _, changed = await self.runs.redrive(self.id, onto=onto)
        assert changed

    async def time_limits(self) -> list[float]:
        """When each time limit still queued for the run is due."""
        w = engine_work
        q = sa.select(w.c.available_at).where(w.c.run_id == self.id, w.c.kind == "timeout", w.c.status == "queued")
        with tenant_scope(self.tenant):
            async with EngineTransactions(self.db).tenant_tx() as c:
                return [float(x) for x in (await c.execute(q)).scalars()]


@pytest.mark.parametrize(
    ("flow", "by"),
    [
        pytest.param(ASK, "retry", id="ask"),
        pytest.param(ASK, "redrive", id="ask-redriven"),
        pytest.param(WAIT_FOR, "retry", id="wait-for"),
        pytest.param(WAIT, "retry", id="wait"),
        pytest.param(HELD_WRITE, "retry", id="agent-write"),
        pytest.param(BASIC, "retry", id="review"),
    ],
)
async def test_a_step_that_waits_goes_on_waiting_after_a_retry(
    engine: AsyncEngine,
    flow: WorkflowDefinition,
    by: str,
) -> None:
    held = Held(engine, flow)
    before, limits = await held.start(), await held.time_limits()
    await held.set_aside()
    with tenant_scope(held.tenant):
        _, changed = await getattr(held.runs, by)(held.id)
    assert changed
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("waiting", None), after
    assert after["waiting"]["node"] == before["waiting"]["node"], after["waiting"]
    assert await held.time_limits() == limits, "the step's own time limit was lost or moved"


@pytest.mark.parametrize("kept", [True, False], ids=["failed-before-the-step", "failed-in-the-step"])
async def test_a_decision_whose_pass_failed_is_applied_by_a_retry(
    engine: AsyncEngine,
    kept: bool,
) -> None:
    # The worker clears the run's wait when it starts the pass, so the run row names no step after a failure in it.
    held = Held(engine, BASIC)
    run = await held.start()
    with tenant_scope(held.tenant):
        await enqueue_resume(engine, held.id, run["waiting"], {"decision": "approved", "by": "m@x"})
    await held.set_aside(**({} if kept else {"waiting": None}))
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "approved"), after


async def test_a_run_whose_child_runs_ended_goes_on_after_a_retry(engine: AsyncEngine) -> None:
    held = Held(engine, CHILDREN)
    await held.start()
    held.child.status = "succeeded"
    await held.set_aside()
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "answered"), after


async def test_the_bulk_action_leaves_a_step_with_no_answer_waiting(
    stack: tuple[AsyncClient, AsyncEngine],  # noqa: F811
) -> None:
    client, db = stack
    held = Held(db, ASK, TENANT, "team_ops")
    await held.start()
    limits = await held.time_limits()
    await held.set_aside()
    body = {"action": "redrive", "filter": {"workflowId": ASK.id}}
    r = await client.post("/v1/runs/bulk", json=body, headers=BUILDER)
    assert r.status_code == 200 and r.json()["data"]["changed"] == [held.id], r.text
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("waiting", None), after
    assert await held.time_limits() == limits, "the step's own time limit was lost or moved"


def changed(flow: WorkflowDefinition, node: str, **parameters: Any) -> WorkflowDefinition:
    """`flow` with other parameters on one step."""
    wire = flow.wire()
    for n in wire["nodes"]:
        if n["id"] == node:
            n["parameters"] = {**n["parameters"], **parameters}
    return parse(wire)


EXPIRES = changed(BASIC, "review", onTimeout="expire", slaHours=1, remindEveryHours=2)
YES = {"decision": "approved", "by": "m@x"}


@pytest.mark.parametrize(
    ("flow", "given", "ends"),
    [pytest.param(ASK, {"text": "Yes"}, "answered", id="ask"), pytest.param(EXPIRES, YES, "approved", id="review")],
)
async def test_an_answer_given_in_time_wins_over_a_time_limit_that_passed_since(
    engine: AsyncEngine, flow: WorkflowDefinition, given: dict[str, Any], ends: str
) -> None:
    held = Held(engine, flow)
    run = await held.start()
    assert await held.answer(run["waiting"], given)
    await held.set_aside()
    # Both are due by now, the answer's row the later of the two: it was put back once.
    await held.set_work("timeout", available_at=0.0)
    await held.set_work("resume", available_at=1.0)
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert after["outcome"] == ends, after


def two_reviews(id_: str, wires: list[tuple[str, str, str]]) -> WorkflowDefinition:
    """The reviews `one` and `two`, wired as given, a Set step `fields` where a wire names it, and the End `done`."""
    review = {"type": "ops.flow.humanReview", "typeVersion": 1}
    nodes: list[dict[str, Any]] = [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
        {"id": "one", **review, "parameters": {"title": "First look"}},
        {"id": "two", **review, "parameters": {"title": "Second look"}},
        {"id": "fields", "type": "ops.data.set", "typeVersion": 1, "parameters": {"values": {"a": "b"}}},
        {"id": "both", "type": "ops.flow.join", "typeVersion": 1, "parameters": {}},
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "done"}},
    ]
    named = {n for a, _, b in wires for n in (a, b)}
    return parse(
        {
            "schemaVersion": 2,
            "id": id_,
            "nodes": [n for n in nodes if n["id"] in named],
            "connections": [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in wires],
        }
    )


SIDE_BY_SIDE = two_reviews(
    "side_by_side",
    [
        ("start", "payload", "one"),
        ("start", "payload", "two"),
        ("one", "approve", "both"),
        ("two", "approve", "both"),
        ("both", "out", "done"),
    ],
)
BESIDE = [
    ("start", "payload", "one"),
    ("start", "payload", "fields"),
    ("one", "approve", "both"),
    ("both", "out", "done"),
]


@pytest.mark.parametrize(
    ("flow", "answers", "newer"),
    [
        pytest.param(EXPIRES, 0, changed(EXPIRES, "review", title="Second look"), id="waiting"),
        pytest.param(EXPIRES, 1, changed(EXPIRES, "review", title="Second look"), id="answered"),
        pytest.param(
            SIDE_BY_SIDE,
            0,
            {a: changed(SIDE_BY_SIDE, b, title="Another look") for a, b in (("one", "two"), ("two", "one"))},
            id="on-another-branch",
        ),
        pytest.param(HELD_WRITE, 0, changed(HELD_WRITE, "act", prompt="Freeze it."), id="held-write"),
        pytest.param(
            two_reviews("beside", [*BESIDE, ("fields", "out", "both")]),
            0,
            two_reviews("beside", [w for w in BESIDE if "fields" not in w]),
            id="finished-step-removed",
        ),
        pytest.param(
            two_reviews("beside", [*BESIDE, ("fields", "out", "both")]),
            0,
            two_reviews("beside", [*BESIDE, ("fields", "out", "two"), ("two", "approve", "both")]),
            id="review-added-behind-a-waiting-run",
        ),
    ],
)
async def test_a_run_is_not_moved_onto_a_version_that_changed_what_it_cannot_do_again(
    engine: AsyncEngine,
    flow: WorkflowDefinition,
    answers: int,
    newer: WorkflowDefinition | dict[str, WorkflowDefinition],
) -> None:
    held = Held(engine, flow)
    waiting = (await held.start())["waiting"]
    if answers:
        assert await held.answer(waiting, YES)
    await held.set_aside()
    with pytest.raises(StepsChangedError):
        await held.onto(newer[waiting["node"]] if isinstance(newer, dict) else newer)
    with tenant_scope(held.tenant):
        kept = await held.runs.get(held.id) or {}
        assert (kept["status"], kept["version"], kept["waiting"]) == ("stuck", 1, waiting), kept
        # What was asked, and an answer given to it, still hold on the version the run is on.
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert after["status"] == ("succeeded" if flow is EXPIRES and answers else "waiting"), after


async def set_aside_at_no_step(held: Held, *, started: bool = False) -> None:
    """Sets the run aside at its lookup, before the gateway has an answer: a run that waits at no step."""
    held.tools.running = True
    run = await held.go_on() if started else await held.start("queued")
    assert run["status"] == "queued" and not run["waiting"], run
    await held.set_aside()
    held.tools.running = False


@pytest.mark.parametrize("again", [False, True], ids=["redriven", "stuck-again-and-retried"])
async def test_a_run_that_waits_at_no_step_starts_over_on_the_new_version(engine: AsyncEngine, again: bool) -> None:
    held = Held(engine, BASIC)
    await set_aside_at_no_step(held)
    # The run is past this step: only a start from the beginning reads the new amount.
    await held.onto(changed(BASIC, "fields", values={"customer": "$.input.customerId", "amount": 5}))
    if again:
        await held.set_aside()
        with tenant_scope(held.tenant):
            await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"], after["version"]) == ("succeeded", "small", 2), after


def on_to_lookup(flow: WorkflowDefinition, node: str) -> WorkflowDefinition:
    """`flow` with a Set step `fields` and a lookup between `node` and the End its first port leads to, whose output is
    what `fields` set."""
    wire = flow.wire()
    leaves = next(c for c in wire["connections"] if c["from"]["node"] == node)
    end = leaves["to"]["node"]
    leaves["to"]["node"] = "fields"
    for n in wire["nodes"]:
        if n["id"] == end:
            n["parameters"] = {**n["parameters"], "output": "$.nodes.fields.out.a"}
    wire["nodes"] += [
        {"id": "fields", "type": "ops.data.set", "typeVersion": 1, "parameters": {"values": {"a": "old"}}},
        {"id": "read", "type": "ops.action.tool", "typeVersion": 1, "parameters": {"operation": "get_customer"}},
    ]
    wire["connections"] += [
        {"from": {"node": "fields", "port": "out"}, "to": {"node": "read", "port": "in"}},
        {"from": {"node": "read", "port": "ok"}, "to": {"node": end, "port": "in"}},
    ]
    return parse(wire)


@pytest.mark.parametrize("decided", [True, False], ids=["decided", "asked-by-a-run-that-failed"])
async def test_a_run_is_not_moved_onto_a_version_that_changed_an_agent_step_that_sent_a_write(
    engine: AsyncEngine, decided: bool
) -> None:
    flow = on_to_lookup(HELD_WRITE, "act")
    held = Held(engine, flow)
    waiting = (await held.start())["waiting"]
    if decided:
        assert await held.answer(waiting, YES)
        assert await held.answer((await held.go_on())["waiting"], YES)
        await set_aside_at_no_step(held, started=True)
    else:
        with tenant_scope(held.tenant):
            await held.runs.update(held.id, status="failed", waiting=None)
    with pytest.raises(StepsChangedError):
        await held.onto(changed(flow, "act", prompt="Freeze it."))


@pytest.mark.parametrize("status", ["stuck", "failed"])
async def test_a_finished_agent_step_the_live_version_changed_runs_again_only_on_a_failed_run(
    engine: AsyncEngine, status: str
) -> None:
    flow, agents = on_to_lookup(HELD_WRITE, "act"), OneNote()
    newer = changed(flow, "act", prompt="Freeze it.")
    held = Held(engine, flow, agents=agents)
    await set_aside_at_no_step(held)
    if status == "failed":
        with tenant_scope(held.tenant):
            await held.runs.update(held.id, status="failed")
        await held.onto(newer)
    else:
        with pytest.raises(StepsChangedError):
            await held.onto(newer)
        with tenant_scope(held.tenant):
            await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "done"), after
    assert (after["version"], agents.sent) == ((2, 2) if status == "failed" else (1, 1)), after


@pytest.mark.parametrize("wait", [WAIT_FOR, CHILDREN], ids=["wait-for", "child-runs"])
async def test_a_wait_that_ended_stays_ended_when_a_later_step_changed(
    engine: AsyncEngine, wait: WorkflowDefinition
) -> None:
    flow = on_to_lookup(wait, "held")
    held = Held(engine, flow)
    waiting = (await held.start())["waiting"]
    if wait is CHILDREN:
        held.child.status = "succeeded"
        await held.set_aside()
        with tenant_scope(held.tenant):
            await held.runs.retry(held.id)
    else:
        assert await held.answer(waiting, {"event": {"status": "done"}})
    await set_aside_at_no_step(held, started=True)
    # The pass that carried the answer is due before the redrive's own row.
    await held.set_work("resume", available_at=0.0)
    await held.onto(changed(flow, "fields", values={"a": "new"}))
    after = await held.go_on()
    assert (after["status"], after["outcome"], after["output"]) == ("succeeded", "answered", "new"), after


async def test_a_wait_the_new_version_changed_is_waited_for_again(engine: AsyncEngine) -> None:
    flow = on_to_lookup(WAIT_FOR, "held")
    held = Held(engine, flow)
    assert await held.answer((await held.start())["waiting"], {"event": {"status": "done"}})
    await set_aside_at_no_step(held, started=True)
    await held.onto(changed(flow, "held", key="k-2"))
    waiting = (await held.go_on())["waiting"]
    assert waiting and waiting["payload"]["key"] == "k-2", waiting
    assert len(await held.time_limits()) == 1, "the step waits again with no time limit"
    assert await held.answer(waiting, {"event": {"status": "done"}}), "the new event was taken for the old one"
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "answered"), after


async def test_a_step_the_new_version_kept_takes_the_answer_it_was_given(engine: AsyncEngine) -> None:
    held = Held(engine, EXPIRES)
    assert await held.answer((await held.start())["waiting"], YES)
    await held.set_aside()
    await held.onto(changed(EXPIRES, "approved", outcome="approved_after_change"))
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "approved_after_change"), after


async def test_an_answer_that_arrives_during_a_retry_is_kept(engine: AsyncEngine) -> None:
    held = Held(engine, ASK)
    waiting = (await held.start())["waiting"]
    await held.set_aside()

    arrived: list[bool] = []

    class Connection:
        """A connection on which the answer arrives once the queued work has been read."""

        def __init__(self, conn: Any) -> None:
            self.conn = conn

        async def execute(self, q: Any) -> Any:
            found = await self.conn.execute(q)
            if isinstance(q, sa.Select) and engine_work in q.get_final_froms() and not arrived:
                arrived.append(await held.answer(waiting, {"text": "Yes"}))
            return found

    class Between(EngineTransactions):
        @asynccontextmanager
        async def arriving(self) -> AsyncGenerator[Any]:
            async with self.tx() as c:
                yield Connection(c)

        def tenant_tx(self) -> Any:
            return self.arriving()

    with tenant_scope(held.tenant):
        await RunStore(Between(engine)).retry(held.id)
    assert arrived == [True]
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "answered"), after


async def test_an_answer_the_run_went_stuck_with_outlives_the_time_limit(engine: AsyncEngine) -> None:
    held = Held(engine, EXPIRES)
    assert await held.answer((await held.start())["waiting"], YES)
    await held.set_aside(waiting=None)
    # The pass that carried the answer failed; the time limit was never set aside and falls due while the run is Stuck.
    await held.set_work("timeout", status="queued", available_at=0.0)
    stuck = await held.go_on()
    assert (stuck["status"], stuck["outcome"]) == ("stuck", None), stuck
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "approved"), after


async def test_a_wake_queued_before_an_upgrade_answers_no_step(engine: AsyncEngine) -> None:
    held = Held(engine, ASK)
    waiting = (await held.start())["waiting"]
    limits = await held.time_limits()
    wake = {"resume": {"retry": True}, "node": waiting["node"], "iteration": waiting["iteration"]}
    with tenant_scope(held.tenant):
        await held.worker.queue.enqueue(held.id, "resume", f"retry:{held.id}:then", wake)
        await held.runs.update(held.id, status="queued")
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("waiting", None), after
    assert await held.time_limits() == limits


async def test_a_rejected_write_asked_again_by_a_redrive_needs_both_approvals_again(engine: AsyncEngine) -> None:
    held = Held(engine, changed(HELD_WRITE, "failed", result="failed"))

    async def approve(waiting: dict[str, Any], person: str) -> list[str] | None:
        call, review = waiting["payload"]["call"], engine_reviews.step_id({"id": held.id}, waiting["payload"])
        with tenant_scope(held.tenant):
            return await ReviewStore(engine).approve(
                held.id, call["step"], person, input_hash(call["input"]), needed=2, team_id=held.team, review=review
            )

    first = (await held.start())["waiting"]
    assert await approve(first, "ana@x") == ["ana@x"]
    assert await approve(first, "ben@x") == ["ana@x", "ben@x"]
    assert await held.answer(first, {"decision": "rejected", "by": "m@x"})
    assert (await held.go_on())["status"] == "failed"
    with tenant_scope(held.tenant):
        await held.runs.redrive(held.id)
    second = (await held.go_on())["waiting"]
    assert second and second["payload"]["call"] == first["payload"]["call"], second
    assert await approve(second, "ben@x") == ["ben@x"], "an approval of the rejected asking counted"
    assert await approve(second, "ana@x") == ["ben@x", "ana@x"]


async def test_a_reminder_goes_back_and_an_old_wake_does_not(engine: AsyncEngine) -> None:
    held = Held(engine, EXPIRES)
    waiting = (await held.start())["waiting"]
    assert await held.answer(waiting, {"retry": True})
    await held.set_aside()
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("waiting", None), after
    with tenant_scope(held.tenant):
        open_ = [w["kind"] for w in await held.runs.work(held.id) if w["status"] == "queued"]
    assert sorted(open_) == ["remind", "timeout"], open_


async def test_a_second_retry_wakes_a_step_whose_child_runs_ended(engine: AsyncEngine) -> None:
    held = Held(engine, CHILDREN)
    await held.start()
    held.child.status = "succeeded"
    await held.set_aside()
    with tenant_scope(held.tenant):
        await held.runs.retry(held.id)
        # The pass that carried the wake failed: it had cleared the run's wait.
        await held.set_aside(waiting=None)
        await held.runs.retry(held.id)
    after = await held.go_on()
    assert (after["status"], after["outcome"]) == ("succeeded", "answered"), after


def asks_in_turn() -> WorkflowDefinition:
    """The questions `one` and `two`, asked in turn until one of them goes unanswered."""
    ask = {"type": "ops.flow.ask", "typeVersion": 1, "parameters": {"prompt": "Right?", "timeoutSeconds": HOUR}}
    end = {"type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "late"}}
    wires = [("start", "payload", "one"), ("one", "replied", "two"), ("two", "replied", "one")]
    wires += [(node, "timedOut", "late") for node in ("one", "two")]
    return parse(
        {
            "schemaVersion": 2,
            "id": "asks_in_turn",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {"id": "one", **ask},
                {"id": "two", **ask},
                {"id": "late", **end},
            ],
            "connections": [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in wires],
        }
    )


async def test_a_time_limit_that_passed_refuses_no_answer_to_another_step_or_a_later_pass(engine: AsyncEngine) -> None:
    held, w = Held(engine, asks_in_turn()), engine_work
    waiting = (await held.start())["waiting"]
    for step in (("one", 1), ("two", 1), ("one", 2)):
        assert (waiting["node"], waiting["iteration"]) == step, waiting
        assert await held.answer(waiting, {"text": "Yes"})
        waiting = (await held.go_on())["waiting"]
        # The limit of the step just answered passes, and no worker comes to it.
        limits = sa.select(w.c.id, w.c.payload).where(w.c.run_id == held.id, w.c.kind == "timeout")
        with tenant_scope(held.tenant):
            async with EngineTransactions(engine).tenant_tx() as c:
                for row in (await c.execute(limits)).all():
                    if (row.payload["node"], row.payload["iteration"]) == step:
                        await c.execute(w.update().where(w.c.id == row.id).values(payload={**row.payload, "due": 0.0}))
    assert (waiting["node"], waiting["iteration"]) == ("two", 2), waiting
