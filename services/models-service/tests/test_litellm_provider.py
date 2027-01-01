"""A chat call on an openai-compatible connection, always sent through LiteLLM, which retries the provider's passing
failures for us, by failure mode: a rate limit or a failure on the provider's side not retried; a Retry-After not
waited for; a request the provider refuses as sent, a refused key or a forbidden answer retried; a model the provider
does not have answered as a bad request or retried; the key a refusal
echoes reaching the answer or a log line; a call's attempts counted as calls in the list or the rate limit, charged,
or written to another call's or another team's rows; a recorded answer sent to the provider again; importing the app
loading LiteLLM; each call leaving LiteLLM's callback lists longer; a stream not retried before its first chunk, or
sent again after it; and a call that waits past its deadline. Every test counts the provider's hits against the rows
written."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import subprocess
import sys
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_models.app import create_models_app
from ops_models.providers import LiteLLMProvider, ProviderError, StreamUsage
from ops_models.store.calls import CallLog, CallLogRow
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings

from .conftest import ADMIN, PRICE, Models, accounts, admin_as, admins, past_the_call_log_policy, save_key, service_as

LEAKED_KEY = "sk-live-4f9a0c7d1e2b3a4c5d6e7f80"
USAGE: dict[str, Any] = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
ANSWER = {
    "id": "up-1",
    "object": "chat.completion",
    "created": 1,
    "model": "gpt-up",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "The case is open."}, "finish_reason": "stop"}
    ],
    "usage": USAGE,
}


@dataclass
class Upstream:
    """A fake provider answering each model's requests by its own list of steps (a status, `timeout`, `blackhole`,
    `hang`, `connect`, `reset` or `ok`), then `ok`; every request it receives is a hit."""

    steps: dict[str, list[str]] = field(default_factory=lambda: {})
    hits: list[tuple[str, str, float]] = field(default_factory=lambda: [])
    # Each request's JSON as it arrived.
    bodies: list[dict[str, Any]] = field(default_factory=lambda: [])
    keys: list[str | None] = field(default_factory=lambda: [])
    headers: dict[str, str] = field(default_factory=lambda: {})
    body: dict[str, Any] = field(default_factory=lambda: {"error": {"message": "refused"}})
    # What an answered request reports it used.
    usage: dict[str, Any] = field(default_factory=lambda: dict(USAGE))
    # The connect wait each request arrived with, and the `blackhole` attempts still open.
    connects: list[float | None] = field(default_factory=lambda: [])
    open_attempts: int = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        model = str(sent.get("model"))
        planned = self.steps.get(model) or []
        step = planned.pop(0) if planned else "ok"
        self.hits.append((model, step, time.monotonic()))
        self.bodies.append(sent)
        self.keys.append(request.headers.get("Authorization"))
        connect = cast("dict[str, float | None]", request.extensions.get("timeout") or {}).get("connect")
        self.connects.append(connect)
        if step == "blackhole":
            # A host that never completes the connect. MockTransport applies no timeouts, so this waits as long as the
            # request's connect wait allows, as a real transport would, then fails as one does.
            self.open_attempts += 1
            try:
                await asyncio.sleep(min(connect or 10, 10))
            finally:
                self.open_attempts -= 1
            raise httpx.ConnectTimeout("connect timed out", request=request)
        if step == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if step == "hang":
            await asyncio.sleep(60)
        if step == "connect":
            raise httpx.ConnectError("connection refused", request=request)
        if step == "reset":
            raise httpx.RemoteProtocolError("peer closed connection", request=request)
        if step.startswith("chunk-then-reset:"):
            return httpx.Response(200, stream=Broken(step.removeprefix("chunk-then-reset:"), request))
        if step != "ok":
            return httpx.Response(int(step), json=self.body, headers=self.headers)
        if request.url.path.endswith("/embeddings"):
            vector = {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}
            used = {"prompt_tokens": 2, "total_tokens": 2}
            return httpx.Response(200, json={"object": "list", "model": model, "data": [vector], "usage": used})
        if sent.get("stream"):
            sse = {"content-type": "text/event-stream"}
            return httpx.Response(200, content=streamed(model, self.usage), headers=sse)
        return httpx.Response(200, json={**ANSWER, "model": model, "usage": self.usage})


def frame(chunk: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(chunk)}\n\n".encode()


def chunk(model: str, delta: dict[str, Any]) -> dict[str, Any]:
    choice = {"index": 0, "delta": delta, "finish_reason": None}
    return {"id": "up-1", "object": "chat.completion.chunk", "created": 1, "model": model, "choices": [choice]}


def streamed(model: str, used: dict[str, Any]) -> bytes:
    """The provider's stream: the answer's text, then the usage chunk the request's include_usage asks for."""
    text = chunk(model, {"role": "assistant", "content": "The case is open."})
    usage: dict[str, Any] = {**chunk(model, {}), "choices": [], "usage": used}
    return frame(text) + frame(usage) + b"data: [DONE]\n\n"


