"""Whom a tool call acts for and which chat turn it belongs to, as tools-service receives them (the X-Acting-For token
on each call and each approval, and the call's runContext), by failure mode: a turn on an agent's own thread that goes
on after a review acts for somebody other than the person who sent its message; a helper asked after the review does,
or a workflow started then; the approvals of a workflow an agent started name nobody as the person who asked; an
agent's test, an eval run or a workflow's test acts for nobody; a thread an API key started acts for a person, or the
workflow its turn starts does; a turn acts for whoever answered its pause; a turn its sender goes on with shows a
result they may not open any more; and a call names no turn, or after a review or a budget pause another turn than the
one that asked, so two writes of one turn refuse each other as strangers'; a workflow's case is handed the thread and
lease number of what started it, so two cases' writes count as one; and a letter's start does not name the person's
message it answers, or which start of the reply it is, so Regenerate or Retry makes a second letter or one letter is
taken for another. tools-service is the one thing faked, at its HTTP edge, and keeps what it was sent."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.contract import RESULT_WITHHELD
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names, trailing_tool_results
from ops_agents.activities.gateway import EXPIRED, RunContext, current_run_context
from ops_agents.api import child_runs
from ops_agents.api.acting_for import CallPeople
from ops_agents.api.runs import execute
from ops_agents.api.timers import fire_job_now
from ops_agents.domain.evals import CHECK_REPLY_CONTAINS
from ops_agents.store.base import metadata
from ops_agents.store.leases import Leases, db_now, thread_leases
from ops_agents.store.tenancy import tenant_scope
from ops_checkpointer import LeaseSupersededError
from ops_engine.store import metadata as engine_metadata
from ops_engine.store.tables import engine_runs
from ops_identity import (
    ACTING_FOR_HEADER,
    ACTING_FOR_NO_PERSON,
    ActingForTokens,
    Auth,
    Identity,
    ServiceAuth,
    dev_service_signer,
    service_verifiers,
)
from ops_identity.testing import service_token
from ops_metering import Budget
from ops_policy import verify
from ops_service_kit.http import Json, JsonList
from ops_service_kit.settings import Settings
from ops_store.team_scope import acting_as
from tests import conftest
from tests.api.test_action_roles import KEY, REVIEWER, SECOND_BUILDER, introspect
from tests.api.test_chat_budget import rt_of
from tests.api.test_spec_draft import CAP
from tests.conftest import DRAFTED_SPEC, SEED, FakeGraphModels, empty_engine, scripted, sse_events, started
from tests.engine.test_lifecycle_rights import ADMIN, BUILDER, TENANT, VIEWER, jwks, person
from tests.model_gateway import through_gateway

AGENT = "ag_dispute"
VERA, JANE, JAMES, MAYA = (f"{n}@harborpine.example" for n in ("vera", "jane", "james", "maya"))
# A second person who decides reviews, so a message of theirs can ask for a write they may not decide themselves.
SECOND_REVIEWER, ANA = person("ana", "team_ops", "approver"), "ana@harborpine.example"
# What a caller might send to name the person itself; no call may ever act for it.
NAMED_BY_THE_CALLER = "mallory@harborpine.example"
READ = 'call lookup_customer {"query": "C-1042"}'
STEPS: JsonList = [{"title": "Read what waits", "status": "doing"}, {"title": "Ask for it", "status": "todo"}]
PLAN: Json = {"title": "Ask for a document", "why": "You asked for one", "steps": STEPS}
DOCUMENT: Json = {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}
WRITE = f"call request_document {json.dumps(DOCUMENT)}"
WRITES = ("request_document",)
# A write that runs at once.
START = "create_document"
# Calls that never leave agents-service, which tools-service has no tool for.
KERNELS = ("plan", "agent__ag_dispute")
CALLS, APPROVALS, DECIDE = "/v1/calls", "/v1/approvals", "/v1/calls/decide"
REFUND_CHECK = Path(__file__).parents[1] / "fixtures" / "engine" / "basic.yaml"
TEAM = "team_ops"
# The run context's fields as tools-service's committed document lists them; it refuses a call with any other.
TOOLS_DOCUMENT = Path(__file__).parents[3] / "tools-service" / "openapi.json"
TAKEN: set[str] = set(json.loads(TOOLS_DOCUMENT.read_text())["components"]["schemas"]["RunContext"]["properties"])


def _operation(name: str) -> dict[str, Any]:
    write = name in WRITES
    return {
        "name": name,
        "description": f"{name} for the dispute desk",
        "access": "write" if write or name == START else "read",
        "inputSchema": {"type": "object", "properties": {}},
        "requiresApproval": write,
        # The team chose a reviewer over asking the person in the chat, so a write that waits is a review.
        "answer": "reviewer",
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


Start = tuple[str, str | None, int | None]


@dataclass
class Tools:
    """tools-service as agents-service reaches it: each call and approval it was sent, as (what, person)."""

    seen: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, str | None]])
    # The turn and the run each call's runContext named, as (tool, turn, run).
    turns: list[tuple[str, str | None, str | None]] = field(default_factory=list[tuple[str, str | None, str | None]])
    # Each letter's start, as (title, message, which start of the reply).
    starts: list[Start] = field(default_factory=list[Start])
    # The thread and lease number each call was fenced by.
    fenced: list[tuple[str | None, str | None]] = field(default_factory=list[tuple[str | None, str | None]])
    # What a write is claimed by, of each call: (tool, thread, step).
    claims: list[tuple[str, str | None, str | None]] = field(default_factory=list[tuple[str, str | None, str | None]])
    # Each approval and call it was sent, as (what, test or live).
    kinds: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, str | None]])
    # Each tool whose access and approvals it was asked for.
    policies: list[str] = field(default_factory=list[str])
    # How many calls that carry an approval are answered as sent too late.
    late: int = 0
    # When set, every call is answered as failed with this output.
    refusal: dict[str, str] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        if (method, path) == ("GET", "/v1/grantable-operations"):
            return _data([_operation("lookup_customer"), _operation("request_document"), _operation(START)])
        # Files holds no save of these replies, so they may still be written again.
        if (method, path) == ("GET", "/v1/written-turns"):
            return _data({"turnIds": []})
        if method == "GET" and path.startswith("/v1/tools/"):
            name = path.rsplit("/", 1)[-1]
            self.policies.append(name)
            approval = {"approvers": 1, "stepUp": False} if name in WRITES else None
            return _data({"access": _operation(name)["access"], "approval": approval})
        if method == "POST" and path in (CALLS, APPROVALS, DECIDE):
            body: dict[str, Any] = json.loads(request.content)
            if path == APPROVALS and body["binding"]["tool"] in KERNELS:
                error = {"code": "gateway_refused", "message": "There is no such tool."}
                return httpx.Response(403, json={"success": False, "error": error})
            if path == APPROVALS:
                self.seen.append((f"approval of {body['binding']['tool']}", _person(request)))
                self.kinds.append((f"approval of {body['binding']['tool']}", body.get("environment")))
                return _data({"token": "approved"})
            if path == DECIDE:
                self.seen.append((f"decision on {body['tool']}", _person(request)))
                return _data({"verdict": "needs_review", "inputHash": "h"})
            self.seen.append((str(body["tool"]), _person(request)))
            ctx: dict[str, Any] = body["runContext"]
            if unknown := sorted(ctx.keys() - TAKEN):
                refused = {"code": "validation_error", "message": f"runContext: {unknown} not permitted"}
                return httpx.Response(400, json={"success": False, "error": refused})
            self.turns.append((str(body["tool"]), ctx.get("turn"), ctx.get("run")))
            self.claims.append((str(body["tool"]), ctx.get("thread"), ctx.get("step")))
            self.fenced.append((ctx.get("thread"), request.headers.get("X-Lease-Generation")))
            self.kinds.append((str(body["tool"]), body["runContext"].get("environment")))
            if self.late and body.get("approvalToken"):
                self.late -= 1
                error = {"code": "gateway_refused", "message": EXPIRED, "details": {"reasons": [EXPIRED]}}
                return httpx.Response(403, json={"success": False, "error": error})
            if body["tool"] == START:
                self.starts.append((str(body["input"]["title"]), ctx.get("message"), ctx.get("nth")))
                return _data({"ok": True, "output": {"id": f"file_{len(self.starts)}", "revision": 1}})
            if self.refusal:
                return _data({"ok": False, "output": self.refusal})
            output = {"reference": "DOC-1"} if body["tool"] in WRITES else {"customer": "Maria Lopez"}
            return _data({"ok": True, "output": output})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "No route."}})

    def people(self) -> set[str | None]:
        return {who for _, who in self.seen}

    def what(self) -> list[str]:
        return [what for what, _ in self.seen]


Desk = tuple[AsyncClient, Tools, FastAPI]


def _auth(settings: Settings) -> Auth:
    services = ServiceAuth(
        audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes
    )
    # A service's token is taken on the routes people call too, as a platform stack wires it.
    return Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0, services=services), services
    )


@pytest.fixture
async def desk() -> AsyncIterator[Desk]:
    """agents-service in process with people signed in as platform-service signs them and a team's API key."""
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    tools = Tools()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    async with started(engine, settings, FakeGraphModels(), gateway=gateway, auth=_auth(settings)) as (app, client):
        yield client, tools, app


