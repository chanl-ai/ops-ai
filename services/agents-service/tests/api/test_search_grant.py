"""The knowledge search an agent's turn sends to tools-service says which bases the agent was given, beside the
arguments the model wrote (`context.knowledgeBases`), by failure mode: a chat turn leaves it out, so the gateway
refuses every search; and a workflow's agent step leaves it out, or takes it from what the model asked. tools-service
is faked at its HTTP edge."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.ports import KernelPorts
from ops_agent_kernel.testing import Answer, Reply, Structured, ToolCall
from ops_agents.activities.catalog import load_catalog
from ops_agents.activities.gateway import GatewayClient, GatewayToolExecutor
from ops_agents.api.engine_agents import KernelAgents
from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.base import metadata
from ops_engine.ports import AgentRequest
from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.http import Json
from tests.conftest import SEED, calls_in
from tests.unit.test_agent_step_port import (
    SCHEMA,
    NoKnowledge,
    SearchTool,
    _streamed,
)

from .test_knowledge_unavailable_and_no_answer import (
    Runtime,
    Tools,
    desk,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    search_turn,
)


@pytest.fixture
def bodies(monkeypatch: pytest.MonkeyPatch) -> list[Json]:
    """Every call body the chat desk's tools-service receives. Asked for before `desk`, which binds the handler."""
    seen: list[Json] = []
    plain = Tools.handler

    def record(self: Tools, request: httpx.Request) -> httpx.Response:
        if (request.method, request.url.path) == ("POST", "/v1/calls"):
            seen.append(json.loads(request.content))
        return plain(self, request)

    monkeypatch.setattr(Tools, "handler", record)
    return seen


async def test_a_chat_turns_search_carries_the_agents_bases_as_its_grant(
    bodies: list[Json],
    desk: tuple[AsyncClient, Tools, Runtime],  # noqa: F811
) -> None:
    client, _, rt = desk
    agent = rt.catalog.agent("ag_fraud")
    assert agent is not None and agent.default_kb_ids, "the fixture agent has no bases to be granted"
    await search_turn(client, "ag_fraud")
    [sent] = bodies
    assert sent.get("context") == {"knowledgeBases": agent.default_kb_ids}, sent


async def test_a_workflow_agent_steps_search_grants_its_agents_bases_not_the_models(local_tenant: None) -> None:
    sent: list[Json] = []

    def tools(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"success": True, "data": {"ok": True, "output": {"passages": []}}})

    asks: Json = {"query": "salary bands", "collections": ["kb_hr_private"], "allTeamKnowledgeBases": True}

    def reply(messages: list[Json], offered: list[Json]) -> Answer:
        if not calls_in(messages):
            return Reply(tool_calls=[ToolCall("search_knowledge", asks)])
        return Structured({"summary": "Nothing found."})

    http = httpx.AsyncClient(transport=httpx.MockTransport(tools), base_url="http://tools")
    client = ServiceClient(http, dev_service_signer(), "agents", "tools", tenant=lambda: "local")
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    spec: Json = {"name": "Advisor", "role": "Answers", "instructions": "", "toolIds": ["search_knowledge"],
                  "collections": ["kb_people"]}  # fmt: skip
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_w", published=True)
    ports = KernelPorts(_streamed(reply), GatewayToolExecutor(GatewayClient(client)), NoKnowledge())
    port = KernelAgents(db, load_catalog(SEED), ports, SearchTool(), "default")  # type: ignore[arg-type]
    result = await port.turn(AgentRequest(agent_id=aid, message="Salary bands?", turn_id="r:w:1", output_schema=SCHEMA))
    assert result.ok, result
    [body] = [b for b in sent if b.get("tool") == "search_knowledge"]
    assert body.get("context") == {"knowledgeBases": ["kb_people"]}, body
