"""A conversation's or run's budget and the replay record, through the routes, by failure mode: two calls at once both
taking a budget's last room; a re-run paying for an answer it already has, or a stream replayed into a different
message; a changed request answered from the old record; a failed call keeping its reservation; another tenant's budget
id reaching that budget; the closing call used to keep working; a replay served past the alias's checks; a dead call's
reservation never coming back; a replay record kept past its expiry; a stream its caller closes costing nothing, or
keeping its reservation; one whose caller is gone before its first piece, or leaves while a piece is being sent, doing
so; a call whose caller leaves before the provider answers running on, or one with a replay key ending there, so that
its repeat pays again or is refused; one the provider never had being charged, or losing the attempts that failed before
it; one whose provider is slow to let go, or whose use cannot be counted, keeping its holds; a stop that cancels a reply
being sent losing how it ended; a stop that cannot wait losing a charge, or charging a call that only gave its hold
back; a stream the provider breaks keeping its reservation, or costing nothing once its usage is known; and the count of
a closed stream opening a connection for a model's tokenizer, or counting a sound as text."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import socket
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import httpx
import httpx2
import pytest
import sqlalchemy as sa
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessage
from sqlalchemy import event
from sqlalchemy.util import await_only

from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_models.app import Charge, create_models_app
from ops_models.recovery import replay_lines
from ops_models.store.budgets import Ask, Budgets
from ops_models.store.calls import CallLog
from ops_models.store.replays import Replays
from ops_models.store.tables import model_key_spend
from ops_service_kit.contract import response_checker
from ops_service_kit.logging import captured_logging
from ops_service_kit.serve import Listener, Member, Parts, Service, prepare_all, serve_all
from ops_service_kit.settings import Settings
from ops_store import isolation

from .conftest import (
    ADMIN,
    LOCAL,
    URL,
    Models,
    admin_as,
    admins,
    hangs_up,
    one_row,
    past_the_call_log_policy,
    save_key,
    service_token,
)

Handler = Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]]
ANSWER = {
    "choices": [{"message": {"role": "assistant", "content": "The dispute is open."}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
}


def _ids() -> tuple[str, str]:
    tag = uuid4().hex[:8]
    return f"thread:th_{tag}", f"turn:th_{tag}:task_1"


def _model(kind: str) -> str:
    """A model name of its own. The letter before the random part keeps eight digits in a row from standing alone: a
    log hides those as an account number, and a charge with a hidden name is not replayed."""
    return f"bank-{kind}-m{uuid4().hex[:8]}"


async def _budget(client: httpx.AsyncClient, budget_id: str, tenant: str = "local", **caps: Any) -> dict[str, Any]:
    body = {"kind": "thread", "teamId": "team_ops", "createdBy": "tests", **caps}
    r = await client.put(f"/v1/models/budgets/{budget_id}", json=body, headers=service_token(tenant))
    assert r.status_code == 200, r.text
    return await _read(client, budget_id, tenant)


async def _read(client: httpx.AsyncClient, budget_id: str, tenant: str = "local") -> dict[str, Any]:
    r = await client.get(f"/v1/models/budgets/{budget_id}", headers=service_token(tenant))
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _call(secret: str, budget_id: str, replay_key: str, tenant: str = "local", **more: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {secret}",
        "X-Tenant-Id": tenant,
        "X-Budget-Id": budget_id,
        "X-Replay-Key": replay_key,
        **more,
    }


def _ask(alias: str, said: str = "Summarise the dispute for case DSP-2210 please", **more: Any) -> dict[str, Any]:
    return {"model": alias, "messages": [{"role": "user", "content": said}], **more}


async def _alias(
    client: Any,
    alias: str,
    admin: dict[str, str],
    *,
    model: str = "gpt-up",
    kind: str = "chat",
    images: bool = False,
    **connection: str,
) -> None:
    """`alias` priced on an OpenAI-compatible connection in the admin's account, signed with its own saved key;
    `connection` changes the connection, and `images` clears the alias for more than text."""
    await save_key(client, "UPSTREAM_KEY", "sk-upstream", admin)
    conn = {"name": f"up-{uuid4().hex[:8]}", "type": "openai-compatible", "baseUrl": "http://up/v1", **connection}
    made = await client.post("/v1/models/providers", json={**conn, "keyRef": "UPSTREAM_KEY"}, headers=admin)
    assert made.status_code == 201, made.text
    version = {"providerId": made.json()["data"]["id"], "modelId": model, "clearedSensitivity": "internal"}
    priced = {**version, "inputPerMillion": "1000", "outputPerMillion": "1000", "images": images}
    r = await client.post("/v1/models/aliases", json={"name": alias, "kind": kind, **priced}, headers=admin)
    assert r.status_code == 201, r.text


@asynccontextmanager
async def _upstream(
    models: Models, handle: Handler | httpx.AsyncBaseTransport
) -> AsyncGenerator[tuple[Models, str, str]]:
    """A priced alias on an OpenAI-compatible connection answered by `handle`, and a model key: (app, alias, secret)."""
    over = handle if isinstance(handle, httpx.AsyncBaseTransport) else httpx.MockTransport(handle)
    upstream = httpx.AsyncClient(transport=over)
    app = create_models_app(models.engine, provider_secrets={"UPSTREAM_KEY": "sk-upstream"}, upstream=upstream)
    app.dependency_overrides[current_principal] = admins(current_principal)
    app.dependency_overrides[current_tenant_caller] = admins(current_tenant_caller)
    transport = httpx.ASGITransport(app=app)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(transport=transport, base_url="http://models", event_hooks=hooks) as client:
        alias = _model("up")
        await _alias(client, alias, ADMIN)
        on_app = Models(client, models.engine, app)
        _, secret = await on_app.key(budget="5")
        yield on_app, alias, secret


async def test_two_calls_at_once_on_a_budget_with_room_for_one_serve_one(models: Models) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        # The first call is with the provider, not yet settled, while the second asks the same budget.
        if not entered.is_set():
            entered.set()
            await release.wait()
        return httpx.Response(200, json=ANSWER)

    async with _upstream(models, handle) as (app, alias, secret):
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCalls=1)
        url = "/v1/models/chat/completions"
        first = asyncio.ensure_future(app.client.post(url, json=_ask(alias), headers=_call(secret, budget_id, key)))
        try:
            await asyncio.wait_for(entered.wait(), 10)
            second = await app.client.post(url, json=_ask(alias), headers=_call(secret, budget_id, key + ":b"))
        finally:
            release.set()
        served = await asyncio.wait_for(first, 10)
        after = await _read(app.client, budget_id)
    assert served.status_code == 200, served.text
    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "budget_reached"
    assert second.json()["error"]["details"]["budgetId"] == budget_id
    assert (after["spentCalls"], after["reservedTokens"]) == (1, 0)


async def test_the_same_request_under_one_replay_key_is_answered_once_streamed_or_not(models: Models) -> None:
    key_id, secret = await models.key(budget="5")
    budget_id, key = _ids()
    await _budget(models.client, budget_id, maxCalls=10)
    url = "/v1/models/chat/completions"
    first = await models.client.post(url, json=_ask("bank-standard"), headers=_call(secret, budget_id, key))
    again = await models.client.post(url, json=_ask("bank-standard"), headers=_call(secret, budget_id, key))
    assert again.status_code == 200, again.text
    assert again.headers.get("x-replayed") == "true"
    assert again.json()["choices"] == first.json()["choices"]

    # A streamed reply that called a tool, replayed as chunks an OpenAI client reads back into the same message.
    http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=models.app))
    client = AsyncOpenAI(
        base_url="http://models/v1/models",
        api_key=secret,
        max_retries=0,
        http_client=http,
        default_headers=_call(secret, budget_id, key + ":stream"),
    )
    tools = [{"type": "function", "function": {"name": "lookup_case", "parameters": {"type": "object"}}}]
    messages = [{"role": "user", "content": 'call lookup_case {"case": "DSP-2210"}'}]
    streamed: list[ChatCompletionMessage] = []
    for _ in range(2):
        async with client.chat.completions.stream(model="bank-standard", messages=messages, tools=tools) as s:  # type: ignore[arg-type]
            streamed.append((await s.get_final_completion()).choices[0].message)
    live, replayed = streamed
    assert live.tool_calls, "the scripted model called the tool"
    assert (replayed.content, replayed.tool_calls) == (live.content, live.tool_calls)
    rows = await models.calls(key_id)
    assert sorted((r["outcome"], r["cost"]) for r in rows if r["outcome"] == "replayed") == [
        ("replayed", "0.000000"),
        ("replayed", "0.000000"),
    ]
    assert sum(r["outcome"] == "ok" for r in rows) == 2, "each request reached the provider once"
    assert (await _read(models.client, budget_id))["spentCalls"] == 2


@pytest.mark.parametrize(
    ("said", "outcomes"),
    [("The dispute is open.", ["ok", "replayed", "replayed"]), ("", ["ok", "ok", "replayed"])],
    ids=["an answer", "nothing"],
)
async def test_a_repeat_is_answered_from_the_record_and_asks_anew_only_when_the_last_answer_was_empty(
    models: Models, said: str, outcomes: list[str]
) -> None:
    given = [said, "It was closed on Monday."]

    async def handle(_: httpx.Request) -> httpx.Response:
        message = {"role": "assistant", "content": given.pop(0)}
        return httpx.Response(200, json={**ANSWER, "choices": [{"message": message, "finish_reason": "stop"}]})

    async with _upstream(models, handle) as (app, alias, secret):
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCalls=10)
        read: list[tuple[str, str]] = []
        for _ in outcomes:
            headers = _call(secret, budget_id, key)
            r = await app.client.post("/v1/models/chat/completions", json=_ask(alias), headers=headers)
            assert r.status_code == 200, r.text
            how = "replayed" if r.headers.get("x-replayed") else "ok"
            read.append((how, r.json()["choices"][0]["message"]["content"]))
        after = await _read(app.client, budget_id)
    assert [how for how, _ in read] == outcomes, read
    assert read[-1][1] == (said or "It was closed on Monday."), read
    # Each answer the provider gave is charged once, and one from the record is not.
    asked = outcomes.count("ok")
    assert (after["spentCalls"], len(given)) == (asked, 2 - asked), after


async def test_two_repeats_at_once_of_an_empty_answer_keep_the_first_new_answer(models: Models) -> None:
    given = ["", "It was closed on Monday.", "It was closed last week."]
    both, second_may_end = asyncio.Event(), asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        said = given.pop(0)
        if not given:
            # Both repeats have read the empty answer and asked anew; this one ends after the other is recorded.
            both.set()
            await second_may_end.wait()
        elif said:
            await both.wait()
        message = {"role": "assistant", "content": said}
        return httpx.Response(200, json={**ANSWER, "choices": [{"message": message, "finish_reason": "stop"}]})

    async with _upstream(models, handle) as (app, alias, secret):
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCalls=10)

        async def ask() -> tuple[bool, str]:
            headers = _call(secret, budget_id, key)
            r = await app.client.post("/v1/models/chat/completions", json=_ask(alias, max_tokens=50), headers=headers)
            assert r.status_code == 200, r.text
            return "x-replayed" in r.headers, r.json()["choices"][0]["message"]["content"]

        await ask()
        repeats = [asyncio.ensure_future(ask()) for _ in range(2)]
        try:
            ended, _ = await asyncio.wait(repeats, timeout=10, return_when=asyncio.FIRST_COMPLETED)
        finally:
            second_may_end.set()
        answers = await asyncio.wait_for(asyncio.gather(*repeats), 10)
        again = await ask()
    assert [r.result() for r in ended] == [(False, "It was closed on Monday.")], answers
    assert sorted(answers) == [(False, "It was closed last week."), (False, "It was closed on Monday.")]
    assert again == (True, "It was closed on Monday."), again


async def test_a_changed_request_under_the_same_replay_key_reaches_the_provider(models: Models) -> None:
    key_id, secret = await models.key(budget="5")
    budget_id, key = _ids()
    await _budget(models.client, budget_id, maxCalls=10)
    url = "/v1/models/chat/completions"
    await models.client.post(url, json=_ask("bank-standard"), headers=_call(secret, budget_id, key))
    changed = _ask("bank-standard", "Summarise the dispute for case DSP-2211 please")
    r = await models.client.post(url, json=changed, headers=_call(secret, budget_id, key))
    assert r.status_code == 200, r.text
    assert "x-replayed" not in r.headers
    assert [row["outcome"] for row in await models.calls(key_id)] == ["ok", "ok"]


async def test_a_provider_failure_gives_its_reservation_back(models: Models) -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "upstream fell over"}})

    async with _upstream(models, handle) as (app, alias, secret):
        budget_id, key = _ids()
        before = await _budget(app.client, budget_id, maxCostUsd="5")
        for stream in (False, True):
            body = _ask(alias, stream=stream)
            r = await app.client.post("/v1/models/chat/completions", json=body, headers=_call(secret, budget_id, key))
            assert r.status_code == 502, r.text
        after = await _read(app.client, budget_id)
    held = ("reservedCostUsd", "reservedTokens", "spentCostUsd", "spentCalls")
    assert {k: after[k] for k in held} == {k: before[k] for k in held}


async def test_another_tenants_budget_id_is_not_found_and_reserves_nothing(models: Models) -> None:
    _, secret = await models.key(budget="5")
    budget_id, key = _ids()
    before = await _budget(models.client, budget_id, maxCalls=10)
    other = f"t_{uuid4().hex[:8]}"
    # Aliases are each account's: the other account has one of the same name, so the budget is what refuses.
    await _alias(models.client, "bank-standard", admin_as(other))
    r = await models.client.post(
        "/v1/models/chat/completions", json=_ask("bank-standard"), headers=_call(secret, budget_id, key, other)
    )
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == "budget_not_found"
    assert (await models.client.get(f"/v1/models/budgets/{budget_id}", headers=service_token(other))).status_code == 404
    after = await _read(models.client, budget_id)
    assert (after["reservedTokens"], after["spentCalls"]) == (before["reservedTokens"], before["spentCalls"])


async def test_a_second_closing_call_and_a_closing_call_with_tools_are_refused(models: Models) -> None:
    _, secret = await models.key(budget="5")
    budget_id, key = _ids()
    later = f"{budget_id}:z"  # sorts after budget_id, so it is reserved second
    for listed in (budget_id, later):
        await _budget(models.client, listed, maxCalls=1)
    url = "/v1/models/chat/completions"
    both = f"{budget_id},{later}"
    spent = await models.client.post(url, json=_ask("bank-standard"), headers=_call(secret, both, key))
    assert spent.status_code == 200, spent.text
    answers: list[httpx.Response] = []
    # The later budget's closing call is spent first, so a call naming both is refused there; the first budget's
    # closing call is still unspent afterwards.
    for listed, said in ((later, "Close out"), (both, "Close out both"), (budget_id, "Wrap up"), (budget_id, "Again")):
        closing = _call(secret, listed, key, **{"X-Call-Purpose": "closing"})
        answers.append(await models.client.post(url, json=_ask("bank-standard", said), headers=closing))
    tools = [{"type": "function", "function": {"name": "lookup_case", "parameters": {"type": "object"}}}]
    other = _call(secret, budget_id, key + ":other", **{"X-Call-Purpose": "closing"})
    with_tools = await models.client.post(url, json=_ask("bank-standard", tools=tools), headers=other)
    statuses = [(a.status_code, json.loads(a.text).get("error", {}).get("code")) for a in [*answers, with_tools]]
    assert statuses == [(200, None), (429, "budget_reached"), (200, None), *[(429, "budget_reached")] * 2]


async def test_a_replayed_answer_is_refused_for_data_its_alias_is_not_cleared_for(models: Models) -> None:
    _, secret = await models.key(budget="5")
    budget_id, key = _ids()
    await _budget(models.client, budget_id, maxCalls=10)
    url = "/v1/models/chat/completions"
    first = await models.client.post(url, json=_ask("bank-standard"), headers=_call(secret, budget_id, key))
    assert first.status_code == 200, first.text
    restricted = _call(secret, budget_id, key, **{"X-Data-Sensitivity": "restricted"})
    again = await models.client.post(url, json=_ask("bank-standard"), headers=restricted)
    assert again.status_code == 403, again.text
    assert again.json()["error"]["code"] == "sensitivity_not_cleared"


async def test_a_dead_calls_expired_reservation_gives_its_room_back(models: Models) -> None:
    _, secret = await models.key(budget="5")
    budget_id, key = _ids()
    await _budget(models.client, budget_id, maxCalls=1)
    # A call that reserved and whose pod then stopped: nothing settles or releases its reservation.
    past = datetime.now(UTC) - timedelta(seconds=1)
    with isolation.scope("local", None):
        held = await Budgets(models.engine).reserve("local", [budget_id], Ask(Decimal("0.01"), 100), expires_at=past)
    assert held.refusal is None and held.holds
    r = await models.client.post(
        "/v1/models/chat/completions", json=_ask("bank-standard"), headers=_call(secret, budget_id, key)
    )
    assert r.status_code == 200, r.text
    after = await _read(models.client, budget_id)
    assert (after["spentCalls"], after["reservedTokens"]) == (1, 0), after


async def test_an_expired_replay_record_is_deleted(models: Models) -> None:
    _, secret = await models.key(budget="5")
    budget_id, key = _ids()
    await _budget(models.client, budget_id, maxCalls=10)
    long_ago = datetime.now(UTC) - timedelta(days=30)
    replays = Replays(models.engine)
    with isolation.scope("local", None):
        await replays.record(
            "local", key + ":old", "a" * 64, response="{}", call_id="call_old", expires_at=long_ago + timedelta(days=1)
        )
    r = await models.client.post(
        "/v1/models/chat/completions", json=_ask("bank-standard"), headers=_call(secret, budget_id, key)
    )
    assert r.status_code == 200, r.text
    with isolation.scope("local", None):
        kept = await replays.find("local", key + ":old", "a" * 64, long_ago)
    assert kept is None, "the record past its expiry still holds completion text"


# A tool whose description is many times the message's size, so a count of the input that leaves tools out is far
# under the message's own character count.
LOOKUP = {
    "type": "function",
    "function": {
        "name": "lookup_case",
        "description": "Looks up one dispute case by its reference and returns its status, owner and history. " * 40,
        "parameters": {"type": "object", "properties": {"case": {"type": "string"}}, "required": ["case"]},
    },
}


def _frame(delta: dict[str, Any]) -> bytes:
    chunk = {"id": "up-1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta}]}
    return f"data: {json.dumps(chunk)}\n\n".encode()


WORDS = [_frame({"role": "assistant", "content": text}) for text in ("The dispute ", "for case DSP-2210 ", "is open ")]
USAGE = {"prompt_tokens": 12, "completion_tokens": 9, "total_tokens": 21}
WHOLE = [*WORDS, f"data: {json.dumps({'id': 'up-1', 'choices': [], 'usage': USAGE})}\n\n".encode(), b"data: [DONE]\n\n"]
# A tool call cut inside its arguments: the name, then the start of the JSON.
call_delta = {"index": 0, "id": "call_1", "type": "function", "function": {"name": "lookup_case", "arguments": ""}}
INSIDE_ARGUMENTS = [
    _frame({"role": "assistant", "tool_calls": [call_delta]}),
    _frame({"tool_calls": [{"index": 0, "function": {"arguments": '{"case": "DSP-22'}}]}),
    _frame({"tool_calls": [{"index": 0, "function": {"arguments": "10 and every linked"}}]}),
]


class _SendsThen(httpx.AsyncByteStream):
    """A provider stream that sends `frames`, then stays open and silent, or drops when `drops`. Its close waits for
    `lets_go`, when given."""

    def __init__(self, frames: list[bytes], *, drops: bool = False, lets_go: asyncio.Event | None = None) -> None:
        self.frames, self.drops, self.lets_go = frames, drops, lets_go
        self.closed = False
        # The task that closed it: a stream left to its last reference is closed by a task the loop makes for that.
        self.closer: asyncio.Task[Any] | None = None

    async def aclose(self) -> None:
        self.closed, self.closer = True, asyncio.current_task()
        if self.lets_go is not None:
            await self.lets_go.wait()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for frame in self.frames:
            yield frame
        if self.drops:
            raise httpx.ReadError("connection reset")
        await asyncio.Event().wait()


def _streams(body: httpx.AsyncByteStream | list[bytes]) -> httpx.Response:
    sent = body if isinstance(body, httpx.AsyncByteStream) else httpx.ByteStream(b"".join(body))
    return httpx.Response(200, stream=sent, headers={"content-type": "text/event-stream"})


async def _holds(models: Models, key_id: str) -> list[str]:
    """The key's holds on its caps that are still in place."""
    held = sa.select(model_key_spend.c.period).where(
        model_key_spend.c.key_id == key_id, model_key_spend.c.period.like("hold:%")
    )
    async with models.engine.connect() as c:
        return [str(p) for p in (await c.execute(held)).scalars()]