class Broken(httpx.AsyncByteStream):
    """A stream that sends one chunk carrying `content`, then drops the connection."""

    def __init__(self, content: str, request: httpx.Request) -> None:
        self.content, self.request = content, request

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield frame(chunk("gpt-up", {"role": "assistant", "content": self.content}))
        raise httpx.RemoteProtocolError("peer closed connection", request=self.request)


@dataclass
class Rig:
    models: Models
    upstream: Upstream
    alias: str
    key_id: str
    secret: str

    async def complete(self, tenant: str = "local", alias: str | None = None, **headers: str) -> httpx.Response:
        body = {"model": alias or self.alias, "messages": [{"role": "user", "content": "Is case DSP-2210 open?"}]}
        sent = {"Authorization": f"Bearer {self.secret}", "X-Tenant-Id": tenant, **headers}
        return await self.models.client.post("/v1/models/chat/completions", json=body, headers=sent)

    async def stream(self) -> tuple[int, list[str]]:
        """A streamed call: its status and the data of each event it sent."""
        body = {
            "model": self.alias,
            "stream": True,
            "messages": [{"role": "user", "content": "Is case DSP-2210 open?"}],
        }
        sent = {"Authorization": f"Bearer {self.secret}", "X-Tenant-Id": "local"}
        async with self.models.client.stream("POST", "/v1/models/chat/completions", json=body, headers=sent) as r:
            events = [line.removeprefix("data: ") async for line in r.aiter_lines() if line.startswith("data: ")]
            return r.status_code, events


async def connect(
    client: httpx.AsyncClient, model: str, headers: dict[str, str], price: dict[str, str] | None = None
) -> str:
    """An openai-compatible connection on the fake provider, and an alias on it serving `model`, as `headers`'s
    account; `price` adds to the test price."""
    await save_key(client, "UPSTREAM_KEY", "sk-upstream", headers)
    conn = {"name": f"up-{uuid4().hex[:8]}", "type": "openai-compatible", "baseUrl": "http://up/v1"}
    made = await client.post("/v1/models/providers", json={**conn, "keyRef": "UPSTREAM_KEY"}, headers=headers)
    assert made.status_code == 201, made.text
    alias = f"bank-up-{uuid4().hex[:8]}"
    version = {"name": alias, "providerId": made.json()["data"]["id"], "modelId": model}
    r = await client.post(
        "/v1/models/aliases",
        json={**version, "clearedSensitivity": "internal", **PRICE, **(price or {})},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return alias


@pytest.fixture
async def rig(models: Models) -> AsyncIterator[Rig]:
    async with rigged(models) as made:
        yield made


@asynccontextmanager
async def rigged(models: Models) -> AsyncGenerator[Rig]:
    """The models app, its provider the fake `Upstream`, built with the settings the environment holds now."""
    upstream = Upstream()
    app = create_models_app(models.engine, upstream=httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle)))
    app.dependency_overrides[current_principal] = admins(current_principal)
    app.dependency_overrides[current_tenant_caller] = admins(current_tenant_caller)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://models", event_hooks=hooks
    ) as client:
        alias = await connect(client, "gpt-up", ADMIN)
        on_app = Models(client, models.engine, app)
        key_id, secret = await on_app.key(budget="5")
        yield Rig(on_app, upstream, alias, key_id, secret)


