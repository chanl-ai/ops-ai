"""A workflow's own search_knowledge step, by failure mode: it reaches the gateway with no grant, so the gateway refuses
every search a workflow makes. The step is compiled and run on the engine host's tool port; tools-service is faked at
its HTTP edge."""

from __future__ import annotations

import json
from typing import Any

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from ops_agents.activities.gateway import GatewayClient
from ops_agents.api.engine_host import GatewayTools
from ops_engine import default_registry
from ops_engine.compiler import compile_definition
from ops_engine.definition import parse, validate
from ops_engine.journal import MemoryJournal
from ops_engine.ports import EnginePorts
from ops_identity import ServiceClient, dev_service_signer


class NoReviews:
    async def open(self, run_id: str, node_id: str, iteration: int, payload: dict[str, Any]) -> str:
        raise AssertionError("a search opens no review")


def lookup() -> Any:
    step = {
        "id": "look",
        "type": "ops.action.tool",
        "typeVersion": 1,
        "parameters": {
            "operation": "search_knowledge",
            "input": {"query": "$.input.question", "collections": ["kb_policies"]},
        },
    }
    ends = [{"id": p, "type": "ops.flow.end", "typeVersion": 1} for p in ("ok", "refused", "error")]
    wires = [("start", "payload", "look"), *(("look", p, p) for p in ("ok", "refused", "error"))]
    return parse(
        {
            "schemaVersion": 2,
            "id": "lookup",
            "nodes": [{"id": "start", "type": "ops.trigger.request", "typeVersion": 1}, step, *ends],
            "connections": [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in wires],
        }
    )


async def test_a_workflow_tool_step_grants_the_bases_the_step_names() -> None:
    sent: list[dict[str, Any]] = []

    def tools(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/calls":
            sent.append(json.loads(request.content))
        data: dict[str, Any] = {"ok": True, "output": {"passages": []}, "access": "read"}
        return httpx.Response(200, json={"success": True, "data": data})

    http = httpx.AsyncClient(transport=httpx.MockTransport(tools), base_url="http://tools")
    client = ServiceClient(http, dev_service_signer(), "agents", "tools", tenant=lambda: "local")
    ports = EnginePorts(tools=GatewayTools(GatewayClient(client)), reviews=NoReviews())
    d = lookup()
    assert validate(d, default_registry()) == [], validate(d, default_registry())
    g = compile_definition(d, default_registry(), ports=ports, journal=MemoryJournal(), checkpointer=InMemorySaver())
    cfg: Any = {"configurable": {"thread_id": "wfrun_1", "run_id": "wfrun_1", "lease_generation": 1}}
    await g.ainvoke({"input": {"question": "wire limits"}}, cfg, durability="sync")
    [body] = sent
    assert body.get("context") == {"knowledgeBases": ["kb_policies"]}, body