async def _written(models: Models, key_id: str) -> list[tuple[str, str | None, int, Decimal]]:
    """The key's rows as written, failed attempts included, which the calls route leaves out."""
    q = sa.text("SELECT outcome, reason, input_tokens, cost FROM model_call_log WHERE key_id = :k ORDER BY outcome")
    async with models.engine.connect() as c, past_the_call_log_policy(c):
        return [(r.outcome, r.reason, r.input_tokens, Decimal(str(r.cost))) for r in await c.execute(q, {"k": key_id})]


async def test_a_stream_its_caller_closes_is_charged_for_the_text_it_gave_and_holds_nothing(models: Models) -> None:
    hits: list[bool] = []

    async def handle(_: httpx.Request) -> httpx.Response:
        hits.append(True)
        return _streams(_SendsThen(WORDS) if len(hits) == 1 else WHOLE)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="5")
        headers = _call(secret, budget_id, key)
        await hangs_up(app, _ask(alias, stream=True), headers, after=len(WORDS))
        row = await one_row(app, key_id)
        after = await _read(app.client, budget_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
        again = await app.client.post(URL, json=_ask(alias, stream=True), headers=headers)
    assert (row["outcome"], row["reason"]) == ("ok", "client_closed"), row
    assert row["inputTokens"] > 0 and row["outputTokens"] > 0, row
    cost = Decimal(row["cost"])
    assert cost > 0 and spent == cost, (row, spent)
    assert (Decimal(after["spentCostUsd"]), after["spentCalls"]) == (cost, 1), after
    assert (Decimal(after["reservedCostUsd"]), after["reservedTokens"], held) == (0, 0, []), (after, held)
    assert (again.status_code, "x-replayed" in again.headers, len(hits)) == (200, False, 2), again.text


async def test_a_stream_closed_inside_a_tool_calls_arguments_is_charged_for_them_and_the_tools_sent(
    models: Models,
) -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(_SendsThen(INSIDE_ARGUMENTS))

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        body = _ask(alias, stream=True, tools=[LOOKUP])
        headers = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        await hangs_up(app, body, headers, after=len(INSIDE_ARGUMENTS))
        row = await one_row(app, key_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
    assert (row["outcome"], row["reason"]) == ("ok", "client_closed"), row
    assert row["outputTokens"] > 0, "the reply was a tool call's name and arguments only"
    assert row["inputTokens"] > len(json.dumps(body["messages"])), "the tools sent are part of the input"
    assert spent == Decimal(row["cost"]) > 0 and held == [], (row, spent, held)


async def test_a_stream_the_provider_breaks_gives_its_reservation_back_and_costs_nothing(models: Models) -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(_SendsThen(WORDS, drops=True))

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        budget_id, key = _ids()
        before = await _budget(app.client, budget_id, maxCostUsd="5")
        r = await app.client.post(URL, json=_ask(alias, stream=True), headers=_call(secret, budget_id, key))
        after = await _read(app.client, budget_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
    assert r.status_code == 200 and "is open" in r.text and "[DONE]" not in r.text, r.text
    kept = ("reservedCostUsd", "reservedTokens", "spentCostUsd", "spentCalls")
    assert {k: after[k] for k in kept} == {k: before[k] for k in kept}
    assert (spent, held) == (0, []), (spent, held)


async def test_a_stream_the_provider_breaks_after_its_usage_is_charged_that_usage_once(models: Models) -> None:
    counted = [*WORDS, f"data: {json.dumps({'id': 'up-1', 'choices': [], 'usage': USAGE})}\n\n".encode()]

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(_SendsThen(counted, drops=True))

    async with _upstream(models, handle) as (app, _, _):
        alias = _model("azure")
        # This kind's usage is read as the frame passes, not at the stream's end.
        at: dict[str, Any] = {"type": "azure-openai", "baseUrl": "http://bank.openai.azure.example", "apiVersion": "v1"}
        await _alias(app.client, alias, ADMIN, **at)
        key_id, secret = await app.key(budget="50")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="50")
        r = await app.client.post(URL, json=_ask(alias, stream=True), headers=_call(secret, budget_id, key))
        row = await one_row(app, key_id)
        after = await _read(app.client, budget_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
    assert r.status_code == 200 and "[DONE]" not in r.text, r.text
    assert (row["outcome"], row["reason"]) == ("ok", "provider_unreachable"), row
    assert (row["inputTokens"], row["outputTokens"]) == (12, 9), row
    cost = Decimal(row["cost"])
    assert (spent, Decimal(after["spentCostUsd"]), after["spentCalls"]) == (cost, cost, 1) and cost > 0, (spent, after)
    assert (Decimal(after["reservedCostUsd"]), after["reservedTokens"], held) == (0, 0, []), (after, held)


async def test_a_caller_gone_before_the_first_piece_pays_for_what_was_written_and_holds_nothing(
    models: Models,
) -> None:
    stream = _SendsThen(WORDS)

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(stream)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="50")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="50")
        await hangs_up(app, _ask(alias, stream=True), _call(secret, budget_id, key), after=0)
        row = await one_row(app, key_id)
        after = await _read(app.client, budget_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
    assert (row["outcome"], row["reason"]) == ("ok", "client_closed"), row
    # The first piece shown is one or two words.
    assert row["inputTokens"] > 0 and row["outputTokens"] >= 2, row
    cost = Decimal(row["cost"])
    assert spent == cost > 0, (row, spent)
    assert (Decimal(after["spentCostUsd"]), after["spentCalls"]) == (cost, 1), after
    assert (Decimal(after["reservedCostUsd"]), after["reservedTokens"], held) == (0, 0, []), (after, held)
    assert stream.closed, "the provider is left writing"


async def test_a_slow_caller_who_leaves_is_charged_and_lets_the_provider_go_at_once(models: Models) -> None:
    stream = _SendsThen(WORDS)

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(stream)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        headers = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        at_charge: list[bool] = []

        def charging(_c: object, _cur: object, statement: str, *_: object) -> None:
            if statement.upper().startswith("INSERT INTO MODEL_CALL_LOG"):
                at_charge.append(stream.closed)

        event.listen(models.engine.sync_engine, "before_cursor_execute", charging)
        # Nothing but the call's own end may close the reply: not a later garbage collection.
        gc.collect()
        gc.disable()
        try:
            await hangs_up(app, _ask(alias, stream=True), headers, after=2, slow=True)
            closed, rows = stream.closed, await app.calls(key_id)
        finally:
            gc.enable()
            event.remove(models.engine.sync_engine, "before_cursor_execute", charging)
        held = await _holds(models, key_id)
    assert [(r["outcome"], r["reason"], r["outputTokens"] > 0) for r in rows] == [("ok", "client_closed", True)], rows
    assert (closed, held) == (True, [])
    assert at_charge == [True], "the provider is held open while the charge is written"
    assert stream.closer is asyncio.current_task(), "the call leaves the provider's stream for the loop to close"


@pytest.mark.parametrize("streamed", [True, False], ids=["a stream", "a whole reply"])
async def test_a_caller_who_leaves_before_the_provider_answers_ends_the_call_at_once(
    models: Models, streamed: bool
) -> None:
    stream, asked, gone = _SendsThen([]), asyncio.Event(), asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        asked.set()
        return _streams(stream)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="5")
        body, headers = _ask(alias, stream=streamed), _call(secret, budget_id, key)
        if not streamed:
            # With a replay key a whole reply runs to its end, for the repeat to find, and a budget needs that key.
            headers = {"Authorization": f"Bearer {secret}", **LOCAL}
        call = asyncio.ensure_future(hangs_up(app, body, headers, after=1, gone=gone))
        await asyncio.wait_for(asked.wait(), 10)
        gone.set()
        ended, _ = await asyncio.wait({call}, timeout=3)
        closed, rows = stream.closed, await app.calls(key_id)
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        after = await _read(app.client, budget_id)
        held = await _holds(models, key_id)
    assert (len(ended), closed) == (1, True), "the provider works on for a caller who left"
    # The request was sent, so its input is counted; no output is known.
    assert [(r["outcome"], r["reason"], r["inputTokens"] > 0, r["outputTokens"]) for r in rows] == [
        ("ok", "client_closed", True, 0)
    ], rows
    assert held == []
    if streamed:
        assert (after["spentCalls"], Decimal(after["reservedCostUsd"])) == (1, 0), after


@pytest.mark.parametrize("said", [[], WORDS], ids=["before the first piece", "a piece is being sent"])
async def test_a_caller_who_leaves_is_charged_while_the_provider_still_holds_its_stream_open(
    models: Models, said: list[bytes]
) -> None:
    asked, gone, lets_go = asyncio.Event(), asyncio.Event(), asyncio.Event()
    stream = _SendsThen(said, lets_go=lets_go)

    async def handle(_: httpx.Request) -> httpx.Response:
        asked.set()
        return _streams(stream)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="5")
        body, headers = _ask(alias, stream=True), _call(secret, budget_id, key)
        call = asyncio.ensure_future(hangs_up(app, body, headers, after=2, slow=True, gone=gone))
        await asyncio.wait_for((gone if said else asked).wait(), 10)
        gone.set()
        try:
            row = await one_row(app, key_id)
            after, held = await _read(app.client, budget_id), await _holds(models, key_id)
            closing = (stream.closed, call.done())
        finally:
            lets_go.set()
            await call
    assert (row["outcome"], row["reason"], row["outputTokens"] > 0) == ("ok", "client_closed", bool(said)), row
    assert (after["spentCalls"], Decimal(after["reservedCostUsd"]), held) == (1, 0, []), (after, held)
    assert closing == (True, False), "the provider let its stream go before the charge was read"


