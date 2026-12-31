# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
"""Retry on a failed chat reply, by failure mode: a retry that pays again for the model call the first attempt was
answered, or sends its writes under new keys; a reload that shows the question twice or keeps the failed reply; a
retry let through where it must be refused; a second retry keyed on the first retry instead of the first attempt; a
person who cannot send in the conversation retrying in it; a worker finishing a dead retry under a new key; and a
retry of a reply that ended with no answer given the same nothing from the record, or making its change again.

The first attempt is answered a tool call, then refused as busy on the call that follows the tool's result, so the
reply fails part-way with one model call already answered."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import httpx2
import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names
from ops_agent_kernel.types import TurnRequest
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.api.runs import execute
from ops_agents.store.base import metadata
from ops_agents.store.graphs import graph_runs
from ops_engine.store import WorkQueue
from ops_engine.store import metadata as engine_metadata
from ops_engine.store.tables import engine_work
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.api.test_action_roles import VIEWER, introspect
from tests.api.test_turns_through_models_service import (
    KEY,
    FakeModelsService,
    _aliases,  # pyright: ignore[reportPrivateUsage] - the same alias list, kept once
)
from tests.conftest import (
    SCRIPTED_PLAN,
    SEED,
    FakeGraphModels,
    empty_engine,
    fixture_knowledge,
    scripted,
    sse_events,
)
from tests.engine.test_chat_turns import TTL, Killed, take_over
from tests.engine.test_chat_turns import Proc as Process
from tests.engine.test_lifecycle_rights import jwks, person
from tests.model_gateway import through_gateway

QUESTION = "What is the daily wire limit for a personal account?"
STREAM = {"Accept": "text/event-stream"}
BUSY = (429, "rate_limited")
# Vera's teammate, holding the same role: the conversation is Vera's, so he may neither read nor send in it.
TEAMMATE = person("otto", "team_ops", "viewer")
# The viewer of these tests after an admin took the chat run cell off the viewer role.
VIEWER_WITHOUT_CHAT_RUN = person("vera", "team_ops", "viewer", unticked=(("chat", "run"),))

Stack = tuple[AsyncClient, Runtime, "BusyModels"]


class BusyModels(FakeModelsService):
    """Answers a reply's first call with one account lookup, then refuses the call that follows the lookup's result
    while `busy` lasts: a reply that fails part-way, with a model call already answered."""

    def __init__(self) -> None:
        super().__init__()
        # How many more calls that carry a tool result are refused, and with what.
        self.busy = 0
        self.refuses: tuple[int, str] = BUSY

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if "x-thread-id" not in request.headers or not body.get("stream"):
            return super().handle(request)  # memory extraction and the end check: answered as text
        if not any(m.get("role") == "tool" for m in body["messages"]):
            self.requests.append(request)
            return _stream(body["model"], {"tool_calls": [_LOOKUP], "content": None}, "tool_calls")
        if self.busy > 0:
            self.busy -= 1
            self.requests.append(request)
            status, code = self.refuses
            error = {"code": code, "message": f"refused: {code}", "status": status, "requestId": "req_1"}
            return httpx2.Response(status, json={"success": False, "error": error})
        return super().handle(request)

    def reply_calls(self) -> list[httpx2.Request]:
        """The requests the replies' own model calls made, in order: the streamed calls of the graph turn."""
        return [r for r in self.requests if "x-thread-id" in r.headers and json.loads(r.content).get("stream")]


_LOOKUP = {
    "index": 0,
    "id": "call_lookup",
    "type": "function",
    "function": {"name": "lookup_account", "arguments": '{"query": "CHQ-2219"}'},
}


def _stream(model: str, delta: dict[str, Any], finish: str) -> httpx2.Response:
    head = {"id": "chatcmpl_1", "created": 1, "model": model, "object": "chat.completion.chunk"}
    chunks: list[dict[str, Any]] = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}},
    ]
    sse = "".join(f"data: {json.dumps({**head, **c})}\n\n" for c in chunks)
    return httpx2.Response(200, text=sse + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})


def _settings(url: str, **more: Any) -> Settings:
    return Settings(
        database_url=url,
        seed_dir=SEED,
        models_url="http://models",
        models_key=SecretStr(KEY),
        model_alias="bank-standard",
        **more,
    )


