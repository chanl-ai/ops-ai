# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false
"""Turns through models-service, by failure mode: a turn that runs on the runtime's alias instead of its agent's, a
request without this service's model key, a record that names a different alias or request than models-service
logged, a run whose sums cannot be read and that keeps its thread from being read, a refusal whose message
models-service wrote for a person that the turn drops or replaces, and a turn that breaks with no code and tells the
person the assistant could not be reached."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import httpx
import httpx2
import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_identity.fastapi import DEV_TENANT
from ops_service_kit.logging import captured_logging
from ops_service_kit.settings import Settings
from tests.api.test_chat import new_thread, send
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model

KEY = "mk_test_agents"


class FakeModelsService:
    """Answers OpenAI chat completions, streamed or not, with the alias it was asked for, and keeps each request."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        # (status, code) to refuse every call with, as models-service does for a key over its limit.
        self.refusal: tuple[int, str] | None = None
        # The refusal's message, as models-service words it; and a body that is not its envelope at all: a proxy's
        # page, or a proxy's JSON with a message and no code.
        self.said: str | None = None
        self.raw: str | None = None
        self.proxy: dict[str, object] | None = None
        # An exception's text for every call to break with: a fault that is no refusal and carries no code.
        self.broken: str | None = None
        # The text a streamed reply writes and the finish reason it ends on, for a reply cut off or filtered.
        self.ending: tuple[str, str] | None = None
        # Tool calls a streamed reply makes, (name, raw JSON arguments), ending as `length`: the last one's
        # arguments cut off mid-way, as a provider sends a call that ran out of tokens, or every call whole, as
        # models-service ends a Claude answer that broke its schema.
        self.cut_calls: list[tuple[str, str]] | None = None

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.broken is not None:
            raise RuntimeError(self.broken)
        if self.raw is not None:
            return httpx2.Response(502, text=self.raw, headers={"content-type": "text/html"})
        if self.proxy is not None:
            return httpx2.Response(502, json=self.proxy)
        if self.refusal is not None:
            status, code = self.refusal
            said = self.said or f"refused: {code}"
            error = {"code": code, "message": said, "status": status, "requestId": "req_1"}
            return httpx2.Response(status, json={"success": False, "error": error})
        body = json.loads(request.content)
        text = f"Answered on {body['model']}."
        usage = {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}
        head = {"id": "chatcmpl_1", "created": 1, "model": body["model"]}
        if not body.get("stream"):
            message = {"role": "assistant", "content": text}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            return httpx2.Response(200, json={**head, "object": "chat.completion", "choices": [choice], "usage": usage})
        text, finish = self.ending or (text, "stop")
        delta: dict[str, Any] = {"role": "assistant", "content": text}
        if self.cut_calls is not None:
            calls = [
                {
                    "index": i,
                    "id": f"call_{len(self.requests)}_{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": args},
                }
                for i, (name, args) in enumerate(self.cut_calls)
            ]
            delta, finish = {"role": "assistant", "content": None, "tool_calls": calls}, "length"
        chunks: list[dict[str, Any]] = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            {"choices": [], "usage": usage},
        ]
        sse = "".join(f"data: {json.dumps({**head, 'object': 'chat.completion.chunk', **c})}\n\n" for c in chunks)
        return httpx2.Response(200, text=sse + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))


@dataclass
class CallLogSums:
    """What the faked call log answers a thread's read with: the sums per run it holds, on a first page that says
    more pages follow; and each read's query."""

    # None: the page has no `byRun` member at all, as a models-service that does not sum runs answers.
    by_run: list[dict[str, Any]] | None = field(default_factory=lambda: [])
    asked: list[dict[str, str]] = field(default_factory=lambda: [])


def _aliases(sums: CallLogSums | None = None) -> httpx.AsyncClient:
    """models-service's alias list; a budget it holds none of is a 404, a budget put
    is taken, and its call log is empty unless `sums` holds a thread's."""
    rows = [{"name": "bank-standard", "kind": "chat"}, {"name": "bank-reasoning", "kind": "chat"}]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/v1/models/budgets/"):
            if request.method == "PUT":
                return httpx.Response(200, json={"success": True, "data": {}})
            return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "status": 404}})
        if request.url.path == "/v1/models/calls":
            page: dict[str, Any] = {"data": [], "pagination": {"hasNext": False}}
            if sums is not None:
                sums.asked.append(dict(request.url.params))
                page = {"data": [], "pagination": {"hasNext": True}}
                if sums.by_run is not None:
                    page["byRun"] = sums.by_run
            return httpx.Response(200, json={"success": True, "data": page})
        return httpx.Response(200, json={"success": True, "data": rows})

    return httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://models")