@pytest.mark.parametrize(
    ("connecting", "failed"),
    [(True, []), (False, [("retried", "provider_rate_limited", 0, Decimal(0))])],
    ids=["the connection is being made", "the next attempt has not begun"],
)
async def test_a_caller_who_leaves_while_the_provider_has_no_request_pays_nothing(
    models: Models, connecting: bool, failed: list[tuple[str, str, int, Decimal]]
) -> None:
    reached, gone = asyncio.Event(), asyncio.Event()

    async def silent(_: asyncio.StreamReader, back: asyncio.StreamWriter) -> None:
        reached.set()
        await gone.wait()
        back.close()

    async def busy(_: httpx.Request) -> httpx.Response:
        reached.set()
        return httpx.Response(429, json={"error": {"message": "slow down"}}, headers={"retry-after": "5"})

    # A real connection to a server that takes it and never answers the TLS greeting. A socket's path is short.
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        server = await asyncio.start_unix_server(silent, f"{folder}/s")
        over = httpx.AsyncHTTPTransport(uds=f"{folder}/s") if connecting else busy
        async with server, _upstream(models, over) as (app, _, _):
            alias = _model("tls")
            await _alias(app.client, alias, ADMIN, baseUrl="https://up/v1")
            key_id, secret = await app.key(budget="50")
            budget_id, key = _ids()
            await _budget(app.client, budget_id, maxCostUsd="50")
            body, headers = _ask(alias, stream=True), _call(secret, budget_id, key)
            call = asyncio.ensure_future(hangs_up(app, body, headers, after=1, gone=gone))
            await asyncio.wait_for(reached.wait(), 10)
            # Past the first attempt's failure, well inside the provider's wait of 5 seconds.
            await asyncio.wait({call}, timeout=1.5)
            gone.set()
            await call
            rows, held = await _written(models, key_id), await _holds(models, key_id)
            after = await _read(app.client, budget_id)
    assert rows == [("error", "client_closed", 0, Decimal(0)), *failed]
    assert (after["spentCalls"], Decimal(after["reservedCostUsd"]), held) == (0, 0, []), (after, held)


