"""The install switch tool_rules, from the settings to the loop, by failure mode: a chat reply or a workflow's agent
step that ends on its first repeated lookup although the install turned the switch on, or a reply that goes on after one
although it did not."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names
from ops_agents.api.app import create_app
from ops_agents.api.engine_agents import kernel_agents
from ops_agents.store.agent_registry import AgentRegistry
from ops_engine.ports import AgentRequest
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, empty_engine, fixture_knowledge, model_on, model_steps

LOOKUP = "lookup_account"


def looks_twice_then_further(made: list[Any]) -> ModelEndpoint:
    """A model that makes one lookup twice and then another, for as long as it is offered the tool; `made` keeps what
    it asked for."""
    asks: list[Json] = [{"query": "CHQ-1"}, {"query": "CHQ-1"}, {"query": "CHQ-2"}]

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        n = model_steps(messages)
        if n < len(asks) and LOOKUP in tool_names(tools):
            made.append(asks[n])
            return Reply(tool_calls=[ToolCall(LOOKUP, asks[n], id=f"c{n}")])
        return "I looked both accounts up."

    return model_on(script)


def settings_of(database_url: str, flags: list[str]) -> Settings:
    return Settings(
        auth_mode="dev",
        database_url=database_url,
        seed_dir=SEED,
        flags=flags,
        model_alias="scripted",
        openai_api_key="unused",  # pyright: ignore[reportArgumentType]
    )


@pytest.mark.parametrize(("flags", "made"), [(["tool_rules"], 3), ([], 2)], ids=["on", "off"])
async def test_a_chat_reply_goes_on_after_one_repeat_only_with_the_switch_on(
    database_url: str, flags: list[str], made: int
) -> None:
    asked: list[Any] = []
    async with empty_engine(database_url) as engine:
        app = create_app(
            settings_of(database_url, flags),
            model=looks_twice_then_further(asked),
            engine=engine,
            checkpointer=InMemorySaver(),
            graph_models=FakeGraphModels(),
            knowledge=fixture_knowledge(),
        )
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        async with app.router.lifespan_context(app), client as c:
            tid = (await c.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": []})).json()["data"]["id"]
            sent = await c.post(
                f"/chat/threads/{tid}/messages",
                json={"content": "What do CHQ-1 and CHQ-2 hold?"},
                headers={"Accept": "text/event-stream"},
            )
            assert sent.status_code == 200, sent.text
            saved = (await c.get(f"/chat/threads/{tid}")).json()["data"]["messages"][-1]
    assert (len(asked), saved["content"]) == (made, "I looked both accounts up."), (asked, saved)


async def test_a_workflows_agent_step_goes_on_after_one_repeat_with_the_switch_on(
    local_tenant: None, database_url: str
) -> None:
    asked: list[Any] = []
    spec: Json = {"name": "Desk", "role": "Reads accounts", "instructions": "", "toolIds": [LOOKUP]}
    async with empty_engine(database_url) as db:
        aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_d", published=True)
        steps = kernel_agents(
            settings_of(database_url, ["tool_rules"]), db, gateway=None, tools=None, kb=None, models=None
        )
        assert steps is not None
        steps.ports = replace(steps.ports, model=looks_twice_then_further(asked))
        done = await steps.turn(AgentRequest(agent_id=aid, message="What do they hold?", turn_id="r:look:1"))
    assert (done.ok, len(asked)) == (True, 3), (done, asked)
