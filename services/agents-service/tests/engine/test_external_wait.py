"""A step parked on outside work, on PostgreSQL with the real worker and the resume route, by failure mode: a
forged or misdirected token resumes a step; a second callback resumes it again; another team's event wakes a step; the
time limit leaves a wait row that a late event or callback still wakes; two resumes at once both run; a sign-in
from before a refusal, delivered late, wakes the step that refusal parked; a Full text step woken by a failed reading
reads the file again; a reading that ends before its step parks never wakes it; the link of a waiting run
is read by whoever started the run, or by the workflow's editors when nobody or a key did."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api import engine_reviews, ops_tools
from ops_agents.api.app import create_app
from ops_agents.api.auth import Principal
from ops_agents.api.chat_threads import MessageDraft
from ops_agents.api.engine_resume import resume_link, resumed
from ops_agents.api.service_events import deliver
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.tenancy import tenant_scope
from ops_contracts.chat import ToolCall
from ops_engine.definition import parse
from ops_engine.ports import ToolResult
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.worker import Worker
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.errors import Conflict
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings
from ops_store import isolation
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model
from tests.engine.test_lifecycle_rights import ADMIN, BUILDER, TENANT, VIEWER, jwks, person
from tests.engine.test_worker import CountingTools, M, drain, worker
from tests.engine.test_worker import start as start_basic
from tests.run_rows import write_run


def _flow(wid: str, seconds: float, *, trigger: str = "ops.trigger.request", ask: bool = False) -> Any:
    waits: dict[str, Any] = {"event": "extraction.finished", "key": "$.input.key", "timeoutSeconds": seconds}
    if ask:
        waits = {"prompt": "Is the refund right?", "timeoutSeconds": seconds}
    ok, late = ("replied", "timedOut") if ask else ("ok", "timeout")
    return parse(
        {
            "schemaVersion": 2,
            "id": wid,
            "nodes": [
                {"id": "start", "type": trigger, "typeVersion": 1, "parameters": {}},
                {
                    "id": "wait",
                    "type": "ops.flow.ask" if ask else "ops.flow.waitFor",
                    "typeVersion": 1,
                    "name": "Wait for the core system",
                    "parameters": waits,
                },
                {
                    "id": "done",
                    "type": "ops.flow.end",
                    "typeVersion": 1,
                    "parameters": {"outcome": "answered", "output": "$.nodes.wait.out"},
                },
                {
                    "id": "late",
                    "type": "ops.flow.end",
                    "typeVersion": 1,
                    "parameters": {"outcome": "late", "output": "$.nodes.wait.out"},
                },
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "wait", "port": "in"}},
                {"from": {"node": "wait", "port": ok}, "to": {"node": "done", "port": "in"}},
                {"from": {"node": "wait", "port": late}, "to": {"node": "late", "port": "in"}},
            ],
        }
    )


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, seed_dir=SEED)


# Two keys of team_ops with no scopes, as platform-service answers for them.
KEYS = {"ok_started_the_run": "key_starter", "ok_of_the_same_team": "key_other"}


async def introspect(api_key: str) -> dict[str, Any] | None:
    if (key_id := KEYS.get(api_key)) is None:
        return None
    return {
        "sub": key_id,
        "name": key_id,
        "tenantId": TENANT,
        "teamId": "team_ops",
        "scopes": [],
        "apiKey": {"id": key_id},
    }


@pytest.fixture
async def client(engine: AsyncEngine, settings: Settings) -> AsyncIterator[AsyncClient]:
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    app = create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        auth=auth,
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


def _worker(engine: AsyncEngine, settings: Settings, tools: CountingTools | None = None) -> Worker:
    w = worker(engine, tools or CountingTools(), InMemorySaver())
    key = settings.session_token_key.get_secret_value()
    w.host.resume_link = lambda run, waiting, seconds: resume_link(
        key,
        tenant=run.tenant_id,
        team=run.team_id,
        run_id=run.id,
        waiting=waiting,
        seconds=seconds,
    )
    return w


async def _start(engine: AsyncEngine, tenant: str, team: str, seconds: float, key: str) -> str:
    flow = _flow(f"wait_{uuid4().hex[:6]}", seconds)
    tx = EngineTransactions(engine)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            flow.id,
            name="Wait",
            definition=flow.wire(),
            digest=flow.digest(),
            now="n",
            by="a@x",
            stage="live",
            team=team,
        )
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {"id": run_id, "team_id": team, "workflow_id": flow.id, "version": version, "digest": flow.digest()}
            | {"run_key": run_id, "mode": "live", "input": {"key": key}, "created_by": "a@x"},
        )
    return run_id


async def _run(engine: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    with tenant_scope(tenant):
        return await RunStore(EngineTransactions(engine)).get(run_id) or {}


async def _event(engine: AsyncEngine, tenant: str, team: str, key: str) -> list[str]:
    with tenant_scope(tenant):
        out = await deliver(
            engine, None, name="extraction.finished", key=key, team_id=team, source="documents", actor=None,
            payload={"extractionId": key, "status": "done", "total": 1250},
        )  # fmt: skip
    return list(out["woke"])


async def test_a_callback_resumes_the_step_once_and_a_forged_or_misdirected_token_is_refused(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await _start(engine, tenant, "team_a", 600, f"ext_{uuid4().hex[:8]}")
    w = _worker(engine, settings)
    await drain(w)
    parked = await _run(engine, tenant, run_id)
    link = parked["waiting"]["payload"]["resume"]

    async def post(url: str, token: str, approved: bool = True) -> Response:
        return await client.post(url, json={"approved": approved}, headers={"Authorization": f"Bearer {token}"})

    forged = await post(link["url"], link["token"][:-4] + "AAAA")
    elsewhere = await post(link["url"].replace("/steps/wait/", "/steps/start/"), link["token"])
    real = await post(link["url"], link["token"])
    again = await post(link["url"], link["token"], approved=False)
    await drain(w)
    done = await _run(engine, tenant, run_id)
    assert parked["status"] == "waiting" and link["url"] == f"/v1/runs/{run_id}/steps/wait/resume", parked
    assert (forged.status_code, elsewhere.status_code, real.status_code, again.status_code) == (401, 401, 202, 409)
    assert again.json()["error"]["code"] == "already_resumed", again.text
    assert (done["status"], done["outcome"], done["output"]) == ("succeeded", "answered", {"approved": True}), done


async def test_an_event_wakes_the_step_of_its_own_team_only(engine: AsyncEngine, settings: Settings) -> None:
    tenant, key = f"t-{uuid4().hex[:8]}", f"ext_{uuid4().hex[:8]}"
    ours = await _start(engine, tenant, "team_a", 600, key)
    theirs = await _start(engine, tenant, "team_b", 600, key)
    w = _worker(engine, settings)
    await drain(w)
    woke = await _event(engine, tenant, "team_a", key)
    await drain(w)
    mine, other = await _run(engine, tenant, ours), await _run(engine, tenant, theirs)
    assert woke == [ours], woke
    assert (mine["status"], mine["outcome"], mine["output"]["total"]) == ("succeeded", "answered", 1250), mine
    assert other["status"] == "waiting", "another team's step keeps waiting"
    with tenant_scope(tenant):
        types = [e.type for e in await EventLog(engine).run_events(ours, ours, 0)]
    assert "waiting_external" in types and "resumed_by_event" in types, types


async def test_the_time_limit_takes_the_timeout_way_and_a_late_event_or_callback_wakes_nothing(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    tenant, key = f"t-{uuid4().hex[:8]}", f"ext_{uuid4().hex[:8]}"
    run_id = await _start(engine, tenant, "team_a", 1, key)
    w = _worker(engine, settings)
    await drain(w)
    link = (await _run(engine, tenant, run_id))["waiting"]["payload"]["resume"]
    await asyncio.sleep(1.5)
    # No worker has come to the time limit yet, so the run still reads as waiting.
    assert await _event(engine, tenant, "team_a", key) == []
    headers = {"Authorization": f"Bearer {link['token']}"}
    past_it = await client.post(link["url"], json={"approved": True}, headers=headers)
    with tenant_scope(tenant):
        events = await EventLog(engine).run_events(run_id, run_id, 0)
    await drain(w)
    timed_out = await _run(engine, tenant, run_id)
    with tenant_scope(tenant):
        left = await RunStore(EngineTransactions(engine)).waits_for("extraction.finished", key)
    woke = await _event(engine, tenant, "team_a", key)
    late = await client.post(link["url"], json={"approved": True}, headers=headers)
    assert (past_it.status_code, past_it.json()["error"]["code"]) == (409, "run_not_waiting"), past_it.text
    ignored = [e.data for e in events if e.type == "resume_ignored"]
    assert ignored == [{"source": s, "reason": "time_limit"} for s in ("event", "callback")], ignored
    assert (timed_out["status"], timed_out["outcome"]) == ("succeeded", "late"), timed_out
    assert timed_out["output"] == {"waitedFor": "extraction.finished", "key": key, "seconds": 1.0}, timed_out
    assert left == [], "the time limit clears the step's wait row"
    assert woke == [] and late.status_code == 409, (woke, late.status_code)


async def test_two_resumes_of_one_pause_run_it_once_and_record_the_second_as_ignored(
    engine: AsyncEngine, settings: Settings
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await _start(engine, tenant, "team_a", 600, f"ext_{uuid4().hex[:8]}")
    await drain(_worker(engine, settings))
    run = await _run(engine, tenant, run_id)
    with tenant_scope(tenant):
        first = await resumed(engine, run_id, "team_a", run["waiting"], {"callback": {"n": 1}}, source="callback")
        second = await resumed(engine, run_id, "team_a", run["waiting"], {"event": {"n": 2}}, source="event")
        types = [e.type for e in await EventLog(engine).run_events(run_id, run_id, 0)]
    assert (first, second) == (True, False)
    assert types.count("resumed_by_callback") == 1 and "resume_ignored" in types, types


class SignInFirst(CountingTools):
    """The gateway as it answers a person who has not granted what the call needs: refused, naming the event their
    next sign-in reports and when it refused, until `granted`."""

    def __init__(self) -> None:
        super().__init__()
        self.granted = False

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.calls.append(key)
        if self.granted:
            return ToolResult(True, {"id": input.get("customer_id")})
        event = {"name": "app_account.connected", "key": "con_sf:usr_priya", "after": now_iso()}
        details = {"connectionId": "con_sf", "connection": "Salesforce", "reason": "insufficient_scope"}
        more = {"connectedEvent": event, "teamAccount": True}
        error = {"code": "CONNECTION_NOT_LINKED", "details": details | more}
        return ToolResult(False, {"error": error}, reason="Salesforce needs Priya to connect again, allowing more.")


async def test_a_sign_in_from_before_the_refusal_delivered_late_leaves_the_run_waiting(engine: AsyncEngine) -> None:
    """Failure mode: the person's earlier sign-in reaches agents-service only after a later call of theirs was
    refused and parked; it wakes that step, the call is refused again, and the run takes its error way."""
    tenant, tools = f"t-{uuid4().hex[:8]}", SignInFirst()
    signed_in_before = now_iso()
    run_id = await start_basic(engine, tenant, {"customerId": "C-1", "amount": 250})
    w = worker(engine, tools, InMemorySaver())
    await drain(w)

    async def connected(at: str) -> list[str]:
        with tenant_scope(tenant):
            out = await deliver(
                engine, None, name="app_account.connected", key="con_sf:usr_priya", team_id="team_a",
                source="tools", actor=None, payload={"connectionId": "con_sf", "app": "Salesforce", "at": at},
            )  # fmt: skip
        return list(out["woke"])

    stale = await connected(signed_in_before)
    await drain(w)
    still = await _run(engine, tenant, run_id)
    tools.granted = True
    fresh = await connected(now_iso())
    await drain(w)
    after = await _run(engine, tenant, run_id)
    paused: dict[str, Any] = still["waiting"] or {}
    assert (stale, still["status"], paused.get("node")) == ([], "waiting", "lookup"), still
    assert fresh == [run_id] and after["waiting"]["node"] == "review", after


async def test_the_team_account_is_refused_once_the_steps_time_limit_has_passed(engine: AsyncEngine) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await start_basic(engine, tenant, {"customerId": "C-1", "amount": 250})
    w = worker(engine, SignInFirst(), InMemorySaver())
    await drain(w)
    waiting = (await _run(engine, tenant, run_id))["waiting"]
    rt: Any = SimpleNamespace(db=engine, settings=SimpleNamespace(lease_ttl_seconds=6.0))
    with tenant_scope(tenant):
        # A wait for a person's sign-in sets no time limit of its own.
        limit = {"resume": {"timeout": True}, "node": waiting["node"], "iteration": waiting["iteration"]}
        await w.queue.enqueue(run_id, "timeout", f"timeout:{run_id}:lookup:1", limit)
        with pytest.raises(Conflict) as refused:
            await engine_reviews.run_as_team_account(rt, M, run_id)
        events = [e.data for e in await EventLog(engine).run_events(run_id, run_id, 0) if e.type == "resume_ignored"]
    assert refused.value.code == "run_not_waiting"
    assert events == [{"source": "team_account", "reason": "time_limit"}], events


class SignedInBetween(SignInFirst):
    """The person signs in right after the gateway refused, before the step's wait is written: their sign-in's event
    finds no wait, and the gateway's sign-in check is all that says it happened."""

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        answer = await super().call(operation, input, key, generation, token)
        self.granted = True
        return answer

    async def signed_in(self, key: str, after: str) -> bool:
        return self.granted and key == "con_sf:usr_priya" and bool(after)