async def test_a_whole_reply_with_a_replay_key_is_recorded_for_the_repeat_when_its_caller_leaves(
    models: Models,
) -> None:
    asked, answers, gone, hits = asyncio.Event(), asyncio.Event(), asyncio.Event(), 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal hits
        hits += 1
        asked.set()
        await answers.wait()
        return httpx.Response(200, json=ANSWER)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="50")
        budget_id, key = _ids()
        # Room for one call: a repeat that is not answered from the record is refused.
        await _budget(app.client, budget_id, maxCalls=1)
        headers = _call(secret, budget_id, key)
        call = asyncio.ensure_future(hangs_up(app, _ask(alias), headers, after=1, gone=gone))
        await asyncio.wait_for(asked.wait(), 10)
        gone.set()
        # Long enough for the app to have heard of it.
        await asyncio.wait({call}, timeout=0.3)
        answers.set()
        await call
        again = await app.client.post(URL, json=_ask(alias), headers=headers)
        rows, held = await app.calls(key_id), await _holds(models, key_id)
    said = again.json().get("choices", [{}])[0].get("message", {}).get("content")
    assert (again.status_code, again.headers.get("x-replayed"), said) == (200, "true", "The dispute is open."), (
        again.text
    )
    assert sorted((r["outcome"], r["reason"], r["inputTokens"], r["outputTokens"]) for r in rows) == [
        ("ok", None, 12, 4),
        ("replayed", None, 0, 0),
    ], rows
    assert (hits, held) == (1, [])


