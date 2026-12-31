"""A tool call that gets no answer, by failure mode: the reply ends when tools-service does not answer a call; a
change that may have been made is told to the model as safe to send again, when tools-service did not answer and when
the app itself timed out; a read is told as a change to check; and a workflow's step is not told that its call got
no answer, so it goes on where the engine would try it again."""

from __future__ import annotations

import json
import socket
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts
from ops_agent_kernel.testing import Answer, Reply, ToolCall
from ops_agent_kernel.types import AgentSettings, Passage, PromptFragment, TurnRequest
from ops_agents.activities.gateway import RUN_CONTEXT, GatewayClient, GatewayToolExecutor, RunContext
from ops_agents.activities.tool_directory import ToolsOperations, grants_for
from ops_agents.api.app import open_runtime
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_agents import AgentUnavailableError, kernel_agents
from ops_agents.api.error_words import ReplyTools
from ops_agents.graphs.common import ports_with_workflows
from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.base import metadata
from ops_agents.store.tenancy import current_tenant, tenant_scope
from ops_engine.ports import AgentRequest
from ops_identity import ServiceClient, ServiceUnreachable, dev_service_signer
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.conftest import SEED, model_on, returned

BANK = "Harbor & Pine Core Banking"


def op(name: str, access: str) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"{name} does a thing",
        "access": access,
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
        "requiresApproval": access != "read",
        "moduleId": "mod_bank",
        "moduleName": BANK,
    }


@pytest.fixture
def silent() -> Iterator[str]:
    """An address that takes a connection and never answers on it."""
    with socket.create_server(("127.0.0.1", 0)) as held:
        yield f"http://127.0.0.1:{held.getsockname()[1]}"


async def tables() -> AsyncEngine:
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    return db


class ToolsService(httpx.AsyncBaseTransport):
    """tools-service at `address`: its list of tools answers; a call gets `answer`, or, when there is none, goes out to
    the address, where nothing answers and the HTTP client itself times out."""

    def __init__(self, address: str, answer: Json | None = None) -> None:
        self.address = address
        self.answer = answer
        self.calls = 0
        self.network = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            listed = [op("get_account", "read"), op("update_address", "write")]
            return httpx.Response(200, json={"success": True, "data": listed})
        self.calls += 1
        if self.answer is None:
            # The service's own wait is 30 s; the client gives up sooner here.
            request.extensions["timeout"] = {**request.extensions["timeout"], "read": 0.05}
            return await self.network.handle_async_request(request)
        return httpx.Response(200, json={"success": True, "data": self.answer})

    def client(self) -> ServiceClient:
        http = httpx.AsyncClient(transport=self, base_url=self.address)
        return ServiceClient(http, dev_service_signer(), "agents", "tools", tenant=current_tenant)

    @asynccontextmanager
    async def runtime(self) -> AsyncGenerator[Runtime]:
        """The service itself, as its processes build it, calling this tools-service."""
        http = httpx.AsyncClient(transport=self, base_url=self.address)
        settings = Settings(auth_mode="dev", seed_dir=SEED)
        no_model = model_on(lambda _messages, _tools: "unused")
        async with open_runtime(
            settings, model=no_model, engine=await tables(), checkpointer=InMemorySaver(), gateway=http
        ) as (rt, _):
            yield rt

    def ports(self) -> tuple[ReplyTools, ToolsOperations]:
        """The reply's tool port as the service builds it, over this tools-service."""
        client = self.client()
        directory = ToolsOperations(client)
        return ReplyTools(GatewayToolExecutor(GatewayClient(client), directory)), directory


LOST = {
    "what": f"The answer from {BANK} was lost",
    "next": f"Check {BANK} before trying again",
    "retryable": False,
}


def assert_no_address(address: str, *told: Any) -> None:
    """Neither what the model reads nor the saved record names where the call went or how the client failed."""
    for part in ("127.0.0.1", address.rsplit(":", 1)[1], "://", "Timeout", "tools did not answer"):
        assert part not in json.dumps(told), (part, told)


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return []