async def rows(models: Models, key_id: str) -> list[dict[str, Any]]:
    """The key's call rows in every tenant's log, read past the policy, attempts included."""
    async with models.engine.connect() as c, past_the_call_log_policy(c):
        q = sa.text("SELECT id, tenant_id, outcome, reason, attempt_of, cost FROM model_call_log WHERE key_id = :k")
        return [dict(r) for r in (await c.execute(q, {"k": key_id})).mappings().all()]


async def rated_calls(models: Models, key_id: str) -> int:
    """The calls the key's rate limit counts (its per-second rows)."""
    async with models.engine.connect() as c:
        q = sa.text("SELECT coalesce(sum(calls), 0) FROM model_key_spend WHERE key_id = :k AND period LIKE 'sec:%'")
        return int((await c.execute(q, {"k": key_id})).scalar_one())


def retried_then_ok(found: list[dict[str, Any]], reason: str) -> None:
    """One `retried` row per failed attempt, each linked to the call's own `ok` row, at no cost."""
    ok = [r for r in found if r["outcome"] == "ok"]
    assert len(ok) == 1 and ok[0]["attempt_of"] is None, found
    attempts = [r for r in found if r["outcome"] == "retried"]
    assert attempts and all(r["attempt_of"] == ok[0]["id"] for r in attempts), found
    assert {(r["reason"], Decimal(str(r["cost"]))) for r in attempts} == {(reason, Decimal(0))}, found


async def test_a_rate_limit_is_retried_after_its_wait_and_counted_as_one_call(rig: Rig) -> None:
    rig.upstream.steps["gpt-up"] = ["429"]
    rig.upstream.headers = {"Retry-After": "1"}
    r = await rig.complete()
    hits = rig.upstream.hits
    assert (r.status_code, len(hits)) == (200, 2), r.text
    assert hits[1][2] - hits[0][2] >= 1, "the retry waited the provider's Retry-After"
    found = await rows(rig.models, rig.key_id)
    assert len(found) == len(hits)
    retried_then_ok(found, "provider_rate_limited")
    ok = next(row for row in found if row["outcome"] == "ok")
    assert await rig.models.spent(rig.key_id) == Decimal(str(ok["cost"])) > 0, "only the answered attempt is charged"
    assert await rated_calls(rig.models, rig.key_id) == 1, "an attempt counted toward the key's rate limit"
    listed = await rig.models.client.get("/v1/models/calls", params={"keyId": rig.key_id}, headers=service_as("local"))
    page = listed.json()["data"]
    assert ([c["outcome"] for c in page["data"]], [k["calls"] for k in page["byKey"]]) == (["ok"], [1])


@pytest.mark.parametrize(
    "steps", [["502"], ["503"], ["connect"], ["502", "503"]], ids=["502", "503", "connect", "502 then 503"]
)
async def test_a_request_the_provider_did_not_process_is_retried(rig: Rig, steps: list[str]) -> None:
    rig.upstream.steps["gpt-up"] = list(steps)
    r = await rig.complete()
    assert (r.status_code, len(rig.upstream.hits)) == (200, len(steps) + 1), r.text
    found = await rows(rig.models, rig.key_id)
    assert len(found) == len(rig.upstream.hits)
    retried_then_ok(found, "provider_unreachable" if steps == ["connect"] else "provider_error")
    ok = next(row for row in found if row["outcome"] == "ok")
    assert await rig.models.spent(rig.key_id) == Decimal(str(ok["cost"])) > 0, "the call is charged once"


@pytest.mark.parametrize(
    ("step", "status", "code"),
    [
        ("500", 502, "provider_error"),
        ("504", 502, "provider_error"),
        ("reset", 502, "provider_unreachable"),
        ("timeout", 504, "provider_timeout"),
    ],
)
async def test_a_request_the_provider_may_have_billed_is_sent_once(rig: Rig, step: str, status: int, code: str) -> None:
    # The provider received it and may be generating and billing it still: sent again, it could be billed again.
    rig.upstream.steps["gpt-up"] = [step]
    r = await rig.complete()
    assert (r.status_code, len(rig.upstream.hits)) == (status, 1), r.text
    found = await rows(rig.models, rig.key_id)
    assert (r.json()["error"]["code"], [(c["outcome"], c["reason"], c["attempt_of"]) for c in found]) == (
        code,
        [("error", code, None)],
    ), found