async def test_a_closed_stream_whose_use_cannot_be_counted_gives_back_what_it_held(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = _SendsThen(WORDS)

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(stream)

    def uncounted(*_: object) -> None:
        raise ValueError("no count")

    monkeypatch.setattr("ops_models.app.used_tokens", uncounted)
    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        headers = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        with pytest.raises(ValueError, match="no count"):
            await hangs_up(app, _ask(alias, stream=True), headers, after=2, slow=True)
        rows, held = await app.calls(key_id), await _holds(models, key_id)
    assert ([(r["outcome"], r["reason"]) for r in rows], held) == ([("error", "provider_error")], []), (rows, held)
    assert stream.closed


async def test_a_stop_that_cancels_a_reply_being_sent_waits_for_how_it_ended(
    models: Models,
) -> None:
    stream, sending = _SendsThen(WORDS), asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(stream)

    async with _upstream(models, handle) as (app, alias, _):
        key_id, secret = await app.key(budget="5")
        headers = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        lifespan = app.app.router.lifespan_context(app.app)
        await lifespan.__aenter__()
        before = asyncio.all_tasks()
        gc.collect()
        gc.disable()
        try:
            call = asyncio.ensure_future(
                hangs_up(app, _ask(alias, stream=True), headers, after=2, slow=True, stays=sending)
            )
            await asyncio.wait_for(sending.wait(), 10)
            # As the server does past its grace: it cancels the request and stops the app without waiting for it.
            call.cancel()
            await lifespan.__aexit__(None, None, None)
            closed = stream.closed
            # The process ends here, and what it had not written with it.
            left = asyncio.all_tasks() - before
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
        finally:
            gc.enable()
        rows, spent = await app.calls(key_id), await app.spent(key_id)
        held = await _holds(models, key_id)
    assert [(r["outcome"], r["reason"], r["outputTokens"] > 0) for r in rows] == [("ok", "client_closed", True)], rows
    assert (closed, held, spent > 0) == (True, [], True)


@pytest.mark.parametrize("asked", ["a stream", "a whole reply", "embeddings"])
async def test_a_call_cancelled_before_the_provider_answers_costs_nothing_and_holds_nothing(
    models: Models, asked: str
) -> None:
    entered = asyncio.Event()

    async def handle(_: httpx.Request) -> httpx.Response:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("the provider stays silent")

    async with _upstream(models, handle) as (app, alias, _):
        url, body = URL, _ask(alias, stream=asked == "a stream")
        if asked == "embeddings":
            embeds = _model("embed")
            await _alias(app.client, embeds, ADMIN, kind="embedding")
            url, body = "/v1/models/embeddings", {"model": embeds, "input": "The dispute is open."}
        key_id, secret = await app.key(budget="50")
        budget_id, key = _ids()
        await _budget(app.client, budget_id, maxCostUsd="50")
        headers = _call(secret, budget_id, key)
        if asked == "embeddings":
            del headers["X-Replay-Key"]
        call = asyncio.ensure_future(app.client.post(url, json=body, headers=headers))
        await asyncio.wait_for(entered.wait(), 10)
        # As a service's stop does: the app's own task is cancelled.
        call.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await call
        row = await one_row(app, key_id)
        after = await _read(app.client, budget_id)
        spent = await app.spent(key_id)
        held = await _holds(models, key_id)
    assert (row["outcome"], row["reason"], row["inputTokens"], row["outputTokens"]) == ("error", "cancelled", 0, 0), row
    assert (spent, Decimal(after["spentCostUsd"]), after["spentCalls"]) == (0, 0, 0), (spent, after)
    assert (Decimal(after["reservedCostUsd"]), after["reservedTokens"], held) == (0, 0, []), (after, held)


@pytest.mark.parametrize("waits", [True, False], ids=["its wait runs out", "the process ends first"])
async def test_a_stop_that_cannot_wait_leaves_only_the_charge_to_replay(
    models: Models, monkeypatch: pytest.MonkeyPatch, waits: bool
) -> None:
    monkeypatch.setenv("OPS_DB__WAIT_S", "0.3")
    asked: list[bytes] = []
    both_asked, answers, both_ending = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.content)
        if len(asked) == 2:
            both_asked.set()
        await (asyncio.Event() if b"silent" in request.content else answers).wait()
        return httpx.Response(200, json=ANSWER)

    # The charge at the key's row, and the release at its spend, which comes before the hold that is held here.
    ends = {"UPDATE MODEL_KEYS", "INSERT INTO MODEL_KEY_SPEND"}

    def writes(_c: object, _cur: object, statement: str, *_: object) -> None:
        ends.difference_update([end for end in ends if statement.upper().startswith(end)])
        if not ends:
            both_ending.set()

    async with _upstream(models, handle) as (app, alias, _), models.engine.connect() as lock:
        charged, released = await app.key(budget="50"), await app.key(budget="50")
        lifespan = app.app.router.lifespan_context(app.app)
        await lifespan.__aenter__()
        before = asyncio.all_tasks()
        calls = [
            asyncio.ensure_future(
                app.client.post(URL, json=_ask(alias, said), headers={"Authorization": f"Bearer {secret}", **LOCAL})
            )
            for (_, secret), said in ((charged, "answered"), (released, "silent"))
        ]
        await asyncio.wait_for(both_asked.wait(), 10)
        # Another writer holds the rows both ends write, so neither lands before the stop gives up.
        await lock.execute(sa.text("UPDATE model_keys SET status = status WHERE id = :k"), {"k": charged[0]})
        await lock.execute(sa.text("UPDATE model_key_spend SET period = period WHERE key_id = :k"), {"k": released[0]})
        event.listen(models.engine.sync_engine, "before_cursor_execute", writes)
        try:
            answers.set()
            calls[1].cancel()
            await asyncio.wait_for(both_ending.wait(), 10)
            with captured_logging("models-stop") as stream:
                if waits:
                    await lifespan.__aexit__(None, None, None)
                # The process ends here, and what it had not written with it.
                left = asyncio.all_tasks() - before
                for task in left:
                    task.cancel()
                # What is logged at the cancel itself: on SQL Server a task ends only when its statement has, and that
                # waits for the rows held here.
                await asyncio.sleep(0)
                lines = stream.getvalue().splitlines()
                await lock.rollback()
                await asyncio.gather(*left, return_exceptions=True)
                later = stream.getvalue().splitlines()[len(lines) :]
        finally:
            event.remove(models.engine.sync_engine, "before_cursor_execute", writes)
            await lock.rollback()
        if not waits:
            await lifespan.__aexit__(None, None, None)
        assert not [x for x in later if "unfinished_at_stop" in x], later
        still_open = [json.loads(x)["open"] for x in lines if "model_requests_open_at_stop" in x]
        assert still_open == ([2] if waits else []), lines
        unfinished = sorted(json.loads(x)["event"] for x in lines if "unfinished_at_stop" in x)
        assert unfinished == ["model_call_release_unfinished_at_stop", "model_call_settle_unfinished_at_stop"], lines
        assert await replay_lines(models.engine, lines) == (1, 0, 0)
        assert await app.spent(charged[0]) > 0 and await app.spent(released[0]) == 0
        assert (len(await app.calls(charged[0])), await app.calls(released[0])) == (1, [])


