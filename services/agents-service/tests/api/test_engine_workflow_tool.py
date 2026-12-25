"""A v2 workflow called as an agent's tool, by failure mode: a run still going after the wait is shown as failed, or
read by the model as finished; a timed pause is announced as a review; a run that failed reads as still going; the
wait leaves the reply no time and the run id is lost; arguments the workflow's input schema refuses start a run, or fail
the turn instead of telling the agent which field is wrong."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import fields
from pathlib import Path
from typing import Any, cast

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.types import TurnRequest
from ops_agents.api import child_runs
from ops_agents.api.app import create_app
from ops_agents.api.child_runs import ChildRuns
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_runs import WorkflowStarts
from ops_agents.store.base import metadata
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.definition import WorkflowDefinition
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.store import metadata as engine_metadata
from ops_engine.store.tables import engine_runs
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model
from tests.engine.test_wait_and_reminders import REVIEW, flow, wait
from tests.engine.test_worker import CountingTools, drain, worker

BASIC = Path(__file__).parents[1] / "fixtures" / "engine" / "basic.yaml"


@pytest.fixture
async def stack() -> AsyncIterator[tuple[AsyncClient, Runtime]]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client, cast(Runtime, app.state.runtime)


async def test_a_run_no_worker_finished_in_time_is_not_reported_as_done(
    stack: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, rt = stack
    assert (await client.post("/v1/workflows/definitions", json={"yaml": BASIC.read_text()})).status_code == 201
    # A saved version is a draft; dev auto-approve takes it live, as a reviewer's approval would.
    published = await client.post("/v1/workflows/definitions/refund_check/publish-requests", json={})
    assert published.status_code == 201 and published.json()["data"]["status"] == "approved", published.text
    parent = (await client.post("/v1/threads", json={"graph": "agent_wrapper", "metadata": {}})).json()["data"]
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.3)
    with tenant_scope(LOCAL_TENANT):
        outcome = await ChildRuns(rt).run(
            workflow="refund_check",
            arguments={"customerId": "C-1", "amount": 250},
            key="turn_1:call_1",
            parent_thread_id=parent["threadId"],
            parent_run_id=None,
        )
    assert outcome.output["status"] == "queued" and isinstance(outcome.output["runId"], str), outcome.output
    # Still going is not a failed call, and carries nothing that reads as a result.
    assert outcome.ok is True, outcome.output
    assert "error" not in outcome.output and "outcome" not in outcome.output, outcome.output
    told = str(outcome.for_model).lower()
    assert "still going" in told and "no result" in told, outcome.for_model


async def publish(rt: Runtime, definition: WorkflowDefinition) -> None:
    with tenant_scope(LOCAL_TENANT):
        await DefinitionStore(EngineTransactions(rt.db)).publish(
            definition.id,
            name=definition.id,
            definition=definition.wire(),
            digest=definition.digest(),
            now="now",
            by="a@x",
            stage="live",
        )


async def call_with_a_worker(
    rt: Runtime, monkeypatch: pytest.MonkeyPatch, definition: WorkflowDefinition, *, key: str
) -> ToolOutcome:
    """Publishes `definition` and calls it as a tool; a worker takes the run, and the runs it starts, as far as they go
    inside the wait."""
    await publish(rt, definition)
    started = child_runs.start_run

    async def start_then_work(*args: Any, **kwargs: Any) -> Any:
        made = await started(*args, **kwargs)
        tx, w = EngineTransactions(rt.db), worker(rt.db, CountingTools(), InMemorySaver())
        w.host.ports.runs = WorkflowStarts(RunStore(tx), DefinitionStore(tx))
        await drain(w)
        return made

    with monkeypatch.context() as patched:
        patched.setattr(child_runs, "start_run", start_then_work)
        patched.setattr(child_runs, "ENGINE_WAIT_SECONDS", 2.0)
        with tenant_scope(LOCAL_TENANT):
            return await ChildRuns(rt).run(
                workflow=definition.id, arguments={}, key=key, parent_thread_id="th_none", parent_run_id=None
            )


async def test_a_timed_wait_is_not_announced_as_a_review_and_a_review_is(
    stack: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, rt = stack
    timed_flow = flow("timed_pause", wait(seconds=600), {"out": "done"})
    timed = await call_with_a_worker(rt, monkeypatch, timed_flow, key="turn_2:call_1")
    assert timed.ok is True, timed.output
    assert (timed.output["status"], timed.output.get("waitingFor")) == ("waiting", "time"), timed.output
    assert "reviewId" not in timed.output, timed.output

    review = flow("checked_pause", REVIEW, {"approve": "ok", "reject": "no"})
    checked = await call_with_a_worker(rt, monkeypatch, review, key="turn_2:call_2")
    assert checked.ok is True and checked.output["status"] == "waiting_review", checked.output
    assert str(checked.output.get("reviewId", "")).startswith(checked.output["runId"]), checked.output

    # A retried turn calls with the same key: it meets the run it started.
    again = await call_with_a_worker(rt, monkeypatch, review, key="turn_2:call_2")
    assert again.output["runId"] == checked.output["runId"], again.output
    async with rt.db.connect() as c:
        assert len((await c.execute(engine_runs.select())).all()) == 2


async def test_a_run_that_fails_inside_the_wait_is_a_failed_call_with_its_error(
    stack: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, rt = stack
    ending = {"outcome": "declined", "result": "failed"}
    declined = {"id": "declined", "type": "ops.flow.end", "typeVersion": 1, "parameters": ending}
    outcome = await call_with_a_worker(rt, monkeypatch, flow("declining", declined, {}), key="turn_3:call_1")
    assert outcome.output["status"] == "failed", outcome.output
    assert outcome.ok is False and outcome.output["error"], outcome.output
    assert "outcome" not in outcome.output, outcome.output


def test_the_wait_leaves_the_reply_time_to_answer_with_the_run_id() -> None:
    reply_limit = next(f.default for f in fields(TurnRequest) if f.name == "deadline_seconds")
    assert isinstance(reply_limit, float)
    # The model is called before and after the tool inside the same limit: at least 90 seconds are left for that.
    assert reply_limit - child_runs.ENGINE_WAIT_SECONDS >= 90, (reply_limit, child_runs.ENGINE_WAIT_SECONDS)


async def test_arguments_the_input_schema_refuses_start_no_run_and_tell_the_agent_the_field(
    stack: tuple[AsyncClient, Runtime],
) -> None:
    client, rt = stack
    schema = "{type: object, required: [amount], properties: {amount: {type: number, title: Amount}}}"
    typed = BASIC.read_text().replace("name: Request}", f"name: Request, parameters: {{inputSchema: {schema}}}}}")
    assert "inputSchema" in typed
    assert (await client.post("/v1/workflows/definitions", json={"yaml": typed})).status_code == 201
    published = await client.post("/v1/workflows/definitions/refund_check/publish-requests", json={})
    assert published.status_code == 201 and published.json()["data"]["status"] == "approved", published.text
    parent = (await client.post("/v1/threads", json={"graph": "agent_wrapper", "metadata": {}})).json()["data"]
    with tenant_scope(LOCAL_TENANT):
        outcome = await ChildRuns(rt).run(
            workflow="refund_check",
            arguments={"customerId": "C-1", "amount": "a lot"},
            key="turn_1:call_2",
            parent_thread_id=parent["threadId"],
            parent_run_id=None,
        )
    assert outcome.ok is False, outcome.output
    assert outcome.output["code"] == "invalid_input" and "Amount" in outcome.output["error"], outcome.output
    assert outcome.output["details"]["path"] == "amount", outcome.output
    async with rt.db.connect() as c:
        assert (await c.execute(engine_runs.select())).all() == []