@pytest.mark.parametrize(
    ("then", "status", "code"), [("timeout", 504, "provider_timeout"), ("reset", 502, "provider_unreachable")]
)
async def test_a_failure_after_sending_is_sent_once_even_after_a_connect_failure(
    rig: Rig, then: str, status: int, code: str
) -> None:
    # The connect failure is resent; the attempt that reached the provider is not, whatever came before it.
    rig.upstream.steps["gpt-up"] = ["connect", then]
    r = await rig.complete()
    assert (r.status_code, len(rig.upstream.hits)) == (status, 2), r.text
    found = await rows(rig.models, rig.key_id)
    call = next(c for c in found if c["attempt_of"] is None)
    assert sorted((c["outcome"], c["reason"]) for c in found) == [
        ("error", code),
        ("retried", "provider_unreachable"),
    ], found
    assert call["reason"] == code, found


def never_leaks(r: httpx.Response, found: list[dict[str, Any]], capfd: pytest.CaptureFixture[str], log: str) -> None:
    printed = capfd.readouterr()
    for seen in (r.text, str(found), printed.out, printed.err, log):
        assert LEAKED_KEY not in seen and "sk-upstream" not in seen


def echoing_the_key(rig: Rig, status: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    rig.upstream.steps["gpt-up"] = [status]
    rig.upstream.body = {"error": {"message": f"Incorrect API key provided: {LEAKED_KEY}", "code": "invalid_api_key"}}


async def test_a_request_refused_as_sent_is_not_retried(
    rig: Rig, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    echoing_the_key(rig, "400", caplog)
    r = await rig.complete()
    assert (r.status_code, r.json()["error"]["code"], len(rig.upstream.hits)) == (502, "provider_bad_request", 1)
    found = await rows(rig.models, rig.key_id)
    assert [(c["outcome"], c["reason"]) for c in found] == [("error", "provider_bad_request")]
    never_leaks(r, found, capfd, caplog.text)


def refusing(code: str, message: str, param: str | None = None) -> dict[str, Any]:
    return {"error": {"message": message, "type": "invalid_request_error", "param": param, "code": code}}


MISSING = refusing("model_not_found", "The model `gpt-up` does not exist or you do not have access to it.")
TOO_LONG = refusing("context_length_exceeded", "This model's maximum context length is 8192 tokens.", "messages")


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        ("404", MISSING, "model_not_found"),
        ("400", MISSING, "model_not_found"),
        ("400", TOO_LONG, "provider_bad_request"),
    ],
)
async def test_a_model_the_provider_does_not_have_is_told_apart_from_a_request_it_refuses(
    rig: Rig, status: str, body: dict[str, Any], code: str
) -> None:
    # LiteLLM raises its NotFoundError for the 404 and for the 400 that names model_not_found, and a BadRequestError
    # for any other 400; only the first two say the model is missing, and neither is sent again.
    rig.upstream.steps["gpt-up"] = [status]
    rig.upstream.body = body
    r = await rig.complete()
    error = r.json()["error"]
    assert (r.status_code, error["code"], error["retryable"], len(rig.upstream.hits)) == (502, code, False, 1), r.text
    found = await rows(rig.models, rig.key_id)
    assert [(c["outcome"], c["reason"]) for c in found] == [("error", code)], found


SETTINGS = {"top_k": 5, "model": "gpt-other", "max_tokens": 90000}


@pytest.mark.parametrize(
    ("field", "held", "named"),
    [
        ("extra_body", SETTINGS, "max_tokens, model, top_k"),
        ("extra_body", "top_k=5", "extra_body"),
        ("extra_headers", {"X-Case-Desk": "zq-made-up"}, "extra_headers"),
    ],
)
async def test_a_request_that_carries_an_argument_of_the_openai_client_is_refused_and_told_which(
    rig: Rig, field: str, held: object, named: str
) -> None:
    """`extra_body`, `extra_headers`, `extra_query` and `timeout` are arguments of the OpenAI client, which sends none
    of them as a field of the request."""
    body = {"model": rig.alias, "messages": [{"role": "user", "content": "Is case DSP-2210 open?"}]}
    sent = {"Authorization": f"Bearer {rig.secret}", "X-Tenant-Id": "local"}
    r = await rig.models.client.post("/v1/models/chat/completions", json={**body, field: held}, headers=sent)
    assert (r.status_code, len(rig.upstream.hits)) == (400, 0), r.text
    error = r.json()["error"]
    assert error["code"] == "validation_failed" and named in error["message"], error
    # The fields' names only, and nothing is held or logged for a call that was never opened.
    assert not {"gpt-other", "90000", "top_k=5"} & set(r.text.replace('"', " ").replace(",", " ").split()), r.text
    assert "zq-made-up" not in r.text, r.text
    assert await rows(rig.models, rig.key_id) == []