@pytest.fixture
def sums() -> CallLogSums | None:
    """None: the call log is empty. A test that reads a reply's spend parametrizes its own."""
    return None


@pytest.fixture
async def stack(
    tmp_path: Path, sums: CallLogSums | None
) -> AsyncIterator[tuple[AsyncClient, Runtime, FakeModelsService]]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    models = FakeModelsService()
    settings = Settings(
        database_url=url,
        seed_dir=SEED,
        models_url="http://models",
        models_key=SecretStr(KEY),
        model_alias="bank-standard",
    )
    app = create_app(
        settings,
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        models_client=_aliases(sums),
        completions_client=models.client(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client,
    ):
        yield client, cast(Runtime, app.state.runtime), models


SUMMED = {"calls": 3, "inputTokens": 4000, "cachedInputTokens": 3000, "outputTokens": 200, "cost": "0.123400"}


@pytest.mark.parametrize("sums", [CallLogSums()])
async def test_a_reply_shows_its_runs_sums_as_the_call_log_summed_them_in_one_read(
    stack: tuple[AsyncClient, Runtime, FakeModelsService], sums: CallLogSums
) -> None:
    client, _, _ = stack
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    reply = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    # A row as models-service sends it: every field of the shared usage shape, null where the call log holds none.
    row = {**SUMMED, "seconds": None, "model": None}
    sums.by_run = [{"runId": reply["runId"], "usage": row}, {"runId": "run_of_no_reply", "usage": {**row, "calls": 9}}]
    sums.asked.clear()

    reloaded = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    usage: dict[str, Any] = reloaded.get("usage") or {}
    assert {k: usage.get(k) for k in SUMMED} == {**SUMMED, "cost": "0.12"}
    # One read of the call log, of this thread's answered calls.
    assert [(q.get("threadId"), q.get("outcome")) for q in sums.asked] == [(thread["id"], "ok")], sums.asked

    trace = (await client.get(f"/v1/threads/{thread['id']}/runs/{reply['runId']}/trace")).json()["data"]
    assert {k: (trace["usage"] or {}).get(k) for k in SUMMED} == {**SUMMED, "cost": "0.12"}
    # A model step whose provider reported no cached count says null: 0 would say it read none from its cache.
    model = [s["usage"] for s in trace["steps"] if s["kind"] == "model"]
    assert model and [u["cachedInputTokens"] for u in model] == [None] * len(model), model
    # The runs list reads the same sums.
    runs = (await client.get(f"/v1/threads/{thread['id']}/runs")).json()["data"]
    assert [(r["cost"] or {}).get("cachedInputTokens") for r in runs if r["runId"] == reply["runId"]] == [3000]

    # A call log that sums no runs: the thread is read, and its reply shows no usage.
    sums.by_run = None
    bare = await client.get(f"/chat/threads/{thread['id']}")
    assert bare.status_code == 200, bare.text
    assert bare.json()["data"]["messages"][-1].get("usage") is None


@pytest.mark.parametrize("sums", [CallLogSums()])
async def test_a_run_whose_sums_cannot_be_read_shows_no_usage_and_its_thread_still_reads(
    stack: tuple[AsyncClient, Runtime, FakeModelsService], sums: CallLogSums
) -> None:
    client, _, _ = stack
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    reads = f"/chat/threads/{thread['id']}"
    run_id = (await client.get(reads)).json()["data"]["messages"][-1]["runId"]
    await send(client, thread["id"], {"content": "And for a business account?"})
    next_id = (await client.get(reads)).json()["data"]["messages"][-1]["runId"]
    # A row with no `usage`, as a models-service of another version may send it, one whose cost is no amount, and the
    # next run's, which can be read.
    sums.by_run = [
        {"runId": run_id, **SUMMED},
        {"runId": "run_other", "usage": {**SUMMED, "cost": "cost-text-51ab"}},
        {"runId": next_id, "usage": SUMMED},
    ]
    with captured_logging("agents-service") as lines:
        read = await client.get(reads)
    assert read.status_code == 200, read.text
    shown = {m["runId"]: m.get("usage") for m in read.json()["data"]["messages"] if m["role"] == "assistant"}
    assert list(shown) == [run_id, next_id] and shown[run_id] is None, shown
    assert {k: (shown[next_id] or {}).get(k) for k in SUMMED} == {**SUMMED, "cost": "0.12"}, shown
    warned = [line for line in map(json.loads, lines.getvalue().splitlines()) if line["event"] == "run_usage_unread"]
    assert [(line["level"], line["rows"]) for line in warned] == [("warning", 2)], lines.getvalue()
    assert all(text not in lines.getvalue() for text in ("0.123400", "cost-text-51ab", "run_other"))

    trace = await client.get(f"/v1/threads/{thread['id']}/runs/{run_id}/trace")
    assert (trace.status_code, trace.json()["data"]["usage"]) == (200, None), trace.text
    runs = await client.get(f"/v1/threads/{thread['id']}/runs")
    assert runs.status_code == 200, runs.text
    listed = {r["runId"]: r["cost"] and r["cost"]["inputTokens"] for r in runs.json()["data"]}
    assert listed == {run_id: None, next_id: SUMMED["inputTokens"]}, runs.text


async def test_an_agents_turn_runs_on_its_alias_with_this_services_key(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
) -> None:
    client, _, models = stack
    body = {"name": "Reasoning Desk", "role": "Answers", "model": "bank-reasoning"}
    created = await client.post("/v1/agents", json=body)
    assert created.status_code == 201, created.text
    agent = created.json()["data"]
    turn = (await client.post(f"/v1/agents/{agent['id']}/test", json={"message": "hello"})).json()["data"]
    assert (turn["model"], turn["reply"]) == ("bank-reasoning", "Answered on bank-reasoning.")
    sent = models.requests[-1]
    assert json.loads(sent.content)["model"] == "bank-reasoning"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.url.path == "/v1/models/chat/completions"
    # The tenant whose provider keys and budget the call uses: always named, never an install's default.
    assert sent.headers["x-tenant-id"] == DEV_TENANT


async def test_a_graph_turns_calls_name_its_alias_its_threads_budget_and_a_replay_key(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
) -> None:
    client, _rt, models = stack
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    # The graph turn's requests; the memory extraction after the turn runs outside the graph, with no thread.
    sent = [r for r in models.requests if "x-thread-id" in r.headers]
    # The fake's answer cites none of the thread's passages, so the end check adds one correction call.
    assert len(sent) == 2, sent
    assert {json.loads(r.content)["model"] for r in sent} == {"bank-standard"}
    assert {r.headers["x-thread-id"] for r in sent} == {thread["id"]}
    # The gateway holds the conversation's budget and answers a re-run of the same task from its record.
    assert {r.headers["x-budget-id"] for r in sent} == {f"thread:{thread['id']}"}
    assert all(r.headers["x-replay-key"].startswith(f"turn:{thread['id']}:") for r in sent), sent
    assert {r.headers["x-tenant-id"] for r in sent} == {DEV_TENANT}


@pytest.mark.parametrize(
    ("status", "code", "answered"),
    [
        (429, "rate_limited", 429),
        (429, "key_budget_exhausted", 429),
        (403, "sensitivity_not_cleared", 403),
        (502, "provider_error", 503),
        (502, "provider_auth_failed", 503),
        (429, "provider_rate_limited", 429),
        (504, "provider_timeout", 503),
    ],
)
async def test_a_refusal_answers_the_test_turn_with_its_status_and_code(
    stack: tuple[AsyncClient, Runtime, FakeModelsService], status: int, code: str, answered: int
) -> None:
    client, _, models = stack
    models.refusal = (status, code)
    res = await client.post("/v1/agents/ag_fraud/test", json={"message": "hello"})
    assert (res.status_code, res.json()["error"]["code"]) == (answered, code)
    assert len(models.requests) == 1, "a refusal is never retried"


async def test_a_refusal_ends_a_streamed_turn_with_its_code_and_a_reload_keeps_it(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
) -> None:
    client, _, models = stack
    models.refusal = (429, "rate_limited")
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    assert (events[-1]["type"], events[-1].get("code")) == ("error", "rate_limited")
    # The error model's kind and retryable reach the chat, so it offers Try again for a busy model.
    assert (events[-1].get("kind"), events[-1].get("retryable")) == ("upstream", True), events[-1]
    reloaded = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]
    assert reloaded["messages"][-1]["errorCode"] == "rate_limited", "a reload keeps the refusal's code"


