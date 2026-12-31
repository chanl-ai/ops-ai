"""Words a person sends while a reply runs (KernelPorts.joins), by failure mode: they get in although the person lost
the right to send them. Judged by what the reply did (the requests it sent), never by a sentence of the model."""

from __future__ import annotations

import json
from typing import Any, cast

from ops_agent_kernel import joining
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Inbox, Reply, ToolCall
from ops_agent_kernel.types import AgentSettings, PromptFragment, ToolGrant, TurnRequest
from ops_service_kit.http import Json
from tests.conftest import model_on

MAY = "Only for May"
REPORT = ToolGrant("sales_report", "books", "Totals the sales.", "read", {"type": "object", "properties": {}})


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        return []


async def test_words_the_reply_may_not_take_never_reach_the_model() -> None:
    inbox, requests = Inbox(allowed=False), list[list[Json]]()

    def respond(messages: list[Json], tools: list[Json]) -> Answer:
        requests.append(messages)
        return "Sales were 3." if len(requests) > 1 else Reply(tool_calls=[ToolCall(REPORT.name, {})])

    class Books:
        async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
            inbox.arrive("m1", MAY)
            return ToolOutcome(True, {"total": 3})

    agent = AgentSettings("ag_analyst", 1, [PromptFragment("You report sales.")], "m")
    req = TurnRequest("t1", "r1", agent, [REPORT], user_turn="What were total sales for the year?")
    ports = KernelPorts(model=model_on(respond), tools=Books(), knowledge=NoKnowledge(), joins=inbox)
    events = [e async for e in run_turn(req, ports)]
    result = cast(TurnFinished, events[-1]).result

    assert (result.stop_reason, len(requests)) == ("final", 2), result
    assert MAY not in json.dumps(requests) and inbox.joined == []
    assert inbox.rows == {} and inbox.refused["m1"].startswith(joining.NO_RIGHT), inbox.refused