async def test_settings_an_openai_client_sends_as_extra_body_reach_the_provider(rig: Rig) -> None:
    """The OpenAI client writes its `extra_body` argument into the request as fields beside `messages`, which is how
    an agent's saved settings are sent: the request carries no `extra_body` field of its own."""
    from openai import AsyncOpenAI  # noqa: PLC0415

    client = AsyncOpenAI(
        base_url="http://models/v1/models",
        api_key=rig.secret,
        # The client's type names its own copy of httpx's class.
        http_client=cast(Any, rig.models.client),
        default_headers={"X-Tenant-Id": "local"},
        max_retries=0,
    )
    reply = await client.chat.completions.create(
        model=rig.alias,
        messages=[{"role": "user", "content": "Is case DSP-2210 open?"}],
        extra_body={"top_k": 5, "temperature": 0.2},
        # Taken by the service and left out of what the provider is sent.
        metadata={"case": "DSP-2210"},
        # Sent by the client as a header and as its own wait, never in the request's JSON.
        extra_headers={"X-Step-Id": "step_1"},
        timeout=30,
    )
    assert reply.choices[0].message.content
    arrived = rig.upstream.bodies[-1]
    assert (arrived.get("top_k"), arrived.get("temperature")) == (5, 0.2), arrived
    assert not {"extra_body", "extra_headers", "timeout", "metadata"} & set(arrived), arrived


async def test_a_refused_key_is_not_retried_and_its_echo_never_leaves(
    rig: Rig, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    echoing_the_key(rig, "401", caplog)
    r = await rig.complete()
    assert (r.status_code, r.json()["error"]["code"], len(rig.upstream.hits)) == (502, "provider_auth_failed", 1)
    found = await rows(rig.models, rig.key_id)
    assert [(c["outcome"], c["reason"]) for c in found] == [("error", "provider_auth_failed")]
    never_leaks(r, found, capfd, caplog.text)


async def test_a_forbidden_answer_is_not_retried(
    rig: Rig, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    echoing_the_key(rig, "403", caplog)
    r = await rig.complete()
    assert (r.status_code, len(rig.upstream.hits)) == (502, 1), r.text
    assert r.json()["error"]["code"] == "provider_auth_failed"
    found = await rows(rig.models, rig.key_id)
    assert [(c["outcome"], c["reason"]) for c in found] == [("error", "provider_auth_failed")]
    never_leaks(r, found, capfd, caplog.text)


async def keyless_alias(rig: Rig, kind: str) -> str:
    """An alias of `kind` on an openai-compatible connection that holds no key, such as a local server."""
    conn = {"name": f"local-{uuid4().hex[:8]}", "type": "openai-compatible", "baseUrl": "http://up/v1"}
    made = await rig.models.client.post("/v1/models/providers", json=conn, headers=ADMIN)
    assert made.status_code == 201, made.text
    alias = f"bank-local-{uuid4().hex[:8]}"
    version = {"name": alias, "kind": kind, "providerId": made.json()["data"]["id"], "modelId": "gpt-local"}
    body = {**version, "clearedSensitivity": "internal", **PRICE}
    r = await rig.models.client.post("/v1/models/aliases", json=body, headers=ADMIN)
    assert r.status_code == 201, r.text
    return alias


async def test_a_keyless_connection_sends_no_authorization(rig: Rig) -> None:
    r = await rig.complete(alias=await keyless_alias(rig, "chat"))
    assert (r.status_code, rig.upstream.keys) == (200, [None]), r.text
    alias = await keyless_alias(rig, "embedding")
    body = {"model": alias, "input": ["Is case DSP-2210 open?"]}
    sent = {"Authorization": f"Bearer {rig.secret}", "X-Tenant-Id": "local"}
    r = await rig.models.client.post("/v1/models/embeddings", json=body, headers=sent)
    assert (r.status_code, rig.upstream.keys) == (200, [None, None]), r.text


@asynccontextmanager
async def provider_end() -> AsyncGenerator[tuple[str, list[str | None]]]:
    """A server on this machine that refuses every request, and the Authorization each one arrived with. LiteLLM sends
    a call with tools and an effort by OpenAI's Responses API on its own HTTP client, which `Upstream` does not see."""
    keys: list[str | None] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        fields = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in head[1:])}
        await reader.readexactly(int(fields.get("content-length", 0)))
        keys.append(fields.get("authorization"))
        said = json.dumps({"error": {"message": "refused", "type": "invalid_request_error"}}).encode()
        writer.write(b"HTTP/1.1 400 Bad Request\r\ncontent-type: application/json\r\nconnection: close\r\n")
        writer.write(b"content-length: %d\r\n\r\n%s" % (len(said), said))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", keys