async def test_a_reply_goes_on_when_a_read_gets_no_answer_and_the_model_is_told_to_try_again(
    silent: str, local_tenant: None
) -> None:
    service = ToolsService(silent)
    seen: list[Any] = []

    def script(messages: list[Json], offered: list[Json]) -> Answer:
        if back := returned(messages, every=True):
            seen.append(back[-1])
            return "The bank did not answer; ask again in a moment."
        return Reply(tool_calls=[ToolCall("get_account", {"id": "CHQ-1"})])

    RUN_CONTEXT.set(RunContext(thread="gth_1"))
    async with service.runtime() as rt:
        assert rt.graph_deps is not None and rt.tool_directory is not None
        tools = (await ports_with_workflows(rt.graph_deps, []))[0].tools
        grants = await grants_for(rt.tool_directory, ["get_account"])
        settings = AgentSettings("ag", 1, [PromptFragment("You are Ops Assistant.")], "m")
        req = TurnRequest("t1", "th1", settings, grants, user_turn="What does CHQ-1 hold?")
        ports = KernelPorts(model=model_on(script), tools=tools, knowledge=NoKnowledge())
        events = [e async for e in run_turn(req, ports)]
        assert service.calls == 1
        # A workflow's step in the same process runs on a port that still raises, so its run stops there.
        with pytest.raises(ServiceUnreachable):
            await rt.graph_deps.ports.tools.execute("get_account", {"id": "CHQ-1"}, key="k1", approval_token=None)

    result = events[-1]
    assert isinstance(result, TurnFinished)
    assert (result.result.status, result.result.stop_reason) == ("completed", "final"), result.result.error
    assert result.result.text == "The bank did not answer; ask again in a moment."
    assert seen[0]["error"] == {
        "what": f"{BANK} did not answer in time",
        "next": "Try again shortly",
        "retryable": True,
    }, seen[0]
    assert_no_address(silent, seen, [c.output for c in result.result.tool_calls])


async def test_a_change_that_gets_no_answer_is_told_as_one_to_check_and_is_sent_once(silent: str) -> None:
    timed_out: Json = {"error": {"code": "UPSTREAM_TIMEOUT", "message": "no answer in 20 s", "details": {"app": BANK}}}
    service = ToolsService(silent)
    tools, directory = service.ports()
    with tenant_scope("acme"):
        RUN_CONTEXT.set(RunContext(thread="gth_1"))
        await grants_for(directory, ["get_account", "update_address"])
        change = await tools.execute("update_address", {"id": "CHQ-1"}, key="k1", approval_token="tok")
        # A tool the kept list does not name counts as a change.
        unknown = await tools.execute("close_account", {"id": "CHQ-1"}, key="k2", approval_token=None)
        # The app itself timed out, with its code in an object and in a text alone.
        service.answer = Json(ok=False, output=timed_out)
        app_timed_out = await tools.execute("update_address", {"id": "CHQ-1"}, key="k3", approval_token="tok")
        read = await tools.execute("get_account", {"id": "CHQ-1"}, key="k4", approval_token=None)
        service.answer = Json(ok=False, output="UPSTREAM_TIMEOUT: no answer in 20 s")
        in_text = await tools.execute("update_address", {"id": "CHQ-1"}, key="k5", approval_token=None)

    assert change.ok is False and change.for_model == LOST, change
    assert_no_address(silent, change.output, change.for_model, unknown.output, unknown.for_model)
    assert unknown.ok is False and unknown.for_model is not None, unknown
    assert unknown.for_model["retryable"] is False and "Check" in unknown.for_model["next"], unknown.for_model
    assert app_timed_out.for_model is not None and in_text.for_model is not None and read.for_model is not None
    assert {k: app_timed_out.for_model[k] for k in LOST} == LOST, app_timed_out.for_model
    assert app_timed_out.output == timed_out, "the call record keeps the app's own code"
    assert {k: in_text.for_model[k] for k in LOST} == LOST, "a code only in the text counts too, and names the app"
    assert read.for_model["retryable"] is True, "a read may be made again"
    assert service.calls == 5, "a change that got no answer was sent again"


async def test_a_workflows_agent_step_whose_call_gets_no_answer_fails_so_the_engine_tries_it_again(
    silent: str, local_tenant: None
) -> None:
    """Built as the worker builds it: the engine retries the step from the raised error, under the same call keys."""
    service = ToolsService(silent)
    db = await tables()
    spec: Json = {"name": "Advisor", "role": "Reads accounts", "instructions": "", "toolIds": ["get_account"]}
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_x", published=True)

    def script(messages: list[Json], offered: list[Json]) -> Answer:
        if returned(messages, every=True):
            return "The bank did not answer."
        return Reply(tool_calls=[ToolCall("get_account", {"id": "CHQ-1"})])

    settings = Settings(auth_mode="dev", seed_dir=SEED, model_alias="scripted", openai_api_key="unused")  # pyright: ignore[reportArgumentType]
    client = service.client()
    steps = kernel_agents(settings, db, gateway=GatewayClient(client), tools=client, kb=None, models=None)
    assert steps is not None
    steps.ports = replace(steps.ports, model=model_on(script))
    with pytest.raises(AgentUnavailableError, match=ServiceUnreachable.__name__):
        await steps.turn(AgentRequest(agent_id=aid, message="What does CHQ-1 hold?", turn_id="r:look:1"))
    assert service.calls == 1