class _Paused:
    """The first `count` transactions that reach their write of a key's spent total, each kept there, with nothing
    locked on that key yet, until its event is set."""

    def __init__(self, models: Models, count: int) -> None:
        self.engine, self.count = models.engine.sync_engine, count
        self.go: list[asyncio.Event] = []
        self.arrived = asyncio.Semaphore(0)

    def _at(self, _c: object, _cur: object, statement: str, *_: object) -> None:
        if statement.upper().startswith("UPDATE MODEL_KEYS ") and len(self.go) < self.count:
            self.go.append(asyncio.Event())
            self.arrived.release()
            await_only(self.go[-1].wait())

    async def one_more(self) -> None:
        await asyncio.wait_for(self.arrived.acquire(), 10)

    def __enter__(self) -> _Paused:
        event.listen(self.engine, "before_cursor_execute", self._at)
        return self

    def __exit__(self, *_: object) -> None:
        event.remove(self.engine, "before_cursor_execute", self._at)
        for go in self.go:
            go.set()


async def _answered(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=ANSWER)


async def _charged_once(app: Models, key_id: str) -> bool:
    """Whether the key's one call is in its log, its spent total and its day at the same cost."""
    (row,) = await app.calls(key_id)
    today = (await CallLog(app.engine).totals(key_id, datetime.now(UTC))).today
    return Decimal(row["cost"]) > 0 and {await app.spent(key_id), today} == {Decimal(row["cost"])}