@pytest.mark.parametrize(
    ("saved", "environment", "sent"),
    [
        ("made-up-connection-key", "made-up-environment-key", "Bearer made-up-connection-key"),
        ("made-up-connection-key", None, "Bearer made-up-connection-key"),
        (None, "made-up-environment-key", "Bearer none"),
    ],
    ids=["a key saved and one in the environment", "a key saved", "no key saved"],
)
async def test_a_call_with_tools_and_an_effort_uses_its_connections_own_key(
    monkeypatch: pytest.MonkeyPatch, saved: str | None, environment: str | None, sent: str
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if environment:
        monkeypatch.setenv("OPENAI_API_KEY", environment)
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": "Is case DSP-2210 open?"}],
        "tools": [{"type": "function", "function": {"name": "lookup_case", "parameters": {"type": "object"}}}],
        "reasoning_effort": "low",
    }
    async with provider_end() as (address, keys), httpx.AsyncClient() as client:
        provider = LiteLLMProvider(
            address, saved, client, call="call-1", retries=0, timeout=5, deadline=10, connect_wait=2
        )
        with pytest.raises(ProviderError):
            async for _ in provider.stream("gpt-5.4-mini", body, StreamUsage()):
                pass
    assert keys == [sent]


async def test_many_calls_leave_litellms_callbacks_as_they_were(rig: Rig) -> None:
    import litellm  # noqa: PLC0415

    await rig.complete()

    def held() -> list[int]:
        lists = (
            "callbacks",
            "success_callback",
            "failure_callback",
            "_async_success_callback",
            "_async_failure_callback",
        )
        return [len(getattr(litellm, name)) for name in lists]

    before = held()
    for _ in range(100):
        await rig.complete()
    assert held() == before


async def test_a_rate_limit_that_holds_passes_the_providers_wait_through(rig: Rig) -> None:
    # A Retry-After past a minute is not waited for: LiteLLM retries after its own backoff.
    rig.upstream.steps["gpt-up"] = ["429", "429", "429"]
    rig.upstream.headers = {"Retry-After": "90"}
    started = time.monotonic()
    r = await rig.complete()
    assert (r.status_code, len(rig.upstream.hits)) == (429, 3), r.text
    assert time.monotonic() - started < 60
    assert (r.json()["error"]["code"], r.headers.get("retry-after")) == ("provider_rate_limited", "90")
    found = await rows(rig.models, rig.key_id)
    assert len(found) == len(rig.upstream.hits)
    error = [c for c in found if c["outcome"] == "error"]
    assert [(c["reason"], c["attempt_of"]) for c in error] == [("provider_rate_limited", None)]
    assert sorted((c["outcome"], c["attempt_of"]) for c in found if c["outcome"] != "error") == [
        ("retried", error[0]["id"]),
        ("retried", error[0]["id"]),
    ]
    assert await rig.models.spent(rig.key_id) == 0


