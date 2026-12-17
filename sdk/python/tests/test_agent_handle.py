"""`ops.agent(id)`: a handle that keeps one conversation going; `ops.agents.find(name)`: every match, never a guess; and
`apply_spec` from a file, which refuses a name two agents share instead of picking one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import AmbiguousName, OpsAI, OpsError

BASE = "https://ops.test"
ROWS = [
    {"id": "ag_1", "name": "Dispute Desk"},
    {"id": "ag_2", "name": "Dispute Desk"},
    {"id": "ag_3", "name": "Dispute Desk Helper"},
]


def client(handler: Any) -> OpsAI:
    return OpsAI(
        api_key="ok_test",
        base_url=BASE,
        team="team_a",
        max_retries=0,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def sse(data: Any) -> httpx.Response:
    return httpx.Response(
        200, content=f"event: message\ndata: {json.dumps(data)}\n\n", headers={"content-type": "text/event-stream"}
    )


def test_an_agent_handle_asks_again_on_the_thread_it_started() -> None:
    created: list[Any] = []
    streamed: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/v1/threads") and r.method == "POST":
            created.append(json.loads(r.content))
            return ok({"threadId": "th_1"}, 201)
        if "/runs/stream" in r.url.path:
            streamed.append(r.url.path)
            return sse({"reply": f"answer {len(streamed)}"})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": r.url.path}})

    agent = client(handler).agent("ag_1")
    assert (str(agent("first question")), str(agent("second question"))) == ("answer 1", "answer 2")
    assert created == [{"graph": "agent:ag_1"}], created
    assert len(set(streamed)) == 1 and "th_1" in streamed[0], streamed


def test_find_answers_every_agent_with_that_exact_name_and_an_empty_list_when_none() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        return ok(ROWS)

    agents = client(handler).agents
    assert [a["id"] for a in agents.find("Dispute Desk")] == ["ag_1", "ag_2"]
    assert agents.find("Nobody") == []


def test_apply_spec_refuses_a_name_two_agents_share_and_a_failed_lookup_creates_nothing(tmp_path: Path) -> None:
    spec = tmp_path / "agent.yaml"
    spec.write_text("apiVersion: ops.ai/v2\nname: Dispute Desk\nrole: Answers card disputes.\n")
    writes: list[str] = []
    state = {"lookup": "two"}

    def handler(r: httpx.Request) -> httpx.Response:
        if r.method != "GET":
            writes.append(f"{r.method} {r.url.path}")
        if r.url.path.endswith("/v1/agents") and r.method == "GET":
            if state["lookup"] == "down":
                return httpx.Response(500, json={"success": False, "error": {"code": "internal", "message": "down"}})
            return ok(ROWS)
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": r.url.path}})

    ops = client(handler)
    with pytest.raises(AmbiguousName, match="ag_1, ag_2"):
        ops.agents.apply_spec(spec)
    state["lookup"] = "down"
    with pytest.raises(OpsError):
        ops.agents.apply_spec(spec)
    assert writes == [], writes