async def test_a_sign_in_between_the_refusal_and_the_park_wakes_the_step_at_once(engine: AsyncEngine) -> None:
    """Failure mode: the sign-in's event arrives before the wait row exists, finds nothing, and the run waits until
    the person's next sign-in."""
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await start_basic(engine, tenant, {"customerId": "C-1", "amount": 250})
    await drain(worker(engine, SignedInBetween(), InMemorySaver()))
    after = await _run(engine, tenant, run_id)
    paused: dict[str, Any] = after["waiting"] or {}
    assert (after["status"], paused.get("node")) == ("waiting", "review"), after


class Readings:
    """documents-service's shared reading of one file: what a GET answers, in turn, and how often the step asked."""

    def __init__(self, *now: dict[str, Any]) -> None:
        self.now, self.asked = list(now), 0

    async def reading(self, run_id: str, file_id: str, *, ocr: str, ask: bool) -> dict[str, Any]:
        self.asked += ask
        return self.now.pop(0) if len(self.now) > 1 else self.now[0]


def _reading(status: str, **more: Any) -> dict[str, Any]:
    return {
        "fileId": "fil_9", "digest": "d9", "status": status, "readerVersion": "r1",
        "settings": {"ocr": "auto", "language": "eng"}, **more,
    }  # fmt: skip