async def test_a_replayed_call_after_a_retry_never_reaches_the_provider(rig: Rig) -> None:
    budget_id, replay_key = f"thread:th_{uuid4().hex[:8]}", f"turn:{uuid4().hex[:8]}"
    body = {"kind": "thread", "teamId": "team_ops", "createdBy": "tests", "maxCalls": 10}
    made = await rig.models.client.put(f"/v1/models/budgets/{budget_id}", json=body, headers=service_as("local"))
    assert made.status_code == 200, made.text
    rig.upstream.steps["gpt-up"] = ["502"]
    rig.upstream.usage = {**rig.upstream.usage, "prompt_tokens_details": {"cached_tokens": 7, "cache_write_tokens": 2}}
    headers = {"X-Budget-Id": budget_id, "X-Replay-Key": replay_key}
    first = await rig.complete(**headers)
    assert (first.status_code, len(rig.upstream.hits)) == (200, 2), first.text
    again = await rig.complete(**headers)
    assert (again.status_code, again.headers.get("x-replayed"), len(rig.upstream.hits)) == (200, "true", 2)
    assert again.json()["choices"] == first.json()["choices"]
    # The recorded answer keeps what the provider counted, its cached tokens included.
    assert again.json()["usage"] == first.json()["usage"]
    assert again.json()["usage"]["prompt_tokens_details"] == {"cached_tokens": 7, "cache_write_tokens": 2}
    # The replay's own row logs no tokens, so its cached count is 0; only the reply carries the first one.
    listed = {c["outcome"]: (c["inputTokens"], c["cachedInputTokens"]) for c in await rig.models.calls(rig.key_id)}
    assert (listed["ok"], listed["replayed"]) == ((12, 7), (0, 0)), listed


async def test_two_teams_at_once_each_see_only_their_own_attempts(rig: Rig) -> None:
    other = f"t_{uuid4().hex[:8]}"
    await accounts(rig.models.engine, other)
    theirs = await connect(rig.models.client, "gpt-other", admin_as(other))
    rig.upstream.steps["gpt-up"] = ["502"]
    mine, them = await asyncio.gather(rig.complete(), rig.complete(other, theirs))
    assert (mine.status_code, them.status_code, len(rig.upstream.hits)) == (200, 200, 3), mine.text
    found = await rows(rig.models, rig.key_id)
    assert len(found) == len(rig.upstream.hits)
    retried_then_ok([c for c in found if c["tenant_id"] == "local"], "provider_error")
    assert [(c["outcome"], c["attempt_of"]) for c in found if c["tenant_id"] == other] == [("ok", None)]


