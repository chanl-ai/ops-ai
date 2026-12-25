"""Whom a tool call acts for, as tools-service receives it (the X-Acting-For token on each call and each approval), by
failure mode: a turn on an agent's own thread that goes on after a review acts for somebody other than the person who
sent its message; a helper asked after the review does; an agent's test or an eval run acts for nobody; and a thread
an API key started acts for a person. tools-service is the one thing faked, at its HTTP edge, and keeps what it was
sent."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names, trailing_tool_results
from ops_agents.domain.evals import CHECK_REPLY_CONTAINS
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_identity import (
    ACTING_FOR_HEADER,
    ACTING_FOR_NO_PERSON,
    Auth,
    Identity,
    ServiceAuth,
    dev_service_signer,
    service_verifiers,
)
from ops_policy import verify
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_action_roles import KEY, REVIEWER, SECOND_BUILDER, introspect
from tests.conftest import SEED, FakeGraphModels, scripted, sse_events, started
from tests.engine.test_lifecycle_rights import BUILDER, VIEWER, jwks

AGENT = "ag_dispute"
VERA, JANE, JAMES, MAYA = (f"{n}@harborpine.example" for n in ("vera", "jane", "james", "maya"))
# What a caller might send to name the person itself; no call may ever act for it.
NAMED_BY_THE_CALLER = "mallory@harborpine.example"
READ = 'call lookup_customer {"query": "C-1042"}'
WRITE = 'call request_document {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}'
WRITES = ("request_document",)
CALLS, APPROVALS, DECIDE = "/v1/calls", "/v1/approvals", "/v1/calls/decide"


def _operation(name: str) -> dict[str, Any]:
    write = name in WRITES
    return {
        "name": name,
        "description": f"{name} for the dispute desk",
        "access": "write" if write else "read",
        "inputSchema": {"type": "object", "properties": {}},
        "requiresApproval": write,
        "moduleId": "mod_bank",
        "moduleName": "Harbor & Pine Core Banking",
    }


def _data(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


def _person(request: httpx.Request) -> str | None:
    """The person the request acts for, read as tools-service verifies it; None for no header or the nobody marker."""
    header = request.headers.get(ACTING_FOR_HEADER)
    if header is None or header == ACTING_FOR_NO_PERSON:
        return None
    return str(verify(header, dev_service_signer().verifier("tools"))["email"])


@dataclass
class Tools:
    """tools-service as agents-service reaches it: each call and approval it was sent, as (what, person)."""

    seen: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, str | None]])

    def handler(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        if (method, path) == ("GET", "/v1/grantable-operations"):
            return _data([_operation("lookup_customer"), _operation("request_document")])
        if method == "GET" and path.startswith("/v1/tools/"):
            write = path.rsplit("/", 1)[-1] in WRITES
            approval = {"approvers": 1, "stepUp": False} if write else None
            return _data({"access": "write" if write else "read", "approval": approval})
        if method == "POST" and path in (CALLS, APPROVALS, DECIDE):
            body: dict[str, Any] = json.loads(request.content)
            if path == APPROVALS:
                self.seen.append((f"approval of {body['binding']['tool']}", _person(request)))
                return _data({"token": "approved"})
            if path == DECIDE:
                self.seen.append((f"decision on {body['tool']}", _person(request)))
                return _data({"verdict": "needs_review", "inputHash": "h"})
            self.seen.append((str(body["tool"]), _person(request)))
            output = {"reference": "DOC-1"} if body["tool"] in WRITES else {"customer": "Maria Lopez"}
            return _data({"ok": True, "output": output})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "No route."}})

    def people(self) -> set[str | None]:
        return {who for _, who in self.seen}

    def what(self) -> list[str]:
        return [what for what, _ in self.seen]


Desk = tuple[AsyncClient, Tools, FastAPI]


@pytest.fixture
async def desk() -> AsyncIterator[Desk]:
    """agents-service in process with people signed in as platform-service signs them and a team's API key."""
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes),
    )
    tools = Tools()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    async with started(engine, settings, FakeGraphModels(), gateway=gateway, auth=auth) as (app, client):
        yield client, tools, app