@contextlib.asynccontextmanager
async def _started(
    engine: AsyncEngine, settings: Settings, models: BusyModels, *, saver: Any = None, auth: Auth | None = None
) -> AsyncGenerator[Process]:
    app = create_app(
        settings,
        engine=engine,
        checkpointer=saver if saver is not None else InMemorySaver(),
        graph_models=FakeGraphModels(),
        models_client=_aliases(),
        completions_client=models.client(),
        knowledge=fixture_knowledge(),
        auth=auth,
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client,
    ):
        yield Process(app, client)


async def _sqlite(tmp_path: Path) -> tuple[AsyncEngine, str]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    return engine, url


@pytest.fixture
async def stack(tmp_path: Path) -> AsyncIterator[Stack]:
    engine, url = await _sqlite(tmp_path)
    models = BusyModels()
    async with _started(engine, _settings(url), models) as p:
        yield p.client, p.rt, models


@pytest.fixture
async def signed_in(tmp_path: Path) -> AsyncIterator[Stack]:
    """`stack` with callers resolved from platform tokens, so a conversation has an owner and a teammate."""
    engine, url = await _sqlite(tmp_path)
    settings, models = _settings(url), BusyModels()
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes),
    )
    async with _started(engine, settings, models, auth=auth) as p:
        yield p.client, p.rt, models


async def _ask(client: AsyncClient, who: dict[str, str] | None = None, thread: str | None = None) -> str:
    """Sends the question in a new conversation (or `thread`) and returns the conversation's id."""
    if thread is None:
        made = await client.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=who)
        assert made.status_code == 201, made.text
        thread = str(made.json()["data"]["id"])
    sent = await client.post(
        f"/v1/chat/threads/{thread}/messages", json={"content": QUESTION}, headers={**(who or {}), **STREAM}
    )
    assert sent.status_code == 200, sent.text
    return thread


async def _messages(client: AsyncClient, thread: str, who: dict[str, str] | None = None) -> list[dict[str, Any]]:
    read = await client.get(f"/v1/chat/threads/{thread}", headers=who)
    assert read.status_code == 200, read.text
    return cast(list[dict[str, Any]], read.json()["data"]["messages"])


async def _failed(
    client: AsyncClient,
    models: BusyModels,
    who: dict[str, str] | None = None,
    *,
    code: str | None = "rate_limited",
    busy: int = 1,
) -> tuple[str, dict[str, Any]]:
    """A conversation whose one reply failed on its second model call, and that reply as a reload shows it."""
    models.busy = busy
    thread = await _ask(client, who)
    reply = (await _messages(client, thread, who))[-1]
    assert (reply["role"], reply["errorCode"]) == ("assistant", code), reply
    assert len(models.reply_calls()) == 2, "the first attempt is one answered call and one refused"
    return thread, reply


def _another_save_goes_first(monkeypatch: pytest.MonkeyPatch, models: BusyModels) -> None:
    """The first save after the reply's second model call waits too long for a row another save holds."""
    save, waits = InMemorySaver.aput, True

    async def aput(self: InMemorySaver, *args: Any) -> Any:
        nonlocal waits
        if waits and len(models.reply_calls()) == 2:
            waits = False
            raise DBAPIError("UPDATE", {}, Exception("42000", "Lock request time out. (1222) (SQLExecDirectW)"))
        return await save(self, *args)

    monkeypatch.setattr(InMemorySaver, "aput", aput)


async def _retry(client: AsyncClient, thread: str, message: str, who: dict[str, str] | None = None) -> Response:
    return await client.post(
        f"/v1/threads/{thread}/messages/{message}/retry", json={}, headers={**(who or {}), **STREAM}
    )


async def test_a_retry_repeats_the_answered_call_under_its_key_and_body_so_the_gateway_replays_it(
    stack: Stack,
) -> None:
    client, _, models = stack
    thread, failed = await _failed(client, models)
    answered, refused = models.reply_calls()
    retried = await _retry(client, thread, failed["id"])
    assert retried.status_code == 200, retried.text
    again = models.reply_calls()[2:]
    assert again, "the retry made no model call: it replayed the failed run's frames instead of running"
    first = again[0]
    # models-service answers from its record when the tenant, thread, replay key and request hash all match; the hash
    # is of the body (ops_models/replay.py request_hash), so a body that differs by one field is paid for again.
    assert first.headers["x-replay-key"] == answered.headers["x-replay-key"] == f"turn:{thread}:{failed['runId']}"
    assert json.loads(first.content) == json.loads(answered.content), "the answered call's body changed on retry"
    assert first.headers["x-thread-id"] == answered.headers["x-thread-id"]
    # The retry is a run of its own: its id is new, and only its key is the first attempt's.
    assert first.headers["x-run-id"] != answered.headers["x-run-id"], first.headers["x-run-id"]
    # The call that was refused is made anew under the same key, and the reply finishes.
    assert {r.headers["x-replay-key"] for r in again} == {refused.headers["x-replay-key"]}, again
    assert (await _messages(client, thread))[-1]["content"].startswith("Answered on"), "the retry did not finish"


