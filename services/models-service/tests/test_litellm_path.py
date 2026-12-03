"""Spike: chat and embedding calls through LiteLLM in process (`models_call_through_litellm`), by failure mode: a 429
not retried, a fallback alias never tried or billed under the wrong name, the key reaching a log line or the
environment, the scripted provider changed, and LiteLLM loaded on an install with the setting off. The fake OpenAI is
served on a loopback port, as LiteLLM opens its own HTTP clients and does not use the app's."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import httpx
import pytest
import uvicorn

from ops_identity import current_principal, current_tenant_caller
from ops_models.app import create_models_app
from ops_service_kit.contract import response_checker

from .conftest import ADMIN, LOCAL, PRICE, Models, admins, save_key

FAKE = Path(__file__).resolve().parents[1] / "scripts" / "fake_openai"
KEY = "sk-fake-0123456789abcdef"


def _fake_module() -> ModuleType:
    if "fake_openai.app" in sys.modules:
        return sys.modules["fake_openai.app"]
    sys.path.insert(0, str(FAKE.parent))
    spec = importlib.util.spec_from_file_location("fake_openai.app", FAKE / "app.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Counted:
    """The fake OpenAI with every request's path, model and answer status kept, as the fake saw them."""

    def __init__(self, app: Any, seen: list[tuple[str, str, int]]) -> None:
        self.app, self.seen = app, seen

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        chunks: list[bytes] = []

        async def kept() -> Any:
            message = await receive()
            chunks.append(message.get("body", b""))
            return message

        async def sent(message: Any) -> None:
            if message["type"] == "http.response.start":
                body = b"".join(chunks)
                model = str(json.loads(body).get("model")) if body else ""
                self.seen.append((scope["path"], model, message["status"]))
            await send(message)

        await self.app(scope, kept, sent)


@dataclass
class Through:
    models: Models
    base: str
    seen: list[tuple[str, str, int]] = field(default_factory=lambda: [])

    async def connect(self, key_value: str = KEY) -> str:
        ref = f"FAKE_{uuid4().hex[:6].upper()}"
        await save_key(self.models.client, ref, key_value)
        body = {"name": f"fake-{uuid4().hex[:8]}", "type": "openai-compatible", "baseUrl": self.base, "keyRef": ref}
        r = await self.models.client.post("/v1/models/providers", json=body, headers=ADMIN)
        assert r.status_code == 201, r.text
        return str(r.json()["data"]["id"])

    async def alias(self, provider_id: str, model_id: str, *, name: str | None = None, kind: str = "chat") -> str:
        name = name or f"lite-{uuid4().hex[:8]}"
        version = {"providerId": provider_id, "modelId": model_id, "clearedSensitivity": "confidential", **PRICE}
        body = {"name": name, "kind": kind, **version}
        r = await self.models.client.post("/v1/models/aliases", json=body, headers=ADMIN)
        assert r.status_code == 201, r.text
        return name

    def models_seen(self, path: str) -> list[tuple[str, int]]:
        return [(m, s) for p, m, s in self.seen if p == path]


FALLBACK = f"lite-backup-{uuid4().hex[:6]}"


@pytest.fixture
async def through(models: Models, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Through]:
    monkeypatch.setenv("OPS_MODELS_CALL_THROUGH_LITELLM", "true")
    monkeypatch.setenv("OPS_MODELS_LITELLM_RETRIES", "2")
    monkeypatch.setenv("OPS_MODELS_LITELLM_FALLBACK_ALIAS", FALLBACK)
    fake = _fake_module()
    seen: list[tuple[str, str, int]] = []
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(_Counted(fake.create_app(fake.Script(rules=[], models=[]), KEY), seen), log_level="error")
    )
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:  # noqa: ASYNC110 - uvicorn's Server offers a flag, not an event
        await asyncio.sleep(0.01)
    app = create_models_app(models.engine)
    app.dependency_overrides[current_principal] = admins(current_principal)
    app.dependency_overrides[current_tenant_caller] = admins(current_tenant_caller)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://models", event_hooks=hooks
    ) as client:
        yield Through(Models(client, models.engine, app), f"http://127.0.0.1:{port}/v1", seen)
    server.should_exit = True
    await serving