async def _thread(c: AsyncClient, who: dict[str, str], meta: dict[str, Any] | None = None) -> str:
    made = await c.post("/v1/threads", json={"graph": f"agent:{AGENT}", "metadata": meta or {}}, headers=who)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["threadId"])


async def _send(c: AsyncClient, thread: str, message: str, who: dict[str, str]) -> str:
    """One message on the thread; how its run ended."""
    res = await c.post(f"/v1/threads/{thread}/runs/stream", json={"input": {"message": message}}, headers=who)
    assert res.status_code == 200, res.text
    return str(sse_events(res.text)[-1]["data"]["status"])


async def _held_write(c: AsyncClient, tools: Tools, starter: dict[str, str], sender: dict[str, str]) -> str:
    """A thread `starter` made on which `sender` asked for a write that now waits for its review."""
    thread = await _thread(c, starter, {"askedBy": NAMED_BY_THE_CALLER})
    assert await _send(c, thread, WRITE, sender) == "interrupted", tools.seen
    return thread


async def _approve(c: AsyncClient, thread: str) -> httpx.Response:
    return await c.post(f"/reviews/{thread}/decision", json={"decision": "approved"}, headers=REVIEWER)


async def test_a_turn_and_its_resume_after_a_review_act_for_the_person_who_sent_the_message(desk: Desk) -> None:
    c, tools, _ = desk
    thread = await _thread(c, VIEWER, {"askedBy": NAMED_BY_THE_CALLER})
    assert await _send(c, thread, READ, VIEWER) == "done"
    assert tools.seen == [("lookup_customer", VERA)], "the starter's own turn acts for the starter"
    tools.seen.clear()
    # Somebody else of the team sends the next message, and a third person decides its review.
    assert await _send(c, thread, WRITE, SECOND_BUILDER) == "interrupted", tools.seen
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert {"approval of request_document", "request_document"} <= set(tools.what()), tools.seen
    assert tools.people() == {JANE}, tools.seen


ASKS: dict[str, tuple[str, dict[str, Any]]] = {
    "a test of the agent": (f"/v1/agents/{AGENT}/test", {"message": READ}),
    "an eval run": (
        f"/v1/agents/{AGENT}/eval-runs",
        {"cases": [{"name": "reads", "input": READ, "checks": [{"type": CHECK_REPLY_CONTAINS, "text": "found"}]}]},
    ),
}


@pytest.mark.parametrize("ask", list(ASKS))
async def test_a_call_made_while_trying_an_agent_acts_for_the_person_who_asked(desk: Desk, ask: str) -> None:
    c, tools, _ = desk
    url, body = ASKS[ask]
    res = await c.post(url, json=body, headers=BUILDER)
    assert res.status_code in (200, 201), res.text
    assert tools.seen == [("lookup_customer", JAMES)], f"{ask}: {tools.seen}"


async def test_a_thread_an_api_key_started_acts_for_nobody_before_and_after_its_review(desk: Desk) -> None:
    c, tools, _ = desk
    thread = await _held_write(c, tools, KEY, KEY)
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert "request_document" in tools.what(), tools.seen
    # Never the email the key is registered under, nor the reviewer.
    assert tools.people() == {None}, tools.seen


async def test_a_helper_asked_after_a_review_acts_for_the_person_who_sent_the_message(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, app = desk
    catalog = app.state.runtime.catalog
    at = next(i for i, a in enumerate(catalog.agents) if a.id == AGENT)
    catalog.agents[at] = catalog.agents[at].model_copy(update={"tools": [*catalog.agents[at].tools, "agent:ag_branch"]})

    def asks_a_helper_once_the_write_ran(messages: list[Json], offered: list[Json]) -> Answer:
        ran = any("reference" in r for r in trailing_tool_results(messages))
        if ran and "agent__ag_branch" in tool_names(offered):
            return Reply(tool_calls=[ToolCall("agent__ag_branch", {"question": READ})])
        return scripted(messages, offered)

    monkeypatch.setattr(conftest, "scripted", asks_a_helper_once_the_write_ran)
    thread = await _held_write(c, tools, VIEWER, SECOND_BUILDER)
    tools.seen.clear()
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert "lookup_customer" in tools.what(), f"the helper never read: {tools.seen}"
    assert tools.people() == {JANE}, tools.seen