async def test_a_retry_sends_its_writes_under_the_keys_the_first_attempt_had(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, models = stack
    asked: list[tuple[str, str]] = []
    real = TurnRequest.__init__

    def seen(self: TurnRequest, *args: Any, **kw: Any) -> None:
        real(self, *args, **kw)
        if not self.run_id.startswith("memory:"):  # memory extraction is a turn of its own
            asked.append((self.run_id, self.turn_id))

    monkeypatch.setattr(TurnRequest, "__init__", seen)
    thread, failed = await _failed(client, models)
    before = set(asked)
    assert before, "the first attempt started no kernel turn"
    del asked[:]
    assert (await _retry(client, thread, failed["id"])).status_code == 200
    # A write's key is run_id:turn_id:step:n (ops_agent_kernel): the same ids mean tools-service answers a write the
    # first attempt sent from its record instead of sending it again.
    assert asked and set(asked) == before, (asked, before)


@pytest.mark.parametrize("code", ["rate_limited", "unavailable"], ids=["busy_model", "another_save_went_first"])
async def test_a_reload_shows_the_question_once_and_the_retrys_reply_where_the_failed_one_was(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    client, _, models = stack
    waited = code == "unavailable"
    if waited:
        _another_save_goes_first(monkeypatch, models)
    thread, failed = await _failed(client, models, code=code, busy=0 if waited else 1)
    assert failed["canRetry"] and "SQL" not in failed["error"], failed
    assert (await _retry(client, thread, failed["id"])).status_code == 200
    shown = await _messages(client, thread)
    assert [(m["role"], m["content"]) for m in shown[:-1]] == [("user", QUESTION)], shown
    reply = shown[-1]
    assert (reply["role"], reply["errorCode"]) == ("assistant", None), reply
    assert reply["content"].startswith("Answered on"), reply
    # The failed reply is superseded: it stays in the log and is not shown, and the retry's reply is a new message.
    assert failed["id"] not in [m["id"] for m in shown] and reply["runId"] != failed["runId"], shown
    # Saves are recorded under the first attempt's turn, which is what the reply names for the turns routes.
    assert reply["turnId"] == failed["turnId"] == failed["runId"], (reply, failed)


async def _open_turn(rt: Runtime, run_id: str, *, lapsed: bool = False) -> None:
    """The failed reply's queue row as its process leaves it while still closing: claimed, its claim not lapsed; or,
    `lapsed`, claimed by a process that died with no worker to take the row over."""
    w = engine_work.c
    async with rt.db.begin() as c:
        done = await c.execute(
            engine_work.update()
            .where(w.dedupe_key == f"turn:{run_id}")
            .values(status="claimed", lease_expires_at=0 if lapsed else sa.func.coalesce(w.available_at, 0) + 3600)
        )
        assert done.rowcount == 1, "the failed reply has no queue row"


async def test_a_reply_row_whose_claim_lapsed_does_not_block_its_retry(stack: Stack) -> None:
    # Any queued or claimed row refused the retry, so on an install with no worker a dead process's row refused it
    # for ever.
    client, rt, models = stack
    thread, failed = await _failed(client, models)
    await _open_turn(rt, failed["runId"], lapsed=True)
    assert (await _retry(client, thread, failed["id"])).status_code == 200
    assert (await _messages(client, thread))[-1]["errorCode"] is None


@pytest.mark.parametrize("code", ["rate_limited", None], ids=["busy_model", "another_save_went_first"])
@pytest.mark.parametrize("kind", ["resume", "recovery"])
async def test_a_failed_reply_drawn_after_an_answer_or_a_recovery_is_not_retried_in_place(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, kind: str, code: str | None
) -> None:
    # Such a reply has no question of its own to run again under its turn; retrying it would rerun the wrong ask.
    client, rt, models = stack

    def drawn_as(*args: Any, **given: Any) -> Any:
        return execute(*args, **{**given, "kind": kind})

    if code is None:
        _another_save_goes_first(monkeypatch, models)
        # A code is what the console shows Retry by, so this reply ends without one.
        monkeypatch.setattr("ops_agents.api.routers.chat.execute", drawn_as)
    thread, failed = await _failed(client, models, code=code, busy=0 if code is None else 1)
    assert "SQL" not in failed["error"], failed
    async with rt.db.begin() as c:
        await c.execute(graph_runs.update().where(graph_runs.c.id == failed["runId"]).values(kind=kind))
    shown = (await _messages(client, thread))[-1]
    assert (shown["id"], shown["canRetry"]) == (failed["id"], False), shown
    paid = len(models.reply_calls())
    refused = await _retry(client, thread, failed["id"])
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "not_retryable"), refused.text
    assert len(models.reply_calls()) == paid, "a refused retry made a model call"


@pytest.mark.parametrize("case", ["not_failed", "not_retryable", "not_latest_reply", "run_active", "turn_unfinished"])
async def test_a_retry_that_must_not_run_is_refused_with_its_code_and_makes_no_model_call(
    stack: Stack, case: str
) -> None:
    client, rt, models = stack
    if case == "not_failed":
        thread = await _ask(client)
        reply = (await _messages(client, thread))[-1]
        assert reply["errorCode"] is None, reply
    elif case == "not_retryable":
        # A refused key does not clear by trying again (ops_contracts.errors.CODES): the person sends again instead.
        models.refuses = (403, "sensitivity_not_cleared")
        thread, reply = await _failed(client, models, code="sensitivity_not_cleared")
    else:
        thread, reply = await _failed(client, models)
    if case == "not_latest_reply":
        await _ask(client, thread=thread)
        assert (await _messages(client, thread))[-1]["errorCode"] is None, "the later reply did not finish"
    if case == "run_active":
        assert rt.leases is not None
        await rt.leases.acquire(thread, "run_still_writing")
    if case == "turn_unfinished":
        await _open_turn(rt, reply["runId"])
    paid = len(models.reply_calls())
    refused = await _retry(client, thread, reply["id"])
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, case), refused.text
    assert len(models.reply_calls()) == paid, "a refused retry made a model call"
    assert reply["id"] in [m["id"] for m in await _messages(client, thread)], "a refused retry replaced the reply"


