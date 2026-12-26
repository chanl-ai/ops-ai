"""A workflow's test run names the tool step that failed, by failure mode: a later step that worked wipes the failure
from the reply, so a test of two tool steps whose first failed reads as a clean run; and a run in which no step failed
names one. tools-service is faked at its HTTP edge and refuses the calls of the tools it is told to."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.api.test_whom_a_tool_call_acts_for import CALLS, Tools, _auth  # pyright: ignore[reportPrivateUsage]
from tests.conftest import SEED, FakeGraphModels, started
from tests.engine.test_lifecycle_rights import BUILDER

FIRST, SECOND = "lookup_customer", "request_statement"
# What the bank says when it finds nobody; the test run must show it although the next step worked.
NOBODY = {"code": "not_found", "status": 404, "side": "upstream", "message": "No customer C-1042."}
EMAIL: Json = {"sender": "ana@example.com", "subject": "Payee", "body": "Is the new payee fine?", "attachments": []}


@dataclass
class SomeToolsFail(Tools):
    """tools-service whose calls of the tools in `failing` fail, each with its error; the rest work."""

    failing: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])

    def handler(self, request: httpx.Request) -> httpx.Response:
        if (request.method, request.url.path) == ("POST", CALLS):
            tool = str(json.loads(request.content)["tool"])
            if tool in self.failing:
                self.seen.append((tool, None))
                body = {"success": True, "data": {"ok": False, "output": {"error": self.failing[tool]}}}
                return httpx.Response(200, json=body)
        return super().handler(request)


Bench = tuple[AsyncClient, SomeToolsFail]


@pytest.fixture
async def bench() -> AsyncIterator[Bench]:
    """agents-service in process, with people signed in as platform-service signs them."""
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    tools = SomeToolsFail()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    async with started(engine, settings, FakeGraphModels(), gateway=gateway, auth=_auth(settings)) as (_, client):
        yield client, tools


def _step(step: str, tool: str) -> dict[str, Any]:
    call = {"kind": "tool", "config": {"tool": tool, "input": {"query": "C-1042"}, "result": step}}
    return {"id": step, "type": "tool", "data": {"label": step, "definition": call}}


async def _test_of_two_tool_steps(c: AsyncClient) -> dict[str, Any]:
    """The reply of a test of trigger, a step calling FIRST, a step calling SECOND, end."""
    made = await c.post("/v1/workflows", json={"name": "Customer check", "trigger": "Email"}, headers=BUILDER)
    assert made.status_code == 201, made.text
    graph = {
        "nodes": [
            {"id": "t", "type": "trigger", "data": {"label": "t"}},
            _step("first", FIRST),
            _step("second", SECOND),
            {"id": "done", "type": "end", "data": {"label": "done"}},
        ],
        "edges": [
            {"id": "1", "source": "t", "target": "first"},
            {"id": "2", "source": "first", "target": "second"},
            {"id": "3", "source": "second", "target": "done"},
        ],
    }
    url = f"/v1/workflows/{made.json()['data']['id']}/test"
    res = await c.post(url, json={"graph": graph, "email": EMAIL}, headers=BUILDER)
    assert res.status_code == 200, res.text
    ran: dict[str, Any] = res.json()["data"]
    return ran


async def test_a_workflow_test_names_the_step_that_failed_though_a_later_step_worked(bench: Bench) -> None:
    """The first tool step fails and the second works: the reply still says which tool failed, and why."""
    c, tools = bench
    tools.failing = {FIRST: NOBODY}
    ran = await _test_of_two_tool_steps(c)
    assert tools.what() == [FIRST, SECOND], "both steps were to call their tool"
    assert (ran["status"], ran["visited"]) == ("completed", ["t", "first", "second", "done"]), ran
    failed = ran["toolError"]
    assert failed is not None, ran
    assert (failed["tool"], failed["message"]) == (FIRST, NOBODY["message"]), ran


async def test_a_workflow_test_in_which_every_step_worked_names_no_failed_step(bench: Bench) -> None:
    """Both tool steps work: the reply names no failed step."""
    c, tools = bench
    ran = await _test_of_two_tool_steps(c)
    assert tools.what() == [FIRST, SECOND], "both steps were to call their tool"
    assert (ran["status"], ran["visited"]) == ("completed", ["t", "first", "second", "done"]), ran
    assert ran["toolError"] is None, ran