async def _full_text(engine: AsyncEngine, tenant: str) -> str:
    def end(port: str) -> dict[str, Any]:
        out = {"outcome": port, "output": "$.nodes.read.out"}
        return {"id": port, "type": "ops.flow.end", "typeVersion": 1, "parameters": out}

    flow = parse(
        {
            "schemaVersion": 2,
            "id": f"text_{uuid4().hex[:6]}",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {
                    "id": "read",
                    "type": "ops.ai.extract",
                    "typeVersion": 1,
                    "name": "Read",
                    "parameters": {"file": "fil_9", "read": "text", "ocr": True},
                },
                end("ok"),
                end("error"),
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "read", "port": "in"}},
                {"from": {"node": "read", "port": "ok"}, "to": {"node": "ok", "port": "in"}},
                {"from": {"node": "read", "port": "error"}, "to": {"node": "error", "port": "in"}},
            ],
        }
    )
    tx = EngineTransactions(engine)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            flow.id, name="Text", definition=flow.wire(), digest=flow.digest(), now="n", by="a@x", stage="live",
            team="team_a",
        )  # fmt: skip
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {"id": run_id, "team_id": "team_a", "workflow_id": flow.id, "version": version, "digest": flow.digest()}
            | {"run_key": run_id, "mode": "live", "input": {}, "created_by": "a@x"},
        )
    return run_id