SAID = "The model provider refused the account's key. An account admin checks it on Settings > Model providers."


async def test_the_message_models_service_wrote_reaches_the_test_turn_and_the_chat_reply(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
) -> None:
    client, _, models = stack
    models.refusal, models.said = (502, "provider_auth_failed"), SAID
    tested = await client.post("/v1/agents/ag_fraud/test", json={"message": "hello"})
    assert tested.json()["error"]["message"] == SAID, tested.text
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    assert (events[-1]["type"], events[-1].get("message")) == ("error", SAID)
    reloaded = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]
    assert reloaded["messages"][-1]["error"] == SAID, "a reload reads the same sentence as the stream"


@pytest.mark.parametrize(
    ("text", "finish", "code"),
    [
        ("", "length", "reply_cut_off"),
        ("The personal daily wire limit is", "length", "reply_cut_off"),
        ("", "content_filter", "reply_filtered"),
    ],
)
async def test_a_reply_cut_off_or_filtered_ends_the_turn_with_its_code_and_a_plain_sentence(
    stack: tuple[AsyncClient, Runtime, FakeModelsService], text: str, finish: str, code: str
) -> None:
    client, _, models = stack
    models.ending = (text, finish)
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    last = events[-1]
    assert (last["type"], last.get("code")) == ("error", code), last
    assert "max_tokens" not in last["message"] and "Content filter triggered" not in last["message"], last["message"]
    reloaded = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    assert reloaded["errorCode"] == code and reloaded["content"].startswith(text), reloaded