async def test_a_retry_that_fails_again_is_retried_under_the_first_attempts_turn(stack: Stack) -> None:
    client, _, models = stack
    thread, failed = await _failed(client, models)
    models.busy = 1
    assert (await _retry(client, thread, failed["id"])).status_code == 200
    again = (await _messages(client, thread))[-1]
    assert again["errorCode"] == "rate_limited" and again["id"] != failed["id"], again
    assert (await _retry(client, thread, again["id"])).status_code == 200
    shown = await _messages(client, thread)
    assert [m["role"] for m in shown] == ["user", "assistant"] and shown[-1]["errorCode"] is None, shown
    # Three attempts, one turn: every call names the first attempt's id, so the gateway answers what any of them paid.
    keys = [r.headers["x-replay-key"] for r in models.reply_calls()]
    assert len(keys) >= 6 and set(keys) == {f"turn:{thread}:{failed['runId']}"}, keys


async def test_a_teammate_who_cannot_send_in_the_conversation_cannot_retry_in_it(signed_in: Stack) -> None:
    client, _, models = signed_in
    thread, failed = await _failed(client, models, VIEWER)
    paid = len(models.reply_calls())
    refused = await _retry(client, thread, failed["id"], TEAMMATE)
    assert refused.status_code == 404, refused.text
    assert len(models.reply_calls()) == paid, "a teammate's retry ran the reply"
    # The same request from the conversation's owner runs: the 404 above is the owner rule, not a missing route.
    assert (await _retry(client, thread, failed["id"], VIEWER)).status_code == 200
    assert (await _messages(client, thread, VIEWER))[-1]["errorCode"] is None


async def test_an_owner_whose_role_lost_chat_run_cannot_retry_their_own_reply(signed_in: Stack) -> None:
    # The route checked only the thread's owner and chat.view, so a person an admin had stopped from chatting could
    # still run a reply again, and pay for it, by retrying.
    client, _, models = signed_in
    thread, failed = await _failed(client, models, VIEWER)
    paid = len(models.reply_calls())
    refused = await _retry(client, thread, failed["id"], VIEWER_WITHOUT_CHAT_RUN)
    assert refused.status_code == 403, refused.text
    assert len(models.reply_calls()) == paid, "a refused retry ran the reply"


