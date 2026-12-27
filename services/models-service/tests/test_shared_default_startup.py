"""The staging upgrade, end to end through the real start-up: a database one revision before the per-account migration
holds a connection and an alias `default` on the fake model; the migration clears them; models-service then starts in
production with the staging config (the fake's address, its model id and prices, no key name) and writes the install's
shared default itself, so the account's chat answers with no person's action. A change made to the stored default
survives the next start. Start-up is a separate process, as it runs on a deployment."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from ops_models.app import create_models_app
from ops_models.seed import seed
from ops_store.database import open_database

ALEMBIC_INI = str(Path(__file__).resolve().parents[1] / "alembic.ini")
BEFORE = "20261122_2017_list_sort_indexes"
SHARED = "_install"
FAKE = "http://127.0.0.1:8746/v1"
STAGING = {
    "OPENAI_API_BASE": FAKE,
    "OPS_PROVIDER_MODEL_ID": "fake-chat",
    "OPS_PROVIDER_EMBEDDING_MODEL_ID": "fake-embed",
    "OPS_PRICES": json.dumps(
        {
            "default": {"input": "0.5", "output": "1"},
            "assistant": {"input": "0.5", "output": "1"},
            "bank-embed": {"input": "0.02", "output": "0"},
        }
    ),
}
OLD_CONNECTION = (
    "INSERT INTO provider_connections (id, name, type, base_url, created_at) "
    "VALUES ('prov_old', 'openai-local', 'openai-compatible', 'http://127.0.0.1:8746/v1', '2026-01-01T00:00:00Z')"
)
OLD_ALIAS = (
    "INSERT INTO model_aliases (name, version, kind, provider_id, model_id, cleared_sensitivity, input_per_million, "
    "output_per_million, status, created_at) VALUES ('default', 1, 'chat', 'prov_old', 'default', 'confidential', "
    "1, 2, 'current', '2026-01-01T00:00:00Z')"
)


async def _sql(url: str, statement: str, **params: Any) -> list[Any]:
    engine = create_async_engine(url)
    async with engine.begin() as c:
        result = await c.execute(sa.text(statement), params)
        rows = result.all() if result.returns_rows else []
    await engine.dispose()
    return rows


def _start(url: str, port: int, *, stay: float = 60) -> None:
    """models-service as a deployment runs it: its own process, production, one account, platform sign-in. Returns once
    it serves (start-up has finished) and stops it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "OPENAI_"))}
    env |= STAGING | {
        "OPS_ENVIRONMENT": "production",
        "OPS_DATABASE_URL": url,
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": "http://127.0.0.1:1",
        "OPS_PLATFORM_INTERNAL_URL": "http://127.0.0.1:1",
        "OPS_SECRETS_KEY": "ab" * 32,
        "OPS_SERVICE_SIGNING_KEY": base64.urlsafe_b64encode(b"k" * 32).decode().rstrip("="),
        "OPS_SERVICE_SIGNING_KID": "svc-models-1",
        "OPS_TENANCY_MODE": "single",
        "OPS_BOOTSTRAP_TENANT_ID": "acme",
        "OPS_MODELS_PORT": str(port),
        "OPS_BIND_HOST": "127.0.0.1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "ops_models"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    try:
        deadline = time.monotonic() + stay
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                said = (proc.stdout.read() if proc.stdout else "")[-800:]
                pytest.fail(f"models-service stopped at start-up ({proc.returncode}): {said}")
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.3)
        pytest.fail("models-service did not serve in time")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.postgresql_only("the chain is migrated step by step, which SQL Server's scratch database does not hold")
async def test_staging_config_writes_the_shared_default_after_the_migration_and_a_restart_keeps_a_change(
    database_url: str,
) -> None:
    cfg = Config(ALEMBIC_INI)
    await asyncio.to_thread(command.downgrade, cfg, BEFORE)
    await _sql(database_url, OLD_CONNECTION)
    await _sql(database_url, OLD_ALIAS)
    await asyncio.to_thread(command.upgrade, cfg, "head")
    try:
        await asyncio.to_thread(_start, database_url, _free_port())
        shared = await _sql(
            database_url,
            "SELECT id, base_url, key_ref FROM provider_connections WHERE tenant_id = :t",
            t=SHARED,
        )
        aliases = await _sql(
            database_url,
            "SELECT name, model_id, input_per_million FROM model_aliases WHERE tenant_id = :t AND status = 'current' "
            "ORDER BY name",
            t=SHARED,
        )
        served: list[httpx.Request] = []

        def fake(request: httpx.Request) -> httpx.Response:
            served.append(request)
            choice = {"index": 0, "message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}
            usage = {"prompt_tokens": 5, "completion_tokens": 2}
            return httpx.Response(
                200, json={"id": "up", "object": "chat.completion", "choices": [choice], "usage": usage}
            )

        engine = open_database(database_url)
        await seed(engine)
        app = create_models_app(engine, upstream=httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        body = {"model": "default", "messages": [{"role": "user", "content": "Summarise claim CLM-77"}]}
        headers = {"Authorization": "Bearer mk_dev_agents", "X-Tenant-Id": "acme"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as client:
            answered = await client.post("/v1/models/chat/completions", json=body, headers=headers)
        await engine.dispose()
        assert [(r[1], r[2]) for r in shared] == [(FAKE, None)], f"start-up wrote the install's connection: {shared}"
        assert [(r[0], r[1]) for r in aliases] == [
            ("assistant", "fake-chat"),
            ("bank-embed", "fake-embed"),
            ("builder", "fake-chat"),
            ("default", "fake-chat"),
            # The knowledge steps' reader of page pictures and forms; without it a fresh stack answers 404 for them.
            ("extract", "fake-chat"),
        ], aliases
        assert all(float(r[2]) > 0 for r in aliases), f"the shared aliases are priced from OPS_PRICES: {aliases}"
        assert answered.status_code == 200, f"chat after the upgrade: {answered.text}"
        assert [r.url.host for r in served] == ["127.0.0.1"], "the call reached the fake"

        # A change made through the page is a change to the stored row; the same settings at the next start keep it.
        await _sql(
            database_url,
            "UPDATE provider_connections SET base_url = :u WHERE tenant_id = :t",
            u="http://127.0.0.1:9/v1",
            t=SHARED,
        )
        await asyncio.to_thread(_start, database_url, _free_port())
        kept = await _sql(database_url, "SELECT base_url FROM provider_connections WHERE tenant_id = :t", t=SHARED)
        assert [r[0] for r in kept] == ["http://127.0.0.1:9/v1"], f"a restart undid the change: {kept}"
    finally:
        await _sql(database_url, "DELETE FROM model_aliases WHERE tenant_id = :t", t=SHARED)
        await _sql(database_url, "DELETE FROM provider_connections WHERE tenant_id = :t", t=SHARED)
