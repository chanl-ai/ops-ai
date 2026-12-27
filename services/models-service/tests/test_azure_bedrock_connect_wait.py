"""A connect that gets no answer on an Azure OpenAI or a Bedrock connection, by failure mode: a connect that times out
read as the provider being slow (504 `provider_timeout`) when the provider never had the request (502
`provider_unreachable`), a read that times out read as unreachable, and a connect that waits its own 5 s whatever the
caller said it has left, so the answer comes after the caller has stopped waiting. These two adapters send each call
once, on the app's shared client; LiteLLM's connections have their own tests (`test_caller_deadline.py`)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ops_models.app import create_models_app
from ops_service_kit.contract import response_checker

from .conftest import ADMIN, PRICE, Models, save_key
from .test_caller_deadline import HEADER, MARGIN

# Each connection type's saved key and connection fields (a Bedrock key is the access key pair as one JSON object).
CONNECTIONS = {
    "azure-openai": (
        "AZURE_CLAIMS",
        "azure-key-0123456789abcdef",
        {
            "baseUrl": "http://contoso-claims.openai.azure.example",
            "apiVersion": "2024-10-21",
            "region": "swedencentral",
        },
    ),
    "bedrock": (
        "BEDROCK_MAIN",
        json.dumps({"accessKeyId": "AKIAEXAMPLE", "secretAccessKey": "wJalrXUtnFEMI-K7MDENG-bPxRfiCYEXAMPLEKEY"}),
        {"region": "us-east-1"},
    ),
}
Handler = Callable[[httpx.Request], Coroutine[Any, Any, httpx.Response]]


@dataclass
class Rig:
    models: Models
    alias: str
    key_id: str
    secret: str

    async def complete(self, **headers: str) -> tuple[httpx.Response, float]:
        """One chat call, and how long it took."""
        body = {"model": self.alias, "messages": [{"role": "user", "content": "Is case DSP-2210 open?"}]}
        sent = {"Authorization": f"Bearer {self.secret}", "X-Tenant-Id": "local", **headers}
        started = time.monotonic()
        r = await self.models.client.post("/v1/models/chat/completions", json=body, headers=sent)
        return r, time.monotonic() - started


@asynccontextmanager
async def connected(models: Models, kind: str, handle: Handler) -> AsyncGenerator[Rig]:
    """A `kind` connection, an alias on it and a model key, its provider answered by `handle` on a client with the
    waits the app gives the one it opens for itself: 5 s to connect and a minute to answer."""
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handle), timeout=httpx.Timeout(60, connect=5))
    app = create_models_app(models.engine, upstream=upstream)
    hooks = {"response": [response_checker(app)]}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://models", event_hooks=hooks) as client:
        ref, secret, fields = CONNECTIONS[kind]
        await save_key(client, ref, secret)
        conn = {"name": f"{kind}-{uuid4().hex[:8]}", "type": kind, "keyRef": ref, **fields}
        made = await client.post("/v1/models/providers", json=conn, headers=ADMIN)
        assert made.status_code == 201, made.text
        alias = f"bank-{uuid4().hex[:8]}"
        version = {"name": alias, "providerId": made.json()["data"]["id"], "modelId": "claims-model"}
        r = await client.post(
            "/v1/models/aliases", json={**version, "clearedSensitivity": "internal", **PRICE}, headers=ADMIN
        )
        assert r.status_code == 201, r.text
        on_app = Models(client, models.engine, app)
        key_id, token = await on_app.key(budget="5")
        yield Rig(on_app, alias, key_id, token)


@pytest.mark.parametrize(
    ("kind", "error", "status", "code"),
    [
        ("azure-openai", httpx.ConnectTimeout, 502, "provider_unreachable"),
        ("bedrock", httpx.ConnectTimeout, 502, "provider_unreachable"),
        # A request the provider has and does not answer is slow: reading the connect wait as unreachable must not
        # make this one unreachable too.
        ("azure-openai", httpx.ReadTimeout, 504, "provider_timeout"),
    ],
)
async def test_a_connect_that_times_out_is_unreachable_and_a_read_that_times_out_is_slow(
    models: Models, *, kind: str, error: type[httpx.TimeoutException], status: int, code: str
) -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        raise error("timed out", request=request)

    async with connected(models, kind, handle) as rig:
        r, _ = await rig.complete()
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), r.text
        assert [(c["outcome"], c["reason"]) for c in await rig.models.calls(rig.key_id)] == [("error", code)]


# What the caller has left; the connect wait the app gives these adapters is longer (5 s).
LEFT = 4.0


@pytest.mark.parametrize("kind", ["azure-openai", "bedrock"])
async def test_a_connect_that_never_completes_is_unreachable_within_the_time_the_caller_has_left(
    models: Models, kind: str
) -> None:
    waits: list[float | None] = []

    async def blackhole(request: httpx.Request) -> httpx.Response:
        # MockTransport applies no timeouts: this waits as long as the request's connect wait allows, as a real
        # transport would, then fails as one does.
        wait = request.extensions["timeout"]["connect"]
        waits.append(wait)
        await asyncio.sleep(min(wait or 10, 10))
        raise httpx.ConnectTimeout("connect timed out", request=request)

    async with connected(models, kind, blackhole) as rig:
        r, took = await rig.complete(**{HEADER: str(LEFT)})
    seen = f"after {took:.1f}s, the caller had {LEFT}s; connect waits {waits}"
    assert (r.status_code, r.json()["error"]["code"]) == (502, "provider_unreachable"), f"{r.text} {seen}"
    # Answered inside the time the caller said it had, plus the margin it keeps back for the answer to travel.
    assert took < LEFT + MARGIN, f"answered {seen}"