async def test_a_charge_that_lands_after_the_stop_logged_it_is_made_once_whichever_comes_first(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DB__WAIT_S", "0.3")
    async with _upstream(models, _answered) as (app, alias, _):
        (lands_first, one), (replayed_first, two) = await app.key(budget="50"), await app.key(budget="50")
        lifespan = app.app.router.lifespan_context(app.app)
        await lifespan.__aenter__()
        with _Paused(models, 2) as settles:
            calls: list[asyncio.Future[httpx.Response]] = []
            for secret in (one, two):
                headers = {"Authorization": f"Bearer {secret}", **LOCAL}
                calls.append(asyncio.ensure_future(app.client.post(URL, json=_ask(alias), headers=headers)))
                await settles.one_more()
            with captured_logging("models-stop") as stream:
                await lifespan.__aexit__(None, None, None)
            settles.go[0].set()
            assert (await asyncio.wait_for(calls[0], 10)).status_code == 200
            replayed = await replay_lines(models.engine, stream.getvalue().splitlines())
            settles.go[1].set()
            await asyncio.wait(calls, timeout=10)
        assert replayed == (1, 1, 0)
        assert await _charged_once(app, lands_first) and await _charged_once(app, replayed_first)
        # The charge that landed gave its hold back. The other's stays, and runs out as a stopped server's does.
        assert (await _holds(models, lands_first), len(await _holds(models, replayed_first))) == ([], 1)


async def test_a_stop_of_several_services_leaves_an_unfinished_charge_to_replay_within_its_own_limit(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Served as one service of a process that runs several. The stop's limit is short, since the open request uses all
    of it but the last `stop_exit_wait_s`, which is an install's own."""
    monkeypatch.setenv("OPS_STOP_WAIT_S", "3")
    limit = Settings().stop_wait_s
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    async with _upstream(models, _answered) as (app, alias, _), models.engine.connect() as lock:
        key_id, secret = await app.key(budget="50")

        @asynccontextmanager
        async def build(_: Settings) -> AsyncGenerator[Parts]:
            yield Parts(listeners=(Listener(app.app, port),))

        values = {"OPS_BIND_HOST": "127.0.0.1", "OPS_STOP_WAIT_S": str(limit)}
        member = Member(Service(name="models-service", build=build), values)
        before, stop = asyncio.all_tasks(), asyncio.Event()
        with captured_logging("models-shared") as stream, _Paused(models, 1) as settles:
            serving = asyncio.ensure_future(serve_all(prepare_all([member]), stop))
            over = httpx.AsyncHTTPTransport(retries=8)
            async with httpx.AsyncClient(transport=over, base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
                headers = {"Authorization": f"Bearer {secret}", **LOCAL}
                call = asyncio.ensure_future(client.post(URL, json=_ask(alias), headers=headers))
                await settles.one_more()
                # Another writer holds the key's row for longer than the whole stop.
                await lock.execute(sa.text("UPDATE model_keys SET status = status WHERE id = :k"), {"k": key_id})
                settles.go[0].set()
                stop.set()
                await asyncio.wait_for(serving, limit + 1)
                lines = stream.getvalue().splitlines()
                # The process ends here, and what it had not written with it.
                left = asyncio.all_tasks() - before - {call}
                for task in left:
                    task.cancel()
                await lock.rollback()
                await asyncio.gather(call, *left, return_exceptions=True)
        events = [json.loads(x)["event"] for x in lines]
        assert events.count("model_call_settle_unfinished_at_stop") == 1, lines
        assert "service_stop_cut_short" not in events, lines
        assert await replay_lines(models.engine, lines) == (1, 0, 0)
        assert await _charged_once(app, key_id)


async def test_two_replays_at_once_charge_a_call_once_also_when_one_is_cut_off(models: Models) -> None:
    def fails(_c: object, _cur: object, statement: str, *_: object) -> None:
        if statement.upper().startswith("UPDATE MODEL_KEYS "):
            raise RuntimeError("the database went away")

    async with _upstream(models, _answered) as (app, alias, _):
        for cut_off in (False, True):
            key_id, secret = await app.key(budget="50")
            event.listen(models.engine.sync_engine, "before_cursor_execute", fails)
            try:
                with captured_logging("models-settle-lost") as stream, contextlib.suppress(RuntimeError):
                    headers = {"Authorization": f"Bearer {secret}", **LOCAL}
                    await app.client.post(URL, json=_ask(alias), headers=headers)
            finally:
                event.remove(models.engine.sync_engine, "before_cursor_execute", fails)
            lines = stream.getvalue().splitlines()
            with _Paused(models, 1) as replays:
                first = asyncio.ensure_future(replay_lines(models.engine, lines))
                await replays.one_more()
                # The first has written the call's row and not committed it: the second waits for it.
                second = asyncio.ensure_future(replay_lines(models.engine, lines))
                done, _waits = await asyncio.wait([second], timeout=0.5)
                assert not done, "the second replay did not wait for the first"
                if cut_off:
                    first.cancel()
                else:
                    replays.go[0].set()
                await asyncio.wait([first, second], timeout=10)
            assert first.cancelled() if cut_off else first.result() == (1, 0, 0)
            assert second.result() == ((1, 0, 0) if cut_off else (0, 1, 0)), cut_off
            assert await _charged_once(app, key_id), cut_off


async def test_a_charge_whose_line_cannot_be_written_is_named_with_its_cost(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DB__WAIT_S", "0.3")

    def unwritable(_: Charge) -> None:
        raise ValueError("The dispute is open.")

    async with _upstream(models, _answered) as (app, alias, _):
        key_id, secret = await app.key(budget="50")
        lifespan = app.app.router.lifespan_context(app.app)
        await lifespan.__aenter__()
        with _Paused(models, 1) as settles:
            headers = {"Authorization": f"Bearer {secret}", **LOCAL}
            call = asyncio.ensure_future(app.client.post(URL, json=_ask(alias), headers=headers))
            await settles.one_more()
            with monkeypatch.context() as broken, captured_logging("models-stop") as stream:
                broken.setattr(Charge, "logged", unwritable)
                await lifespan.__aexit__(None, None, None)
            settles.go[0].set()
            await asyncio.wait_for(call, 10)
        (row,) = await app.calls(key_id)
    (line,) = [x for x in stream.getvalue().splitlines() if "model_call_charge_not_logged" in x]
    said = json.loads(line)
    assert (said["level"], Decimal(said["cost"])) == ("error", Decimal(row["cost"]))
    assert (said["call_id"], said["key_id"], said["tenant_id"]) == (row["id"], key_id, "local")
    assert secret not in line and "dispute" not in line, line


async def test_a_closed_streams_sound_is_not_counted_as_text(models: Models) -> None:
    sound = "A" * 300_000

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(_SendsThen(WORDS))

    async with _upstream(models, handle) as (app, _, _):
        alias = _model("sound")
        await _alias(app.client, alias, ADMIN, images=True)
        key_id, secret = await app.key(budget="1000")
        parts = [
            {"type": "text", "text": "What does the caller ask for?"},
            {"type": "input_audio", "input_audio": {"data": sound, "format": "wav"}},
        ]
        body = {"model": alias, "stream": True, "messages": [{"role": "user", "content": parts}]}
        await hangs_up(app, body, {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}, after=len(WORDS))
        row = await one_row(app, key_id)
    assert (row["outcome"], row["reason"]) == ("ok", "client_closed"), row
    assert 0 < row["inputTokens"] < 1000, f"{len(sound)} characters of sound were counted as text: {row}"


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


async def test_a_closed_stream_is_counted_without_a_connection_whatever_its_model_is_named(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside: list[str] = []
    lookup, connect = socket.getaddrinfo, socket.socket.connect

    def local_only(real: Any) -> Any:
        """`real`, refusing and recording every address that is not this machine's."""

        def guarded(*args: Any, **more: Any) -> Any:
            where = args[0] if real is lookup else args[1]
            host: object = cast(tuple[object, ...], where)[0] if isinstance(where, tuple) else where
            if isinstance(host, str) and host not in LOCAL_HOSTS:
                outside.append(host)
                raise OSError(f"no address outside this machine in a test: {host}")
            return real(*args, **more)

        return guarded

    async def handle(_: httpx.Request) -> httpx.Response:
        return _streams(_SendsThen(WORDS))

    async with _upstream(models, handle) as (app, _, _):
        key_id, secret = await app.key(budget="5")
        # A model a Hugging Face tokenizer exists for, on its own connection.
        alias = _model("llama")
        conn = {"name": f"up-{uuid4().hex[:8]}", "type": "openai-compatible", "baseUrl": "http://up/v1"}
        made = await app.client.post("/v1/models/providers", json={**conn, "keyRef": "UPSTREAM_KEY"}, headers=ADMIN)
        assert made.status_code == 201, made.text
        version = {"providerId": made.json()["data"]["id"], "modelId": "llama-3.1-8b", "clearedSensitivity": "internal"}
        priced = {"name": alias, **version, "inputPerMillion": "1000", "outputPerMillion": "1000"}
        assert (await app.client.post("/v1/models/aliases", json=priced, headers=ADMIN)).status_code == 201
        monkeypatch.setattr(socket, "getaddrinfo", local_only(lookup))
        monkeypatch.setattr(socket.socket, "connect", local_only(connect))
        headers = {"Authorization": f"Bearer {secret}", "X-Tenant-Id": "local"}
        await hangs_up(app, _ask(alias, stream=True), headers, after=len(WORDS))
        row = await one_row(app, key_id)
    assert outside == [], f"counting the closed stream asked for an address outside this machine: {outside}"
    assert (row["outcome"], row["reason"]) == ("ok", "client_closed"), row
    assert row["inputTokens"] > 0 and row["outputTokens"] > 0, row