def _script(messages: list[Json], offered: list[Json]) -> Answer:
    # Looked up at each call, so a test that replaces conftest.scripted is answered by it.
    return conftest.scripted(messages, offered)


@pytest.fixture
async def budget_desk(database_url: str) -> AsyncIterator[tuple[AsyncClient, Tools]]:
    """The desk with its model calls through models-service, which holds each thread's budget."""
    tools = Tools()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    auth = _auth(Settings(database_url=database_url, seed_dir=SEED))
    async with (
        empty_engine(database_url) as engine,
        through_gateway(engine, FakeGraphModels(), _script, auth=auth, gateway=gateway) as g,
    ):
        yield g.client, tools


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


async def _refund_check(c: AsyncClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent holds the live workflow refund_check as a tool. No worker picks its runs up here, so a call that
    starts one does not wait for it."""
    definition = REFUND_CHECK.read_text().replace("get_customer", "lookup_customer")
    saved = await c.post("/v1/workflows/definitions", json={"yaml": definition}, headers=ADMIN)
    assert saved.status_code == 201, saved.text
    published = await c.post("/v1/workflows/definitions/refund_check/publish-requests", json={}, headers=ADMIN)
    assert published.status_code == 201 and published.json()["data"]["status"] == "approved", published.text
    _grant(app, "workflow:refund_check")
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)


async def _started_run_acts_for(app: FastAPI) -> str | None:
    """Whom the calls of the one workflow run that was started act for."""
    db = app.state.runtime.db
    async with db.connect() as conn:
        started_runs = (await conn.execute(engine_runs.select())).all()
    assert len(started_runs) == 1, f"one workflow run was to start: {started_runs}"
    people = CallPeople.on(ActingForTokens.for_dev(dev_service_signer(), service="agents"), db)
    with tenant_scope(TENANT):
        return await people.email(RunContext(thread=None, run_id=started_runs[0].id))


def _grant(app: FastAPI, tool: str) -> None:
    """The agent holds `tool` too: a helper agent (`agent:<id>`) or a workflow (`workflow:<id>`)."""
    catalog = app.state.runtime.catalog
    at = next(i for i, a in enumerate(catalog.agents) if a.id == AGENT)
    catalog.agents[at] = catalog.agents[at].model_copy(update={"tools": [*catalog.agents[at].tools, tool]})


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


def _lookup_step(step: str) -> dict[str, Any]:
    call = {"kind": "tool", "config": {"tool": "lookup_customer", "input": {"query": "C-1042"}, "result": step}}
    return {"id": step, "type": "tool", "data": {"label": step, "definition": call}}


async def test_a_workflow_test_acts_for_the_person_who_ran_it_before_and_after_its_review(desk: Desk) -> None:
    c, tools, _ = desk
    made = await c.post("/v1/workflows", json={"name": "Customer check", "trigger": "Email"}, headers=BUILDER)
    assert made.status_code == 201, made.text
    plain = [("t", "trigger"), ("review", "review"), ("done", "end"), ("stopped", "end")]
    graph = {
        "nodes": [
            *({"id": step, "type": kind, "data": {"label": step}} for step, kind in plain),
            _lookup_step("before"),
            _lookup_step("after"),
        ],
        "edges": [
            {"id": "1", "source": "t", "target": "before"},
            {"id": "2", "source": "before", "target": "review"},
            {"id": "3", "source": "review", "target": "after", "sourceHandle": "approved"},
            {"id": "4", "source": "review", "target": "stopped", "sourceHandle": "rejected"},
            {"id": "5", "source": "after", "target": "done"},
        ],
    }
    email: Json = {"sender": "ana@example.com", "subject": "Payee", "body": "Is the new payee fine?", "attachments": []}
    url = f"/v1/workflows/{made.json()['data']['id']}/test"
    res = await c.post(url, json={"graph": graph, "email": email}, headers=BUILDER)
    assert res.status_code == 200, res.text
    ran = res.json()["data"]
    assert (ran["pausesApproved"], ran["visited"]) == (
        1,
        ["t", "before", "review", "review__decide", "after", "done"],
    ), ran
    assert tools.seen == [("lookup_customer", JAMES), ("lookup_customer", JAMES)], tools.seen
    # No chat turn is behind a workflow's own step, so its calls name none.
    assert [turn for _, turn, _ in tools.turns] == [None, None], tools.turns


async def _say(c: AsyncClient, thread: str, content: str) -> str:
    """One message in a chat; the id of the run that answered it, as the chat's stream tells its reader."""
    url = f"/v1/chat/threads/{thread}/messages"
    res = await c.post(url, json={"content": content}, headers=SECOND_BUILDER)
    assert res.status_code == 200, res.text
    return str(sse_events(res.text)[0]["runId"])


async def test_a_chat_turns_calls_name_its_turn_and_run_and_the_one_after_its_review_the_turn_that_asked(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, _ = desk

    def reads_twice_then_writes(messages: list[Json], offered: list[Json]) -> Answer:
        results = trailing_tool_results(messages)
        wrote = any("reference" in r for r in results)
        # A change refused for want of a plan is planned and made again as every scripted turn does it.
        if "request_document" not in tool_names(offered) or wrote or conftest.plan_first_refused(messages):
            return scripted(messages, offered)
        if results:
            document = {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}
            return Reply(tool_calls=[ToolCall("request_document", document)])
        return Reply(tool_calls=[ToolCall("lookup_customer", {"query": q}) for q in ("C-1042", "C-2077")])

    made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=SECOND_BUILDER)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    with monkeypatch.context() as patched:
        patched.setattr(conftest, "scripted", reads_twice_then_writes)
        asked = await _say(c, thread, "Ask customer C-1042 for a proof of address.")
        assert tools.turns == [("lookup_customer", asked, asked)] * 2, tools.turns
        tools.turns.clear()
        decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    runs = (await c.get(f"/v1/threads/{thread}/runs", headers=SECOND_BUILDER)).json()["data"]
    resumed = str(runs[-1]["runId"])
    assert resumed != asked, runs
    assert tools.turns == [("request_document", asked, resumed)], tools.turns
    tools.turns.clear()
    following = await _say(c, thread, READ)
    assert tools.turns == [("lookup_customer", following, following)], tools.turns


def _then_done(step: Json) -> Json:
    """A workflow of one step and its end."""
    done: Json = {"id": "done", "kind": "end", "config": {"status": "handled"}}
    return {"entry": step["id"], "nodes": [step, done], "edges": [{"source": step["id"], "target": "done"}]}


# One tool step, so a case sends the gateway a call.
_LOOKS_UP = _then_done(
    {"id": "look", "kind": "tool", "config": {"tool": "lookup_customer", "input": {"query": "C-1042"}}}
)


async def _publish(c: AsyncClient, graph: str, definition: Json) -> None:
    made = await c.post(f"/v1/graphs/{graph}/versions", json={"definition": definition}, headers=ADMIN)
    assert made.status_code == 201, made.text


async def test_a_graph_workflow_a_chat_starts_is_handed_no_turn(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its run is the team's to read, so a step of it that named the chat's turn could put what the turn's person
    alone may read into that run. Its calls go under its own thread, run and lease number: under the chat's, the
    same write by two of the chat's cases counts as one."""
    c, tools, _app = desk
    leases = rt_of(c).leases
    assert leases is not None
    handed: list[RunContext] = []
    own: list[tuple[str, str, int]] = []
    taken: dict[str, int] = {}
    acquire, real = leases.acquire, execute

    async def counted(thread_id: str, run_id: str) -> int:
        taken[thread_id] = await acquire(thread_id, run_id)
        return taken[thread_id]

    def watched(rt: Any, row: Json, graph: Any, **run: Any) -> Any:
        handed.append(current_run_context())
        own.append((str(row["id"]), str(run["run_id"]), taken[str(row["id"])]))
        return real(rt, row, graph, **run)

    monkeypatch.setattr(leases, "acquire", counted)
    monkeypatch.setattr(child_runs, "execute", watched)
    await _publish(c, "dispute_email", _LOOKS_UP)
    made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=SECOND_BUILDER)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    # One reply first, so the chat's lease number is past a new case's and the two cannot be taken for each other.
    await _say(c, thread, READ)
    tools.claims.clear()
    for _ in range(2):
        await _say(c, thread, "Start workflow dispute_email: I was charged twice for order 4411.")
    assert [(x.turn, x.message, x.starts) for x in handed] == [(None, None, {})] * 2, handed
    assert [(x.thread, x.run_id, x.generation) for x in handed] == own, handed
    # The same call by both cases, at the same step with the same input: the thread alone keeps them apart.
    assert tools.claims == [("lookup_customer", case, "look:look") for case, _, _ in own], tools.claims
    assert len({case for case, _, _ in own}) == 2, own


async def test_a_workflow_no_chat_started_opens_child_cases_under_their_own_thread_and_lease_number(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child's writes are told apart by its thread and fenced by its lease number. Carrying the parent's, two
    children that make the same write at the same step are taken for one. Such a workflow is not among its cases'
    starters, so stopping it does not reach the agent turns in them."""
    c, tools, _app = desk
    leases = rt_of(c).leases
    assert leases is not None
    taken: dict[str, tuple[str, int]] = {}
    handed: list[RunContext] = []
    acquire, real = leases.acquire, execute

    async def counted(thread_id: str, run_id: str) -> int:
        taken[thread_id] = (run_id, await acquire(thread_id, run_id))
        return taken[thread_id][1]

    def watched(rt: Any, row: Json, graph: Any, **run: Any) -> Any:
        handed.append(current_run_context())
        return real(rt, row, graph, **run)

    monkeypatch.setattr(leases, "acquire", counted)
    monkeypatch.setattr(child_runs, "execute", watched)
    await _publish(c, "dispute_email", _LOOKS_UP)
    opens: Json = {"id": "open", "kind": "open_cases", "config": {"workflow": "dispute_email"}}
    await _publish(c, "wire_hold_review", _then_done(opens))
    parent = str(
        (await c.post("/v1/threads", json={"graph": "wire_hold_review", "metadata": {}}, headers=ADMIN)).json()["data"][
            "threadId"
        ]
    )
    matches: list[Json] = [
        {"record": {"case_no": n, "name": "Maria Lopez"}, "customer": {"customerId": f"C-{n}"}, "accounts": []}
        for n in ("1042", "2077")
    ]
    email: Json = {"from": "court@example.com", "subject": "Levy notice", "body": "Two names."}
    ran = await c.post(
        f"/v1/threads/{parent}/runs/stream", json={"input": {"email": email, "matches": matches}}, headers=ADMIN
    )
    assert ran.status_code == 200, ran.text
    cases = [t for t in taken if t != parent]
    assert len(cases) == 2, (taken, ran.text)
    # Who a Stop is asked about for each case (RunContext.starters): nobody above it.
    assert [x.starters for x in handed] == [()] * 2, handed
    # Claimed, fenced and recorded as the case's own.
    assert tools.claims == [("lookup_customer", t, "look:look") for t in cases], tools.claims
    assert tools.fenced == [(t, str(taken[t][1])) for t in cases], (tools.fenced, taken)
    assert [run for _, _, run in tools.turns] == [taken[t][0] for t in cases], tools.turns


async def test_the_calls_after_a_chats_budget_pause_name_the_turn_that_asked_and_the_run_that_goes_on(
    budget_desk: tuple[AsyncClient, Tools],
) -> None:
    c, tools = budget_desk
    made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=SECOND_BUILDER)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    usage = rt_of(c).usage
    assert usage is not None
    await usage.set_budget(thread, Budget(max_calls=1))
    first = await _say(c, thread, READ)
    assert tools.turns == [("lookup_customer", first, first)], tools.turns
    tools.turns.clear()
    # Another customer: the same read again is answered from the first and calls no tool.
    asked = await _say(c, thread, READ.replace("C-1042", "C-2077"))
    assert tools.turns == [], "the second turn waits on its spent budget"
    answered = await c.post(f"/v1/chat/threads/{thread}/budget", json={"action": "continue"}, headers=SECOND_BUILDER)
    assert answered.status_code == 200, answered.text
    runs = (await c.get(f"/v1/threads/{thread}/runs", headers=SECOND_BUILDER)).json()["data"]
    resumed = str(runs[-1]["runId"])
    assert resumed not in (first, asked), runs
    assert tools.turns == [("lookup_customer", asked, resumed)], tools.turns


async def test_an_approved_write_whose_step_pauses_on_the_budget_is_sent_once_for_the_turn_that_asked(
    budget_desk: tuple[AsyncClient, Tools], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools = budget_desk

    def reads_once_the_write_ran(messages: list[Json], offered: list[Json]) -> Answer:
        if any("reference" in r for r in trailing_tool_results(messages)):
            return Reply(tool_calls=[ToolCall("lookup_customer", {"query": "C-3003"})])
        return scripted(messages, offered)

    monkeypatch.setattr(conftest, "scripted", reads_once_the_write_ran)
    made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=SECOND_BUILDER)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    asked = await _say(c, thread, WRITE)
    assert tools.turns == [], "the write waits for its review"
    usage = rt_of(c).usage
    assert usage is not None
    await usage.set_budget(thread, Budget(max_calls=1))
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert tools.turns == [], "the approved write waits with its step on the spent budget"
    answered = await c.post(f"/v1/chat/threads/{thread}/budget", json={"action": "continue"}, headers=SECOND_BUILDER)
    assert answered.status_code == 200, answered.text
    runs = (await c.get(f"/v1/threads/{thread}/runs", headers=SECOND_BUILDER)).json()["data"]
    resumed = str(runs[-1]["runId"])
    sent = [("request_document", asked, resumed), ("lookup_customer", asked, resumed)]
    assert tools.turns == sent, tools.turns


def _start(title: str) -> ToolCall:
    return ToolCall(START, {"title": title})


def _answers(monkeypatch: pytest.MonkeyPatch, *steps: Answer) -> None:
    """The agent's model answers its next steps with `steps`, in order; every other call is scripted as usual."""
    left = [*steps]

    def script(messages: list[Json], offered: list[Json]) -> Answer:
        # A change refused for want of a plan is planned and made again as every scripted turn does it.
        if START not in tool_names(offered) or conftest.plan_first_refused(messages) or not left:
            return scripted(messages, offered)
        return left.pop(0)

    monkeypatch.setattr(conftest, "scripted", script)


async def _letter_chat(c: AsyncClient, app: FastAPI) -> str:
    _grant(app, START)
    made = await c.post("/v1/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=SECOND_BUILDER)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def _shown(c: AsyncClient, thread: str) -> list[dict[str, Any]]:
    read = await c.get(f"/v1/chat/threads/{thread}", headers=SECOND_BUILDER)
    assert read.status_code == 200, read.text
    return list(read.json()["data"]["messages"])


async def _ask(c: AsyncClient, thread: str, **body: str) -> tuple[str, dict[str, Any]]:
    """One send in a chat (`content`, with `regenerate` or `edit`); the id of the person's message it answers and the
    reply, as a reload shows them."""
    res = await c.post(f"/v1/chat/threads/{thread}/messages", json={"content": "", **body}, headers=SECOND_BUILDER)
    assert res.status_code == 200, res.text
    asked, reply = (await _shown(c, thread))[-2:]
    assert (asked["role"], reply["role"]) == ("user", "assistant"), (asked, reply)
    return str(asked["id"]), reply


LETTERS = "Write the annual review and its cover note."


async def test_a_letters_start_names_the_message_it_answers_through_regenerate_and_a_new_one_when_sent_anew(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, app = desk
    thread = await _letter_chat(c, app)
    both = Reply(tool_calls=[_start("Annual review"), _start("Cover note")])
    _answers(monkeypatch, both, "Both are started.")
    asked, reply = await _ask(c, thread, content=LETTERS)
    assert len(tools.starts) == 2, tools.what()
    sent = [*tools.starts]
    tools.starts.clear()
    # The second try reads first, starts its letters in steps of their own and titles them anew.
    look = Reply(tool_calls=[ToolCall("lookup_customer", {"query": "C-1042"})])
    titled = [Reply(tool_calls=[_start(t)]) for t in ("Annual review 2026", "Cover letter")]
    _answers(monkeypatch, look, *titled, "Both are started.")
    again, reply = await _ask(c, thread, regenerate=str(reply["id"]))
    assert again == asked, "Regenerate answers the message that was sent"
    tried, tools.starts = tools.starts, []
    _answers(monkeypatch, both, "Both are started.")
    anew, _ = await _ask(c, thread, content=LETTERS)
    new, tools.starts = tools.starts, []
    _answers(monkeypatch, both, "Both are started.")
    edited, _ = await _ask(c, thread, content=LETTERS, edit=anew)
    assert len({asked, anew, edited}) == 3, (asked, anew, edited)
    # Two starts of one step may arrive in either order, so each is known by its title.
    assert set(sent) == {("Annual review", asked, 1), ("Cover note", asked, 2)}, "sent"
    assert tried == [("Annual review 2026", asked, 1), ("Cover letter", asked, 2)], "regenerated"
    assert set(new) == {("Annual review", anew, 1), ("Cover note", anew, 2)}, "sent anew"
    assert set(tools.starts) == {("Annual review", edited, 1), ("Cover note", edited, 2)}, "edited"


async def test_a_retry_of_a_regenerated_reply_that_failed_names_the_message_that_was_sent(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regenerated reply's run holds no message of its own, and Retry runs from what that run holds."""
    c, tools, app = desk
    thread = await _letter_chat(c, app)
    _answers(monkeypatch, "Which year is it for?")
    asked, reply = await _ask(c, thread, content=LETTERS)
    refused: Json = {"code": "rate_limited", "message": "busy", "status": 429, "requestId": "req_1"}
    busy = Reply(status=429, error={"success": False, "error": refused})
    _answers(monkeypatch, Reply(tool_calls=[_start("Annual review")]), busy)
    _, failed = await _ask(c, thread, regenerate=str(reply["id"]))
    assert failed["canRetry"] and len(tools.starts) == 1, (failed, tools.what())
    _answers(monkeypatch, Reply(tool_calls=[_start("Annual review 2026")]), "It is started.")
    retried = await c.post(f"/v1/threads/{thread}/messages/{failed['id']}/retry", json={}, headers=SECOND_BUILDER)
    assert retried.status_code == 200, retried.text
    assert (await _shown(c, thread))[-1]["errorCode"] is None, "the retry did not finish"
    assert tools.starts == [("Annual review", asked, 1), ("Annual review 2026", asked, 1)], tools.starts


async def test_a_letter_started_after_a_review_is_the_replys_second_and_not_its_first(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reply goes on in a run of its own after the review, where a count from 1 would find the first letter."""
    c, tools, app = desk
    thread = await _letter_chat(c, app)
    document = {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}
    waits = Reply(tool_calls=[ToolCall("request_document", document)])
    note = Reply(tool_calls=[_start("Cover note")])
    _answers(monkeypatch, Reply(tool_calls=[_start("Annual review")]), waits, note, "Both are started.")
    asked, _ = await _ask(c, thread, content=LETTERS)
    assert len(tools.starts) == 1 and "request_document" not in tools.what(), tools.what()
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert tools.starts == [("Annual review", asked, 1), ("Cover note", asked, 2)], tools.starts


# What a file tool answers when it gives no result: the sentence itself under "error", a code beside it or none.
FILE_TOOL_ANSWERS: dict[str, dict[str, str]] = {
    "a refusal": {
        "error": "This file belongs to a knowledge base, and the person asking may not read knowledge.",
        "code": "role_required",
    },
    "a missing file": {
        "error": "No file named payee.pdf that the person asking may open is among the newest files of that name, "
        "because none has that name, or it belongs to a knowledge base and the person asking may not read knowledge, "
        "or it is an older file, so give the file's id."
    },
}


@pytest.mark.parametrize("answer", list(FILE_TOOL_ANSWERS))
async def test_a_workflow_test_shows_why_a_step_gave_no_result(desk: Desk, answer: str) -> None:
    c, tools, _ = desk
    tools.refusal = FILE_TOOL_ANSWERS[answer]
    made = await c.post("/v1/workflows", json={"name": "Customer check", "trigger": "Email"}, headers=BUILDER)
    assert made.status_code == 201, made.text
    graph = {
        "nodes": [
            {"id": "t", "type": "trigger", "data": {"label": "t"}},
            _lookup_step("before"),
            {"id": "done", "type": "end", "data": {"label": "done"}},
        ],
        "edges": [{"id": "1", "source": "t", "target": "before"}, {"id": "2", "source": "before", "target": "done"}],
    }
    email: Json = {"sender": "ana@example.com", "subject": "Payee", "body": "Is the new payee fine?", "attachments": []}
    url = f"/v1/workflows/{made.json()['data']['id']}/test"
    res = await c.post(url, json={"graph": graph, "email": email}, headers=BUILDER)
    assert res.status_code == 200, res.text
    ran = res.json()["data"]
    assert "before" in ran["visited"], ran
    assert ran["toolError"] == {
        "tool": "lookup_customer",
        "status": None,
        "code": tools.refusal.get("code"),
        "message": tools.refusal["error"],
    }, ran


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
    _grant(app, "agent:ag_branch")
    asked: list[str] = []

    def asks_a_helper_once_the_write_ran(messages: list[Json], offered: list[Json]) -> Answer:
        ran = any("reference" in r for r in trailing_tool_results(messages))
        if ran and not asked and "agent__ag_branch" in tool_names(offered):
            asked.append("ag_branch")
            return Reply(tool_calls=[ToolCall("agent__ag_branch", {"question": WRITE})])
        return scripted(messages, offered)

    monkeypatch.setattr(conftest, "scripted", asks_a_helper_once_the_write_ran)
    thread = await _held_write(c, tools, SECOND_REVIEWER, SECOND_REVIEWER)
    tools.seen.clear()
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert asked and tools.seen, f"the helper never asked for its write: {tools.seen}"
    assert tools.people() == {ANA}, tools.seen
    # The helper's write waits for a review, and the sender asked for it: somebody else has to decide it.
    own = await c.post(f"/reviews/{thread}/decision", json={"decision": "approved"}, headers=SECOND_REVIEWER)
    assert own.status_code == 403 and own.json()["error"]["code"] == "own_request", own.text


async def test_a_workflow_started_after_a_review_acts_for_the_person_who_sent_the_message(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, app = desk
    await _refund_check(c, app, monkeypatch)

    def starts_the_workflow_once_the_write_ran(messages: list[Json], offered: list[Json]) -> Answer:
        ran = any("reference" in r for r in trailing_tool_results(messages))
        if ran and "workflow__refund_check" in tool_names(offered):
            return Reply(tool_calls=[ToolCall("workflow__refund_check", {"customerId": "C-1042", "amount": 250})])
        return scripted(messages, offered)

    monkeypatch.setattr(conftest, "scripted", starts_the_workflow_once_the_write_ran)
    thread = await _held_write(c, tools, VIEWER, SECOND_BUILDER)
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert await _started_run_acts_for(app) == JANE


async def test_a_workflow_started_on_a_turn_an_api_key_sent_acts_for_nobody(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, app = desk
    await _refund_check(c, app, monkeypatch)
    thread = await _thread(c, KEY)
    assert await _send(c, thread, "Start workflow refund_check: a refund of 250 for C-1042", KEY) == "done", tools.seen
    # Not the email the key is registered under.
    assert await _started_run_acts_for(app) is None


async def test_a_turn_goes_on_after_its_pause_for_who_sent_it_whoever_answers(
    budget_desk: tuple[AsyncClient, Tools],
) -> None:
    c, tools = budget_desk
    raised = {"resume": {"decision": "approved", "budget": {"maxCalls": 100000}}}
    # An admin answers a pause on a turn an API key sent, then one on a turn a person sent.
    for sender, acts_for in ((KEY, None), (SECOND_BUILDER, JANE)):
        made = await c.post("/v1/threads", json={"graph": f"agent:{AGENT}", "budget": {"maxCalls": 1}}, headers=sender)
        assert made.status_code == 201, made.text
        thread = str(made.json()["data"]["threadId"])
        assert await _send(c, thread, READ, sender) == "done", tools.seen
        assert await _send(c, thread, READ, sender) == "interrupted", "the second turn waits on its spent budget"
        tools.seen.clear()
        answered = await c.post(f"/v1/threads/{thread}/runs/stream", json=raised, headers=ADMIN)
        assert answered.status_code == 200, answered.text
        assert tools.seen == [("lookup_customer", acts_for)], tools.seen


@pytest.mark.parametrize("may_open_reviews", [True, False], ids=["reviews open", "reviews taken away"])
async def test_a_turn_its_sender_goes_on_with_shows_the_results_they_may_open_now(
    budget_desk: tuple[AsyncClient, Tools], monkeypatch: pytest.MonkeyPatch, may_open_reviews: bool
) -> None:
    c, tools = budget_desk
    put = await c.put("/v1/chat/default-agent", json={"agentId": AGENT}, headers=ADMIN)
    assert put.status_code == 200, put.text
    asked: list[list[Json]] = []

    def lists_tasks_then_asks_for_the_write(messages: list[Json], offered: list[Json]) -> Answer:
        asked.append(messages)
        if any(m.get("role") == "tool" for m in messages):
            return "Asked for it."
        tasks, write = ToolCall("my_human_tasks", {}, id="tasks"), ToolCall("request_document", DOCUMENT)
        return Reply(tool_calls=[ToolCall("plan", PLAN), tasks, write])

    monkeypatch.setattr(conftest, "scripted", lists_tasks_then_asks_for_the_write)
    made = await c.post(
        "/v1/threads", json={"graph": f"agent:{AGENT}", "budget": {"maxCalls": 1}}, headers=SECOND_BUILDER
    )
    thread = str(made.json()["data"]["threadId"])
    assert await _send(c, thread, "What waits for me? Ask Maria for her new address too.", SECOND_BUILDER) == (
        "interrupted"
    )
    decided = await _approve(c, thread)
    assert decided.status_code == 200, decided.text
    assert len(asked) == 1, "the turn waits on its spent budget once the write ran"
    now = SECOND_BUILDER if may_open_reviews else person("jane", "team_ops", "builder", unticked=(("reviews", "view"),))
    went_on = await c.post(f"/v1/threads/{thread}/runs/stream", json={"resume": {"decision": "approved"}}, headers=now)
    assert went_on.status_code == 200, went_on.text

    assert len(asked) == 2, went_on.text
    [told] = [str(m["content"]) for m in asked[-1] if m.get("tool_call_id") == "tasks"]
    assert (told == RESULT_WITHHELD) is not may_open_reviews, told
    assert tools.what().count("request_document") == 1, tools.seen


async def test_the_approvals_of_a_workflow_an_agent_started_name_the_person_its_turn_acted_for(desk: Desk) -> None:
    c, tools, app = desk
    thread = await _thread(c, BUILDER)
    ask = "Start workflow dispute_email: I was charged twice for order 4411 and want the second charge reversed."
    assert await _send(c, thread, ask, BUILDER) == "done", tools.seen
    started = [
        t for t in await app.state.runtime.graph_store.thread_rows("dispute_email") if t.parent_thread_id == thread
    ]
    assert len(started) == 1, f"the workflow never started: {started}"
    token = service_token(
        dev_service_signer(), service="tools", audience="agents", tenant_id=TENANT, scopes=["agents:view"], team_id=TEAM
    )
    asked = await c.get(
        "/v1/review-approvals",
        params={"thread": started[0].id, "step": "s1", "inputHash": "h"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["data"]["askedBy"] == JAMES, asked.text


async def test_a_request_that_lost_its_lease_leaves_whom_the_threads_turn_acts_for(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, tools, app = desk
    thread = await _thread(c, VIEWER)
    assert await _send(c, thread, READ, VIEWER) == "done", tools.seen
    rt = app.state.runtime
    take = rt.leases.acquire

    async def stalls_past_its_lease(thread_id: str, run_id: str) -> int:
        generation = await take(thread_id, run_id)
        # The request stalls here until its lease runs out, and another run takes the thread.
        async with rt.db.begin() as conn:
            lease = thread_leases.c.thread_id == thread_id
            await conn.execute(thread_leases.update().where(lease).values(expires_at=db_now(rt.db) - 1))
        assert await Leases(rt.db, "another-process", ttl=30).acquire(thread_id, "run_that_took_over") == generation + 1
        return int(generation)

    monkeypatch.setattr(rt.leases, "acquire", stalls_past_its_lease)
    with suppress(LeaseSupersededError):
        late = {"input": {"message": READ}}
        await c.post(f"/v1/threads/{thread}/runs/stream", json=late, headers=SECOND_BUILDER)
    with tenant_scope(TENANT):
        row = await rt.graph_store.thread_row(thread)
    assert row is not None and row.meta_object()["askedBy"] == VERA, row


async def test_saved_cases_call_tools_for_the_person_who_ran_them(desk: Desk) -> None:
    """An agent's saved cases, run by a person, make each case's tool call for that person."""
    c, tools, _ = desk
    case = {"name": "reads", "input": READ, "checks": [{"type": CHECK_REPLY_CONTAINS, "text": "found"}]}
    saved = await c.put(
        f"/v1/agents/{AGENT}/eval-cases", json={"cases": [case, {**case, "name": "again"}]}, headers=BUILDER
    )
    assert saved.status_code == 200, saved.text
    ran = await c.post(f"/v1/agents/{AGENT}/eval-runs", headers=BUILDER)
    assert ran.status_code in (200, 201), ran.text
    assert tools.seen == [("lookup_customer", JAMES)] * 2, tools.seen


async def test_trying_a_drafted_agent_calls_tools_for_the_person_who_tries_it(database_url: str) -> None:
    """A drafted agent that is not saved yet, tried by a person, makes its tool call for that person."""
    offers: list[set[str]] = []

    def looks_the_customer_up(messages: list[Json], offered: list[Json]) -> Answer:
        offers.append(set(tool_names(offered)))
        if trailing_tool_results(messages):
            return "Found."
        return Reply(tool_calls=[ToolCall("lookup_customer", {"query": "C-1042"})])

    tools = Tools()
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools.handler), base_url="http://tools")
    auth = _auth(Settings(database_url=database_url, seed_dir=SEED))
    async with (
        empty_engine(database_url) as engine,
        through_gateway(engine, FakeGraphModels(), looks_the_customer_up, auth=auth, gateway=gateway) as g,
    ):
        # The test gateway prices its alias at a dollar per thousand tokens, so a call reserves about a dollar.
        rt_of(g.client).settings = rt_of(g.client).settings.model_copy(update={"agents_builder_budget_usd": CAP})
        spec = {**DRAFTED_SPEC, "toolIds": ["lookup_customer"], "loop": {"kind": "single"}}
        tried = await g.client.post("/v1/agents/spec/try", json={"spec": spec, "say": READ}, headers=BUILDER)
    assert tried.status_code == 200, tried.text
    assert tools.seen == [("lookup_customer", JAMES)], (tools.seen, tried.text, offers)


async def test_a_scheduled_job_calls_tools_for_nobody_also_after_a_person_wrote_on_its_thread(desk: Desk) -> None:
    """A scheduled job has nobody behind it: its calls act for no person, neither the one who set it up nor one who
    wrote on its thread since, while that person's own message acts for them."""
    c, tools, app = desk
    made = await c.post(f"/v1/agents/{AGENT}/jobs", json={"key": "nightly", "message": READ}, headers=ADMIN)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["threadId"])
    assert tools.seen == [("lookup_customer", None)], tools.seen
    tools.seen.clear()
    assert await _send(c, thread, READ, SECOND_BUILDER) == "done"
    assert tools.seen == [("lookup_customer", JANE)], tools.seen
    tools.seen.clear()
    with tenant_scope(TENANT), acting_as(TEAM):
        await fire_job_now(app.state.runtime, thread)
    assert tools.seen == [("lookup_customer", None)], tools.seen


async def test_a_job_for_a_later_time_is_refused_where_no_timer_is_kept(desk: Desk) -> None:
    """This desk's database keeps no timers, as SQL Server's does not yet: a job for tomorrow must not run today. The
    refusal leaves nothing behind, so the same key still starts a job for now."""
    c, tools, _ = desk
    job = {"key": "nightly", "message": READ}
    later = await c.post(f"/v1/agents/{AGENT}/jobs", json={**job, "dueAt": "2999-01-01T09:00:00Z"}, headers=ADMIN)
    assert later.status_code == 422 and tools.seen == [], (later.text, tools.seen)
    assert later.json()["error"]["message"] == "This installation can't start an agent at a later time yet.", later.text
    now = await c.post(f"/v1/agents/{AGENT}/jobs", json=job, headers=ADMIN)
    assert now.status_code == 201 and tools.seen == [("lookup_customer", None)], (now.text, tools.seen)


async def test_a_scheduled_jobs_write_runs_for_nobody_after_its_review(desk: Desk) -> None:
    """A scheduled job's write that waited for a review runs for no person once approved, not for the reviewer."""
    c, tools, _ = desk
    made = await c.post(f"/v1/agents/{AGENT}/jobs", json={"key": "nightly", "message": WRITE}, headers=ADMIN)
    assert made.status_code == 201, made.text
    tools.seen.clear()
    decided = await _approve(c, str(made.json()["data"]["threadId"]))
    assert decided.status_code == 200, decided.text
    assert ("request_document", None) in tools.seen, tools.seen