async def test_a_429_is_retried_and_the_call_answers_once_billed(through: Through) -> None:
    alias = await through.alias(await through.connect(), "throttled-2-chat")
    key_id, secret = await through.models.key(budget="5")
    r = await through.models.complete(secret, alias)
    assert r.status_code == 200, r.text
    assert through.models_seen("/v1/chat/completions") == [
        ("throttled-2-chat", 429),
        ("throttled-2-chat", 429),
        ("throttled-2-chat", 200),
    ]
    [row] = await through.models.calls(key_id)
    assert (row["outcome"], row["alias"]) == ("ok", alias)


async def test_a_429_past_the_retries_falls_back_to_the_second_alias(through: Through) -> None:
    provider = await through.connect()
    await through.alias(provider, "backup-chat", name=FALLBACK)
    alias = await through.alias(provider, "throttled-99-chat")
    key_id, secret = await through.models.key(budget="5")
    r = await through.models.complete(secret, alias)
    assert r.status_code == 200, r.text
    # Measured: with a fallback set, LiteLLM sends the first alias 5 requests for 2 retries (3 without a fallback).
    assert through.models_seen("/v1/chat/completions") == [("throttled-99-chat", 429)] * 5 + [("backup-chat", 200)]
    [row] = await through.models.calls(key_id)
    # The row and its price are the first alias's: models-service does not learn which alias answered.
    assert (row["outcome"], row["alias"]) == ("ok", alias)


async def test_an_embedding_429_is_retried(through: Through) -> None:
    alias = await through.alias(await through.connect(), "throttled-1-embed", kind="embedding")
    _, secret = await through.models.key(budget="5")
    body = {"model": alias, "input": ["a late claim", "a loan"], "dimensions": 16}
    r = await through.models.client.post(
        "/v1/models/embeddings", json=body, headers={"Authorization": f"Bearer {secret}", **LOCAL}
    )
    assert r.status_code == 200, r.text
    assert [len(d["embedding"]) for d in r.json()["data"]] == [16, 16]
    assert through.models_seen("/v1/embeddings") == [("throttled-1-embed", 429), ("throttled-1-embed", 200)]


async def test_a_refused_key_never_reaches_a_log_line_or_the_environment(
    through: Through, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    sentinel = "sk-SENTINEL-" + uuid4().hex
    refused = await through.connect(sentinel)
    alias = await through.alias(refused, "plain-chat")
    # The fallback alias on the same refused key: LiteLLM falls back on a 401 too, and answers with the last error.
    version = {"providerId": refused, "modelId": "backup-chat", "clearedSensitivity": "confidential", **PRICE}
    r = await through.models.client.post(f"/v1/models/aliases/{FALLBACK}/versions", json=version, headers=ADMIN)
    if r.status_code == 404:
        await through.alias(refused, "backup-chat", name=FALLBACK)
    _, secret = await through.models.key(budget="5")
    before = dict(os.environ)
    # The service's own level: at DEBUG, LiteLLM's "Params passed to completion()" line carries the prompt.
    with caplog.at_level(logging.INFO):
        r = await through.models.complete(secret, alias)
    # Measured: LiteLLM retries a 401 and falls back on it, so one refused call is 10 requests (1 today), and the error
    # left after the fallbacks carries no status, so it reads as unreachable rather than a refused key.
    assert (r.status_code, r.json()["error"]["code"]) == (502, "provider_unreachable"), r.text
    assert (len(through.seen), {s for _, _, s in through.seen}) == (10, {401})
    out, err = capfd.readouterr()
    assert sentinel not in caplog.text + out + err + r.text
    assert "DSP-2210" not in caplog.text + out + err
    assert {k: v for k, v in os.environ.items() if before.get(k) != v} == {
        k: v for k, v in os.environ.items() if k in ("LITELLM_LOCAL_MODEL_COST_MAP", "LITELLM_MODE") and k not in before
    }


async def test_the_scripted_provider_answers_unchanged_with_litellm_on(through: Through) -> None:
    key_id, secret = await through.models.key(budget="5")
    r = await through.models.complete(secret, "bank-standard")
    assert r.status_code == 200, r.text
    assert through.seen == []
    [row] = await through.models.calls(key_id)
    assert (row["outcome"], row["alias"]) == ("ok", "bank-standard")


def test_litellm_is_not_loaded_with_the_setting_off() -> None:
    probe = "import sys, ops_models.app, ops_models.__main__; print('litellm' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"
