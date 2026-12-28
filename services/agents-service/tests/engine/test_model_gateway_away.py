"""A service a step calls is away for a moment, by failure mode: the step takes its error port at once, so the run goes
down its error path although the service is back a few seconds later; a turn that wrote before the model went away
writes again under another key; and an outage that outlasts every pass leaves the run Stuck although its workflow says
where a failed step goes. On PostgreSQL with the real worker and the real agent and AI step ports; the model is a
script behind the HTTP edge, which refuses the connection while it is away."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agent_kernel.models import ModelsServiceModels
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import (
    Answer,
    Reply,
    ScriptedModel,
    Structured,
    ToolCall,
    tool_names,
    trailing_tool_results,
)
from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.engine_agents import KernelAgents
from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.tenancy import tenant_scope
from ops_engine.ports import ToolResult, outside_call
from ops_engine.worker import MAX_PASSES
from ops_identity import ServiceUnreachable
from ops_service_kit.http import Json
from tests.conftest import SEED
from tests.engine.answer_flows import due_now, end, graph, run_of
from tests.engine.review_flows import paused
from tests.engine.test_agent_step_knows_today import Notes, OneWrite, approve, start
from tests.engine.test_worker import (
    CountingTools,
    drain,
    engine,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

NOTE = "add_customer_note"
STEPS: dict[str, tuple[str, dict[str, Any]]] = {
    "agent": ("ops.ai.agent", {"prompt": "Note that a review is due."}),
    "ai": ("ops.ai.summarise", {"text": "$.input.name"}),
    "tool": ("ops.action.tool", {"operation": "get_customer", "input": {"customerId": "C-1"}}),
}


class Gateway(httpx2.AsyncBaseTransport):
    """The model gateway: it answers `answers` calls, then refuses every connection until `away` is False."""

    def __init__(self, answers: int) -> None:
        self.model, self.answers, self.away = ScriptedModel(self.script), answers, True

    def script(self, messages: list[Json], tools: list[Json]) -> Answer:
        if NOTE in tool_names(tools):
            wrote = trailing_tool_results(messages)
            return "Noted." if wrote else Reply(tool_calls=[ToolCall(NOTE, {"customerId": "C-1", "text": "Due"})])
        return Structured({"summary": "A refund is asked for."})

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.away and len(self.model.requests) >= self.answers:
            raise httpx2.ConnectError("connection refused")
        return await self.model.handle_async_request(request)


class Tools(CountingTools):
    """The tool gateway for the agent's note and for the tool step's read, which is away as long as the model's."""

    def __init__(self, gateway: Gateway) -> None:
        super().__init__()
        self.gateway = gateway

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        with outside_call():
            if self.gateway.away:
                raise ServiceUnreachable("tools-service is restarting")
        return await super().call(operation, input, key, generation, token)

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append(key)
        return ToolOutcome(True, {"id": "N-1"})

    async def operations(self) -> list[OperationRef]:
        given: Json = {"type": "object", "properties": {"customerId": {"type": "string"}, "text": {"type": "string"}}}
        return [OperationRef(NOTE, "Adds a note", "write", given, False, None, "Bank")]


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        return []


async def met(
    db: AsyncEngine, kind: str, gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, Any, Tools]:
    """A run whose step `act` is of `kind`, after the pass that met the outage."""

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr("ops_engine.compiler.sleep", no_wait)
    tenant, agent, tools = f"t-{uuid4().hex[:8]}", f"ag_{uuid4().hex[:8]}", Tools(gateway)
    http = httpx2.AsyncClient(transport=gateway)
    model = ModelsServiceModels("http://models", "mk", http_client=http).model_for("scripted")
    agents = KernelAgents(
        db, load_catalog(SEED), KernelPorts(model, tools, NoKnowledge()), tools, "default", agent_loop=True
    )  # type: ignore[arg-type]
    with tenant_scope(tenant):
        # The agent's own loop, one pass with no plan, so the turn's first call is its write.
        loop: Json = {"written": {"loop": {"kind": "single"}}}
        spec: Json = {
            "name": "Notes",
            "role": "Writes notes",
            "instructions": "",
            "toolIds": [NOTE],
            "specDocument": loop,
        }
        await AgentRegistry(db).create(spec, by="a@x", team_id="team_a", agent_id=agent, published=True)
    step, params = STEPS[kind]
    flow = graph(
        f"away_{kind}",
        {
            "act": (step, params | ({"agent": agent} if kind == "agent" else {})),
            "done": end("done"),
            "failed": end("failed"),
        },
        ("start", "payload", "act"),
        ("act", "ok", "done"),
        ("act", "error", "failed"),
    )
    _, run_id, _, w = await paused(db, flow, tenant=tenant, agents=agents, prompts=agents, tools=tools)
    return tenant, run_id, w, tools


@pytest.mark.parametrize("kind", list(STEPS))
async def test_a_step_whose_service_is_away_goes_on_once_it_is_back(
    engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    gateway = Gateway(answers=1 if kind == "agent" else 0)
    tenant, run_id, w, tools = await met(engine, kind, gateway, monkeypatch)
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("queued", None), run
    gateway.away = False
    await due_now(engine, tenant, run_id, "start")
    await drain(w)
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "done"), run
    if kind == "agent":
        # The turn that ran again asks for the same write under the same key, which the tool gateway runs once.
        assert len(tools.calls) > 1 and len(set(tools.calls)) == 1, tools.calls


async def test_an_outage_that_outlasts_every_pass_takes_the_steps_error_port(
    engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, run_id, w, _ = await met(engine, "ai", Gateway(answers=0), monkeypatch)
    for _ in range(MAX_PASSES - 1):
        assert (await run_of(engine, tenant, run_id))["status"] == "queued"
        await due_now(engine, tenant, run_id, "start")
        await drain(w)
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "failed"), run


async def test_a_decision_stands_when_the_model_is_away_for_the_turn_after_it(
    engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, notes = Gateway(answers=1), Notes()
    gateway.away = False

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if gateway.away:
            raise httpx2.ConnectError("connection refused")
        return gateway.script(messages, tools)

    w, runs, tenant, run_id = await start(engine, script, notes, OneWrite())
    await drain(w)
    gateway.away = True
    run = await approve(engine, w, runs, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("queued", None), run
    # Still away for a whole pass more, whose second try reads the same decision.
    await due_now(engine, tenant, run_id, "resume")
    await drain(w)
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["waiting"]) == ("queued", None), run
    gateway.away = False
    await due_now(engine, tenant, run_id, "resume")
    await drain(w)
    run = await run_of(engine, tenant, run_id)
    assert (run["status"], run["outcome"], notes.sent) == ("succeeded", "done", [("Due", "tok")]), run