async def test_a_reading_that_fails_while_parked_takes_the_error_port_without_reading_the_file_again(
    engine: AsyncEngine, settings: Settings
) -> None:
    """Woken by reading.failed, the step asked for the reading again, which reads a failed one again: it timed out or
    started a second read. It now reads the reading as it is and leaves by error with the reading's code."""
    tenant = f"t-{uuid4().hex[:8]}"
    failed = _reading("failed", error={"code": "unsupported_format", "message": "No reader for the file"})
    docs = Readings(_reading("reading"), _reading("reading"), failed)
    run_id = await _full_text(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = docs  # type: ignore[assignment]
    await drain(w)
    parked = await _run(engine, tenant, run_id)
    with tenant_scope(tenant):
        out = await deliver(
            engine, None, name="reading.failed", key="reading.failed:d9:r1:auto:eng:fil_9", team_id="team_a",
            source="documents", actor=None, payload={"fileId": "fil_9", "status": "failed"},
        )  # fmt: skip
    await drain(w)
    done = await _run(engine, tenant, run_id)
    assert parked["status"] == "waiting" and out["woke"] == [run_id], (parked["status"], out)
    assert (done["outcome"], done["output"]["code"], docs.asked) == ("error", "unsupported_format", 0), done


async def test_a_reading_that_ends_between_the_ask_and_the_park_wakes_the_step_at_once(
    engine: AsyncEngine, settings: Settings
) -> None:
    """Its reading.finished was posted before the wait was written, so nothing woke the step until its time limit."""
    tenant = f"t-{uuid4().hex[:8]}"
    page: dict[str, Any] = {"number": 1, "text": "Page 1 of 1", "blocks": []}
    docs = Readings(_reading("reading"), _reading("done", pages=[page]))
    run_id = await _full_text(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = docs  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    assert (done["status"], done["outcome"], done["output"]["text"]) == ("succeeded", "ok", "Page 1 of 1"), done


# A builder of team_ops who starts runs; BUILDER is another builder of the same team.
STARTER = person("sam", "team_ops", "builder")
SAM = "sam@harborpine.example"
STARTER_KEY, OTHER_KEY = ({"X-API-Key": k} for k in KEYS)


async def _stored_link(engine: AsyncEngine, settings: Settings, tenant: str, team: str, run_id: str) -> dict[str, str]:
    """The link a run waits with, written on its waiting payload when the worker left it out."""
    runs = RunStore(EngineTransactions(engine))
    with tenant_scope(tenant):
        waiting = (await runs.get(run_id) or {})["waiting"]
        if not (link := waiting["payload"].get("resume")):
            key = settings.session_token_key.get_secret_value()
            link = resume_link(key, tenant=tenant, team=team, run_id=run_id, waiting=waiting, seconds=600)
            await runs.update(run_id, waiting=waiting | {"payload": waiting["payload"] | {"resume": link}})
    return link


async def _parked(
    engine: AsyncEngine, settings: Settings, *, by: str, via: str | None = None, trigger: str = "ops.trigger.request",
    ask: bool = False, w: Worker | None = None,
) -> tuple[str, str, dict[str, str]]:  # fmt: skip
    """A run of team_ops waiting at its step with its link stored, started as `by` (`{wid}` is its workflow) records
    it; returns the run, its workflow and the link. `w`: the worker that parks it, for a test that runs it on."""
    flow = _flow(f"wait_{uuid4().hex[:6]}", 600, trigger=trigger, ask=ask)
    tx = EngineTransactions(engine)
    with tenant_scope(TENANT):
        version, _ = await DefinitionStore(tx).publish(
            flow.id, name="Wait", definition=flow.wire(), digest=flow.digest(), now="n", by="a@x", stage="live",
            team="team_ops",
        )  # fmt: skip
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {"id": run_id, "team_id": "team_ops", "workflow_id": flow.id, "version": version, "digest": flow.digest()}
            | {"run_key": run_id, "mode": "live", "input": {"key": f"ext_{uuid4().hex[:8]}"}}
            | {"created_by": by.format(wid=flow.id), "started_via": via},
        )
    await drain(w or _worker(engine, settings))
    return run_id, flow.id, await _stored_link(engine, settings, TENANT, "team_ops", run_id)


def _holds_link(reply: Response, link: dict[str, str]) -> bool:
    """Whether a reply carries a way to answer the step: the stored token, its URL, or any token beside a URL."""

    def found(value: Any) -> bool:
        if isinstance(value, dict):
            held = cast(dict[str, Any], value)
            return ("url" in held and "token" in held) or any(found(v) for v in held.values())
        return isinstance(value, list) and any(found(v) for v in cast(list[Any], value))

    return link["token"] in reply.text or link["url"] in reply.text or found(reply.json())


async def _reads(client: AsyncClient, who: dict[str, str], run_id: str, wid: str, link: dict[str, str]) -> str:
    """Where `who` reads the run's link: in its detail, in its row of the run list, in both or in neither."""
    detail = await client.get(f"/v1/runs/{run_id}", headers=who)
    listed = await client.get("/v1/runs", params={"workflowId": wid}, headers=who)
    assert (detail.status_code, listed.status_code) == (200, 200), (detail.text[:300], listed.text[:300])
    body: Any = listed.json()["data"]
    rows = cast(list[Any], body["data"] if isinstance(body, dict) else body)
    assert [r["id"] for r in rows] == [run_id] and detail.json()["data"]["status"] == "waiting", rows
    held = [name for name, reply in (("detail", detail), ("list", listed)) if _holds_link(reply, link)]
    return " and ".join(held) or "neither"


async def test_a_reader_who_did_not_start_a_waiting_run_reads_no_link_to_answer_it(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    run_id, wid, link = await _parked(engine, settings, by=SAM)
    seen = {
        "a viewer of the team": await _reads(client, VIEWER, run_id, wid, link),
        "another key of the team": await _reads(client, OTHER_KEY, run_id, wid, link),
    }
    assert seen == {"a viewer of the team": "neither", "another key of the team": "neither"}, seen


async def test_the_link_is_read_in_the_run_detail_by_its_starter_or_by_editors_when_nobody_started_it(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    mine = await _parked(engine, settings, by=SAM, via="start:form")
    keyed = await _parked(engine, settings, by="key:key_starter", via="start:form")
    timed = await _parked(engine, settings, by="trigger:schedule:{wid}", via="schedule", trigger="ops.trigger.schedule")
    # Mail read from a mailbox is started by the mailbox, never by the address that wrote it.
    mailed = await _parked(engine, settings, by="trigger:email:claims@harborpine.example", trigger="ops.trigger.email")
    seen = {
        "the person who started it": await _reads(client, STARTER, *mine),
        "another builder, on a run a person started": await _reads(client, BUILDER, *mine),
        "the key that started it": await _reads(client, STARTER_KEY, *keyed),
        "a builder, on a scheduled run": await _reads(client, BUILDER, *timed),
        "a viewer, on a scheduled run": await _reads(client, VIEWER, *timed),
        "a builder, on a mail run": await _reads(client, BUILDER, *mailed),
        "a viewer, on a mail run": await _reads(client, VIEWER, *mailed),
    }
    assert seen == {
        "the person who started it": "detail",
        "another builder, on a run a person started": "neither",
        "the key that started it": "detail",
        "a builder, on a scheduled run": "detail",
        "a viewer, on a scheduled run": "neither",
        "a builder, on a mail run": "detail",
        "a viewer, on a mail run": "neither",
    }, seen


async def test_a_sign_in_wait_is_not_answered_through_a_link_and_a_viewer_reads_none_on_an_ask_step(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    run_id = await start_basic(engine, tenant, {"customerId": "C-1", "amount": 250})
    w = _worker(engine, settings, SignInFirst())
    await drain(w)
    link = await _stored_link(engine, settings, tenant, "team_a", run_id)
    before = await _run(engine, tenant, run_id)
    answered = await client.post(link["url"], json={"id": "C-9"}, headers={"Authorization": f"Bearer {link['token']}"})
    await drain(w)
    after = await _run(engine, tenant, run_id)
    assert (before["status"], before["waiting"]["node"]) == ("waiting", "lookup"), before
    asked = await _parked(engine, settings, by=SAM, via="start:form", ask=True)
    seen = {
        "a sign-in wait answered through its link": "refused" if 400 <= answered.status_code < 500 else "taken",
        "a viewer, on a run waiting on Ask": await _reads(client, VIEWER, *asked),
    }
    assert seen == {
        "a sign-in wait answered through its link": "refused",
        "a viewer, on a run waiting on Ask": "neither",
    }, (seen, answered.status_code, answered.text)
    assert answered.status_code != 401, answered.text
    assert (after["status"], after["waiting"]["interruptId"]) == ("waiting", before["waiting"]["interruptId"]), after


async def test_a_wait_for_and_an_ask_step_parked_earlier_are_answered_and_the_event_names_no_person(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    reply = {"approved": True, "note": "Checked with the branch"}
    w = _worker(engine, settings)
    answers: dict[str, tuple[int, Any]] = {}
    events: dict[str, Any] = {}
    for step in ("wait for", "ask"):
        run_id, _, _ = await _parked(engine, settings, by=SAM, ask=step == "ask", w=w)
        # The link as its starter reads it, with the team's masking on: it has to answer the step as read.
        link = (await client.get(f"/v1/runs/{run_id}", headers=STARTER)).json()["data"]["waiting"]["payload"]["resume"]
        answered = await client.post(link["url"], json=reply, headers={"Authorization": f"Bearer {link['token']}"})
        await drain(w)
        done = await _run(engine, TENANT, run_id)
        with tenant_scope(TENANT):
            logged = await EventLog(engine).run_events(run_id, run_id, 0)
        answers[step] = (answered.status_code, (done["status"], done["outcome"], done["output"]))
        [events[step]] = [e.data for e in logged if e.type == "resumed_by_callback"]
    went_on = (202, ("succeeded", "answered", reply))
    assert answers == {"wait for": went_on, "ask": went_on}, answers
    for step, data in events.items():
        hashes = [v for k, v in data.items() if "hash" in k.lower() and isinstance(v, str) and v]
        assert data.get("source") and len(hashes) == 1, (step, data)
        recorded = json.dumps(data)
        assert "sam" not in recorded and "Checked with the branch" not in recorded, (step, data)


async def test_a_child_run_shows_its_link_to_whoever_started_the_first_run(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    # A viewer, who reads no link by any right over the workflow: only as the one who started the work.
    parent, _, _ = await _parked(engine, settings, by="vera@harborpine.example", via="start:form")
    child = await _parked(engine, settings, by=f"run:{parent}")
    seen = {
        "the person who started the parent": await _reads(client, VIEWER, *child),
        "another builder": await _reads(client, BUILDER, *child),
    }
    assert seen == {"the person who started the parent": "detail", "another builder": "neither"}, seen


async def test_the_editors_answer_a_wait_that_a_key_started(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    # A key may be limited to one workflow, so it cannot open a child of another, or be gone.
    w = _worker(engine, settings)
    parent, _, _ = await _parked(engine, settings, by="key:key_starter", via="start:form")
    child = await _parked(engine, settings, by=f"run:{parent}", w=w)
    orphan = await _parked(engine, settings, by="key:key_deleted")
    seen = {
        "a viewer, on the child": await _reads(client, VIEWER, *child),
        "another key, on the child": await _reads(client, OTHER_KEY, *child),
        "a builder, on the child": await _reads(client, BUILDER, *child),
        "a builder, on the run of a key that is gone": await _reads(client, BUILDER, *orphan),
    }
    assert seen == {
        "a viewer, on the child": "neither",
        "another key, on the child": "neither",
        "a builder, on the child": "detail",
        "a builder, on the run of a key that is gone": "detail",
    }, seen
    link = (await client.get(f"/v1/runs/{child[0]}", headers=BUILDER)).json()["data"]["waiting"]["payload"]["resume"]
    answered = await client.post(link["url"], json={}, headers={"Authorization": f"Bearer {link['token']}"})
    await drain(w)
    done = await _run(engine, TENANT, child[0])
    assert (answered.status_code, done["status"], done["outcome"]) == (202, "succeeded", "answered"), done


async def test_a_run_not_waiting_on_a_link_shows_its_starter_none(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    stuck, _, link = await _parked(engine, settings, by=SAM)
    with tenant_scope(TENANT):
        await RunStore(EngineTransactions(engine)).update(stuck, status="stuck")
    # A sign-in wait is not answered through a link, so a link left on it is not shown either.
    signing, _, other = await _parked(engine, settings, by=SAM, w=_worker(engine, settings))
    with tenant_scope(TENANT):
        runs = RunStore(EngineTransactions(engine))
        waiting = (await runs.get(signing) or {})["waiting"]
        await runs.update(signing, waiting=waiting | {"node": "start"})
    shown = {
        "a stuck run": _holds_link(await client.get(f"/v1/runs/{stuck}", headers=STARTER), link),
        "a step no link answers": _holds_link(await client.get(f"/v1/runs/{signing}", headers=STARTER), other),
    }
    assert shown == {"a stuck run": False, "a step no link answers": False}, shown


async def test_a_run_card_in_a_chat_reply_carries_no_link(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    run_id, _, link = await _parked(engine, settings, by=SAM, via="start:form")
    call = ToolCall(
        id="c1", name="get_run", server="ops", input={}, output={"cards": [{"type": "run", "id": run_id}]},
        status="success", duration_ms=1,
    )  # fmt: skip
    message = MessageDraft(id="m1", role="assistant", content="", at="2026-12-25T00:00:00Z", tool_calls=[call])
    starter = Principal(
        name="sam", email=SAM, team_id="team_ops", tenant_id=TENANT, team_ids=("team_ops",), role="builder",
        roles={"team_ops": "builder"},
    )  # fmt: skip
    with isolation.scope(TENANT, "team_ops"):
        await ops_tools.fill_cards(cast(Any, client)._transport.app.state.runtime, starter, [message])
    (filled,) = message.tool_calls or []
    card = cast(dict[str, Any], filled.output)["cards"][0]
    assert card["view"]["status"] == "waiting", card
    text = json.dumps(card, default=str)
    assert link["token"] not in text and link["url"] not in text, card


async def test_cancelling_retrying_or_redriving_a_run_answers_without_its_link(
    engine: AsyncEngine, settings: Settings, client: AsyncClient
) -> None:
    held: dict[str, bool] = {}
    for action in ("cancel", "retry", "redrive"):
        run_id, _, link = await _parked(engine, settings, by=SAM)
        if action != "cancel":
            # A run whose pass was lost while it waited: Stuck, still holding what it waits on.
            with tenant_scope(TENANT):
                await RunStore(EngineTransactions(engine)).update(run_id, status="stuck")
        answered = await client.post(f"/v1/runs/{run_id}/{action}", headers=ADMIN)
        assert answered.status_code == 200, (action, answered.status_code, answered.text)
        held[action] = _holds_link(answered, link)
    assert held == {"cancel": False, "retry": False, "redrive": False}, held
