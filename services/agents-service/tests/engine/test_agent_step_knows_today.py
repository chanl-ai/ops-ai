"""The date an agent step is told, through the worker on PostgreSQL, by failure mode: a step stops for approval on one
day and is approved on the next; told the new day on its second pass, the model writes something else than the write
that was approved, so the approved write is held for a second approval.

The clock is `ops_agents.graphs.common.now_utc`, moved a day between the two passes. The model is faked at the HTTP
edge and writes the date it was told into its note, as a model does; the tools and the token mint, which sit behind the
gateway, are stand-ins. The step is the real agent port (`KernelAgents`) under the real worker."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, system_text, trailing_tool_results
from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.engine_agents import KernelAgents
from ops_agents.api.engine_resume import enqueue_resume
from ops_agents.graphs import common
from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.ports import EnginePorts
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.worker import Worker
from ops_service_kit.http import Json
from ops_service_kit.ids import new_id
from tests.conftest import SEED, model_on
from tests.engine.test_worker import (
    CountingTools,
    drain,
    engine,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    worker,
)
from tests.run_rows import write_run

DAY_ONE = datetime(2027, 1, 1, 2, 0, tzinfo=UTC)
DAY_TWO = datetime(2027, 1, 2, 2, 0, tzinfo=UTC)
TOLD_DAY_ONE = "Today is Friday, 1 January 2027 (UTC)."
NOTE = "add_customer_note"


def flow(agent_id: str) -> Any:
    return parse(
        {
            "schemaVersion": 2,
            "id": f"due_{uuid4().hex[:8]}",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
                {
                    "id": "act",
                    "type": "ops.ai.agent",
                    "typeVersion": 1,
                    "parameters": {"agent": agent_id, "prompt": "Note on the client's record that a review is due."},
                },
                {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "done"}},
                {"id": "failed", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "failed"}},
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "act", "port": "in"}},
                {"from": {"node": "act", "port": "ok"}, "to": {"node": "done", "port": "in"}},
                {"from": {"node": "act", "port": "error"}, "to": {"node": "failed", "port": "in"}},
            ],
        }
    )


class DatedNotes:
    """The model: it writes a note carrying the date its instructions give, then says so. Keeps each prompt it got."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def script(self, messages: list[Json], tools: list[Json]) -> Answer:
        prompt = system_text(messages)
        self.prompts.append(prompt)
        if trailing_tool_results(messages):
            return "The note is on the record."
        told = re.search(r"Today is [^.]*\.", prompt)
        text = f"Review due. {told.group(0) if told else 'No date was given.'}"
        return Reply(tool_calls=[ToolCall(NOTE, {"customerId": "CUS-1001", "text": text})])


class Notes:
    """The system the note is written to: each write that reached it, with the token it came with."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None]] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.sent.append((str(arguments.get("text")), approval_token))
        return ToolOutcome(True, {"id": "N-1"})


class OneWrite:
    async def operations(self) -> list[OperationRef]:
        schema = {"type": "object", "properties": {"customerId": {"type": "string"}, "text": {"type": "string"}}}
        return [OperationRef(NOTE, "Add a note to a customer", "write", schema, True, None, "Bank")]


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        return []


class Minter:
    async def mint(self, run_id: str, call: Json, approval: Json) -> str | None:
        return "tok"


async def test_a_step_approved_the_day_after_it_stopped_is_told_the_first_days_date_and_its_write_is_sent_once(
    engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [DAY_ONE]
    # raising=False: while the clock does not exist the test fails on the prompt it reads, not on this line.
    monkeypatch.setattr(common, "now_utc", lambda: now[0], raising=False)
    # The engine stamps a step's start with its own clock; both clocks tell the same time, as they do in a process.
    monkeypatch.setattr("ops_engine.store.steps.now_iso", lambda: now[0].isoformat().replace("+00:00", "Z"))
    tenant, model, notes = f"t-{uuid4().hex[:8]}", DatedNotes(), Notes()
    agent_id = f"ag_{uuid4().hex[:8]}"
    # The agent's own loop, one pass with no plan, so the turn stops at the write and nowhere before it.
    spec: Json = {
        "name": "Advisor",
        "role": "Keeps client records",
        "instructions": "",
        "toolIds": [NOTE],
        "specDocument": {"written": {"loop": {"kind": "single"}}},
    }
    ports = KernelPorts(model_on(model.script), notes, NoKnowledge())
    agents = KernelAgents(engine, load_catalog(SEED), ports, OneWrite(), "default", agent_loop=True, minter=Minter())  # type: ignore[arg-type]
    host = worker(engine, CountingTools(), InMemorySaver()).host
    w = Worker(replace(host, ports=EnginePorts(tools=CountingTools(), reviews=host.ports.reviews, agents=agents)))
    tx = EngineTransactions(engine)
    runs, due = RunStore(tx), flow(agent_id)
    with tenant_scope(tenant):
        await AgentRegistry(engine).create(spec, by="seed", team_id="team_a", agent_id=agent_id, published=True)
        version, _ = await DefinitionStore(tx).publish(
            due.id, name="Due", definition=due.wire(), digest=due.digest(), now="now", by="a@x", stage="live"
        )
        run_id = new_id("wfrun")
        row: dict[str, Any] = {"id": run_id, "team_id": "team_a", "workflow_id": due.id, "version": version}
        row |= {"digest": due.digest(), "run_key": run_id, "mode": "live", "created_by": "a@x", "input": {}}
        await write_run(tx, row)

    await drain(w)
    with tenant_scope(tenant):
        run = await runs.get(run_id) or {}
        assert (run["status"], notes.sent) == ("waiting", []), (run, notes.sent)
        first_pass = len(model.prompts)
        # Approved the next day, with the call the review held.
        now[0] = DAY_TWO
        held: Any = run["waiting"]["payload"]["call"]
        decision: dict[str, Any] = {"decision": "approved", "by": "m", "call": held, "approval": dict[str, Any]()}
        await enqueue_resume(engine, run_id, run["waiting"], decision)
        await runs.update(run_id, status="queued", waiting=None)
    await drain(w)
    with tenant_scope(tenant):
        run = await runs.get(run_id) or {}

    # The approved write is sent once with its token, and no second approval is asked.
    assert (run["status"], run.get("outcome")) == ("succeeded", "done"), run
    assert [token for _, token in notes.sent] == ["tok"], notes.sent
    # The second pass is the first day's turn run again: it is told the first day's date.
    second_pass = model.prompts[first_pass:]
    assert second_pass and all(TOLD_DAY_ONE in p for p in second_pass), [p[-120:] for p in second_pass]
    assert not any("2 January" in p for p in model.prompts), [p[-120:] for p in model.prompts]