def test_importing_the_app_does_not_load_litellm() -> None:
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, ops_models.app; print('litellm' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert loaded.stdout.strip() == "False", "importing the app loaded LiteLLM"


STARTED = """
import asyncio, sys
from ops_models.app import create_models_app
from ops_store.database import open_database

async def main() -> None:
    app = create_models_app(open_database(sys.argv[1]), background=[])
    async with app.router.lifespan_context(app):
        print("litellm" in sys.modules)

asyncio.run(main())
"""


def test_a_started_app_has_litellm_loaded_before_its_first_call(database_url: str) -> None:
    # LiteLLM's import takes seconds on a cold runner and holds the event loop; paid by the first call, it spends
    # the caller's whole wait (kb-service gives a rerank 4 s) and stalls every request beside it.
    started = subprocess.run([sys.executable, "-c", STARTED, database_url], capture_output=True, text=True, check=True)
    assert started.stdout.strip().splitlines()[-1] == "True", "the app served before LiteLLM was loaded"


async def test_a_stream_refused_before_its_first_chunk_is_retried_and_charged_once(rig: Rig) -> None:
    rig.upstream.steps["gpt-up"] = ["429"]
    rig.upstream.headers = {"Retry-After": "1"}
    status, events = await rig.stream()
    assert (status, len(rig.upstream.hits)) == (200, 2), events
    assert events[-1] == "[DONE]", events
    said = "".join(
        json.loads(e)["choices"][0]["delta"].get("content") or "" for e in events[:-1] if json.loads(e)["choices"]
    )
    assert said == "The case is open."
    found = await rows(rig.models, rig.key_id)
    assert len(found) == len(rig.upstream.hits)
    retried_then_ok(found, "provider_rate_limited")
    ok = next(row for row in found if row["outcome"] == "ok")
    assert await rig.models.spent(rig.key_id) == Decimal(str(ok["cost"])) > 0, "the stream is charged once"


@pytest.mark.parametrize("content", ["", "The case"])
async def test_a_stream_that_fails_after_its_first_chunk_is_never_sent_again(rig: Rig, content: str) -> None:
    # An empty first chunk counts: the caller has had an answer start, so sending again would answer twice.
    rig.upstream.steps["gpt-up"] = [f"chunk-then-reset:{content}"]
    status, events = await rig.stream()
    assert (status, len(rig.upstream.hits)) == (200, 1), events
    assert "[DONE]" not in events, "a broken stream ends without [DONE]"
    found = await rows(rig.models, rig.key_id)
    assert [(c["outcome"], c["reason"], c["attempt_of"]) for c in found] == [("error", "provider_unreachable", None)]


async def test_a_retry_after_past_the_deadline_ends_the_call(models: Models, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_MODELS_CALL_DEADLINE_S", "5")
    monkeypatch.setenv("OPS_MODELS_LITELLM_RETRIES", "5")
    async with rigged(models) as rig:
        rig.upstream.steps["gpt-up"] = ["429"] * 6
        rig.upstream.headers = {"Retry-After": "90"}
        started = time.monotonic()
        r = await rig.complete()
        took = time.monotonic() - started
        assert (r.status_code, r.json()["error"]["code"], r.headers.get("retry-after")) == (
            429,
            "provider_rate_limited",
            "90",
        ), r.text
        assert took < 5, f"the call took {took:.1f}s past its 5s deadline"
        assert len(rig.upstream.hits) == 1, "a Retry-After longer than the time left is not waited out by retrying"
        assert await rig.models.spent(rig.key_id) == 0


async def test_an_attempt_still_running_at_the_deadline_ends_the_call_with_every_attempt_logged(
    models: Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_MODELS_CALL_DEADLINE_S", "2")
    async with rigged(models) as rig:
        rig.upstream.steps["gpt-up"] = ["502", "hang"]
        r = await rig.complete()
        assert (r.status_code, r.json()["error"]["code"], len(rig.upstream.hits)) == (504, "provider_timeout", 2)
        found = await rows(rig.models, rig.key_id)
        assert len(found) == len(rig.upstream.hits), found
        call = next(c for c in found if c["attempt_of"] is None)
        assert (call["outcome"], call["reason"]) == ("error", "provider_timeout"), found
        assert [(c["outcome"], c["reason"], c["attempt_of"]) for c in found if c is not call] == [
            ("retried", "provider_error", call["id"])
        ], found
        assert await rig.models.spent(rig.key_id) == 0


async def test_a_retried_call_whose_attempt_rows_fail_to_write_keeps_its_charge(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = CallLog.record

    async def failing(self: CallLog, row: CallLogRow, *, at: datetime | None = None, once: bool = False) -> bool:
        # The database refusing the attempt's row, after the provider answered and was paid.
        if row["outcome"] == "retried":
            raise OperationalError("INSERT model_call_log", {}, Exception("connection lost"))
        return await record(self, row, at=at, once=once)

    monkeypatch.setattr(CallLog, "record", failing)
    rig.upstream.steps["gpt-up"] = ["502"]
    with contextlib.suppress(OperationalError):
        await rig.complete()
    assert len(rig.upstream.hits) == 2
    found = await rows(rig.models, rig.key_id)
    call = [c for c in found if c["attempt_of"] is None]
    assert len(call) == 1 and Decimal(str(call[0]["cost"])) > 0, found
    assert await rig.models.spent(rig.key_id) == Decimal(str(call[0]["cost"])), "the answered call lost its charge"


def test_a_deadline_at_or_past_the_reservation_stops_the_service_at_start(monkeypatch: pytest.MonkeyPatch) -> None:
    # A reservation that lapses mid-call frees budget the call then spends; the deadline must end the call first.
    monkeypatch.setenv("OPS_MODELS_RESERVATION_SECONDS", "300")
    monkeypatch.setenv("OPS_MODELS_CALL_DEADLINE_S", "299")
    assert Settings().models_call_deadline_s == 299
    monkeypatch.setenv("OPS_MODELS_CALL_DEADLINE_S", "300")
    with pytest.raises(ValidationError, match="models_call_deadline_s"):
        Settings()