@pytest.mark.parametrize(
    "calls",
    [
        [("lookup_account", '{"account": "AC-1"}'), ("lookup_account", '{"account": "AC')],
        [("lookup_account", '{"account": "AC-1"}')],
    ],
    ids=["the last call cut off", "every call whole"],
)
async def test_a_reply_with_tool_calls_that_ended_at_length_runs_no_tool_and_ends_the_turn_as_cut_off(
    stack: tuple[AsyncClient, Runtime, FakeModelsService], calls: list[tuple[str, str]]
) -> None:
    client, _, models = stack
    models.cut_calls = calls
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": "Look up accounts AC-1 and AC-2."})
    last = events[-1]
    assert (last["type"], last.get("code")) == ("error", "reply_cut_off"), last
    reloaded: dict[str, Any] = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    # Strands ends the reply before any call starts, so the message may hold no card at all.
    cards: list[dict[str, Any]] = reloaded.get("toolCalls") or []
    assert reloaded["errorCode"] == "reply_cut_off", reloaded
    assert [c["status"] for c in cards if c["status"] == "running"] == [], cards
    # A tool that ran would have its result sent to the model in a later call.
    sent = [m for r in models.requests for m in json.loads(r.content)["messages"]]
    assert [m for m in sent if m["role"] == "tool"] == [], sent


BROKEN = "pool exhausted on db-7.internal"


async def test_a_turn_that_breaks_with_no_code_streams_internal_error_and_never_the_exception(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
) -> None:
    client, _, models = stack
    models.broken = BROKEN
    thread = await new_thread(client)
    raw, events = await send(client, thread["id"], {"content": "What is the daily wire limit for a personal account?"})
    reloaded = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]
    assert BROKEN in reloaded["messages"][-1]["error"], "the stored message keeps the exception for the builder"
    last = events[-1]
    assert last["type"] == "error" and BROKEN not in last["message"], last
    assert (last.get("code"), last.get("kind"), last.get("retryable")) == ("internal_error", "internal", False), last
    assert BROKEN not in raw, "the stream carries the exception text beside the sentence"


@pytest.mark.parametrize(
    ("raw", "proxy", "leak"),
    [
        ("<html><body>502 Bad Gateway from proxy edge-7</body></html>", None, "edge-7"),
        # A gateway's JSON has a message but no code: it is not models-service's envelope, so its text is not shown.
        (None, {"error": {"message": "upstream connect error to 10.0.0.5:443"}}, "10.0.0.5"),
        (None, {"message": "Service Unavailable at edge-9"}, "edge-9"),
    ],
)
async def test_a_body_that_is_not_models_services_envelope_is_never_shown(
    stack: tuple[AsyncClient, Runtime, FakeModelsService],
    raw: str | None,
    proxy: dict[str, object] | None,
    leak: str,
) -> None:
    client, _, models = stack
    models.raw, models.proxy = raw, proxy
    tested = await client.post("/v1/agents/ag_fraud/test", json={"message": "hello"})
    message = tested.json()["error"]["message"]
    assert leak not in message and "html" not in message, message
    assert message.startswith("The model call was refused"), message


async def test_without_a_models_key_turns_stay_on_the_direct_model(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    models = FakeModelsService()
    # models_url alone serves the alias list (publish-time checks); turns need the key too.
    app = create_app(
        Settings(database_url=str(engine.url), seed_dir=SEED, models_url="http://models"),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        models_client=_aliases(),
        completions_client=models.client(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client,
    ):
        turn = (await client.post("/v1/agents/ag_fraud/test", json={"message": "hello"})).json()["data"]
    assert turn["reply"] == "I could not find that." and models.requests == []