async def test_a_worker_finishing_a_dead_retry_keys_its_calls_on_the_first_attempts_turn(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two app instances on one PostgreSQL database stand in for two processes, as tests/engine/test_chat_turns.py
    does: the retry's process dies after its first model call was recorded, and a worker continues it."""
    saver, models = InMemorySaver(), BusyModels()
    settings = _settings(database_url, lease_ttl_seconds=TTL, sweep_interval_seconds=3600)
    async with contextlib.AsyncExitStack() as running:
        engine = await running.enter_async_context(empty_engine(database_url))
        a = await running.enter_async_context(_started(engine, settings, models, saver=saver))
        b = await running.enter_async_context(_started(engine, settings, models, saver=saver))
        thread, failed = await _failed(a.client, models)
        key = f"turn:{thread}:{failed['runId']}"
        leases = a.rt.leases
        assert leases is not None
        died: list[Response] = []
        with monkeypatch.context() as m:

            async def kept(*_a: Any, **_k: Any) -> None:
                return None

            async def lapses(*_a: Any, **_k: Any) -> bool:
                return False

            def killed(event: str, *_a: Any, **_k: Any) -> None:
                if event == "model_call":
                    raise Killed

            # The dying process lets nothing go: neither the thread's lease nor the retry's claim.
            m.setattr(leases, "release", kept)
            m.setattr(WorkQueue, "done", kept)
            m.setattr(WorkQueue, "renew", lapses)
            m.setattr("ops_agents.api.budgets.emit", killed)
            with contextlib.suppress(Killed, BaseExceptionGroup):
                died.append(await _retry(a.client, thread, failed["id"]))
        assert [r.status_code for r in died if r.status_code != 200] == [], died[0].text
        paid = len(models.reply_calls())
        assert paid >= 3, "the retry died before its model call"
        await take_over(b, thread)
        continued = models.reply_calls()[paid:]
        assert continued, "the worker made no model call for the retry it took over"
        assert {r.headers["x-replay-key"] for r in continued} == {key}, continued
        events = sse_events(died[0].text) if died else []
        assert not any(e.get("event") == "chat.done" for e in events), "the retry finished before its process died"


async def test_a_retry_after_an_empty_answer_asks_anew_where_the_reply_ended_and_makes_its_change_once(
    database_url: str,
) -> None:
    given: list[Answer] = []
    sent: list[tuple[str, str]] = []
    down = True

    def change(document: str) -> Reply:
        asked = {"customerId": "C-1042", "document": document, "reason": "Moved"}
        return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), ToolCall("request_document", asked)])

    def script(messages: list[Json], offered: list[Json]) -> Answer:
        if "request_document" not in tool_names(offered):
            return scripted(messages, offered)  # a call beside the reply's own
        if any(m.get("role") == "tool" for m in messages):
            answer: Answer = Reply(status=500, error={"error": {"message": "Down."}}) if down else "It is asked for."
        else:
            # Nothing, then the change. Any answer given anew before the change asks for another document.
            answer = Reply() if not given else change("proof of address" if len(given) == 1 else "passport")
        given.append(answer)
        return answer

    def tools(request: httpx.Request) -> httpx.Response:
        data: Any = {"access": "write", "approval": None}
        if request.url.path == "/v1/grantable-operations":
            shape = {"description": "Asks for a document", "inputSchema": {"type": "object"}, "moduleName": "Bank"}
            data = [
                {"name": "request_document", "access": "write", "requiresApproval": False, "moduleId": "m", **shape}
            ]
        elif request.url.path == "/v1/calls":
            body = json.loads(request.content)
            sent.append((body["key"], body["input"]["document"]))
            data = {"ok": True, "output": {"reference": "DOC-1"}}
        return httpx.Response(200, json={"success": True, "data": data})

    gateway = httpx.AsyncClient(transport=httpx.MockTransport(tools), base_url="http://tools")
    async with (
        empty_engine(database_url) as engine,
        through_gateway(engine, FakeGraphModels(), script, gateway=gateway) as g,
    ):
        made = await g.client.post("/v1/chat/threads", json={"agentId": "ag_dispute", "kbIds": []})
        thread = await _ask(g.client, thread=str(made.json()["data"]["id"]))
        failed = (await _messages(g.client, thread))[-1]
        assert failed["canRetry"] and failed["errorCode"] != "reply_empty", failed
        before, down = len(given), False
        assert (await _retry(g.client, thread, failed["id"])).status_code == 200
        reply = (await _messages(g.client, thread))[-1]
    assert (reply["errorCode"], reply["content"]) == (None, "It is asked for."), reply
    assert len(given) == before + 1, "only the call the reply ended on is made anew"
    # Sent again under the first attempt's key, which tools-service answers from its record.
    assert (len(set(sent)), len(sent)) == (1, 2), sent
