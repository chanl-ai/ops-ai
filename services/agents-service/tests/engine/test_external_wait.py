"""A step parked on outside work, on PostgreSQL with the real worker and the resume route, by failure mode: a
forged or misdirected token resumes a step; a second callback resumes it again; another team's event wakes a step; the
time limit leaves a wait row that a late event or callback still wakes; two resumes at once both run; a sign-in
from before a refusal, delivered late, wakes the step that refusal parked; a Full text step woken by a failed reading
reads the file again; a reading that ends before its step parks never wakes it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.app import create_app
from ops_agents.api.engine_resume import resume_link, resumed
from ops_agents.api.service_events import deliver
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.tenancy import tenant_scope
from ops_engine.definition import parse
from ops_engine.ports import ToolResult
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.worker import Worker
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model
from tests.engine.test_lifecycle_rights import introspect, jwks
from tests.engine.test_worker import CountingTools, drain, worker
from tests.engine.test_worker import start as start_basic
from tests.run_rows import write_run


def _flow(wid: str, seconds: float) -> Any:
    return parse(
        {
            "schemaVersion": 2,
            "id": wid,
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {
                    "id": "wait",
                    "type": "ops.flow.waitFor",
                    "typeVersion": 1,
                    "name": "Wait for the core system",
                    "parameters": {"event": "extraction.finished", "key": "$.input.key", "timeoutSeconds": seconds},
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
                {"from": {"node": "wait", "port": "ok"}, "to": {"node": "done", "port": "in"}},
                {"from": {"node": "wait", "port": "timeout"}, "to": {"node": "late", "port": "in"}},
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


def _worker(engine: AsyncEngine, settings: Settings) -> Worker:
    w = worker(engine, CountingTools(), InMemorySaver())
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

    async def post(url: str, token: str) -> Response:
        return await client.post(url, json={"approved": True}, headers={"Authorization": f"Bearer {token}"})

    forged = await post(link["url"], link["token"][:-4] + "AAAA")
    elsewhere = await post(link["url"].replace("/steps/wait/", "/steps/start/"), link["token"])
    real = await post(link["url"], link["token"])
    again = await post(link["url"], link["token"])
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
    await drain(w)
    timed_out = await _run(engine, tenant, run_id)
    with tenant_scope(tenant):
        left = await RunStore(EngineTransactions(engine)).waits_for("extraction.finished", key)
    woke = await _event(engine, tenant, "team_a", key)
    late = await client.post(link["url"], json={"approved": True}, headers={"Authorization": f"Bearer {link['token']}"})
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
        error = {"code": "CONNECTION_NOT_LINKED", "details": details | {"connectedEvent": event}}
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
