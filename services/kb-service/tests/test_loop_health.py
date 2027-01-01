"""kb-service's background processes, as its lifespan runs them: a pass that raises shows on
/health/background, so a hand-off, schedule or embedding loop that has stopped working never reads as running."""

from __future__ import annotations

import asyncio
import tomllib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth
from ops_kb import embedding, schedule, word_fill
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_service_kit.settings import Settings
from ops_store import background
from ops_store.jobs import Jobs
from ops_store.outbox import Relay
from ops_store.testing import loop_reports_failure

from .readings_fake import LocalReadings
from .vectors_fake import ConceptEmbedder


@asynccontextmanager
async def serving(
    engine: AsyncEngine, tenant: str, tmp_path: Path, key: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[httpx.AsyncClient]:
    """The kb app with its loops started by its lifespan, `key`'s every 50 ms so a failed pass shows within the wait,
    once its first heartbeat is on the report."""
    monkeypatch.setitem(background.BY_KEY, key, replace(background.BY_KEY[key], every_s=0.05))
    # The process-wide store keeps an earlier test's beats, which would pass for this app's first one.
    monkeypatch.setattr(background.LOCAL, "_held", {})
    files = KnowledgeFiles(tmp_path)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    app = create_kb_app(
        engine,
        auth=auth,
        files=files,
        agents=StaticAgents(),
        readings=LocalReadings(files),
        embedder=ConceptEmbedder(),
    )
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb")
    async with app.router.lifespan_context(app), http as client:
        for _ in range(100):
            listed = (await client.get("/health/background")).json()["processes"]
            if any(p["key"] == key and p["lastRunAt"] for p in listed):
                break
            await asyncio.sleep(0.05)
        yield client


async def broken(*_: Any, **__: Any) -> Any:
    raise ConnectionError("database connection refused")


async def test_a_hand_off_pass_that_raises_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(engine, tenant, tmp_path, "kb_relay", monkeypatch) as client:
        await loop_reports_failure(client, "kb_relay", lambda: monkeypatch.setattr(Relay, "once", broken))


async def test_a_schedule_pass_that_raises_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(engine, tenant, tmp_path, "knowledge_schedule", monkeypatch) as client:
        # A pass sweeps every tenant's rows, so the one already running at the trip can outlast the default wait.
        await loop_reports_failure(
            client, "knowledge_schedule", lambda: monkeypatch.setattr(schedule, "run_due", broken), within_s=30
        )


async def test_an_embedding_pass_that_raises_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(engine, tenant, tmp_path, "kb_embed", monkeypatch) as client:
        await loop_reports_failure(client, "kb_embed", lambda: monkeypatch.setattr(embedding, "embed_all", broken))


async def test_a_word_fill_pass_that_raises_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(engine, tenant, tmp_path, "kb_words", monkeypatch) as client:
        await loop_reports_failure(client, "kb_words", lambda: monkeypatch.setattr(word_fill, "fill_all", broken))


async def test_a_job_worker_that_cannot_claim_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(engine, tenant, tmp_path, "knowledge_jobs", monkeypatch) as client:
        await loop_reports_failure(client, "knowledge_jobs", lambda: monkeypatch.setattr(Jobs, "claim", broken))


async def test_a_knowledge_job_that_raises_shows_on_health(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim loop can be healthy while every job it starts fails: the job's own row has to say so."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")
    async with serving(engine, tenant, tmp_path, "knowledge_jobs", monkeypatch) as client:
        made = {"type": "file", "name": "Branch PDFs", "collection": "Branch"}
        source = (await client.post("/v1/sources", json=made)).json()["data"]["id"]
        asked: list[asyncio.Task[httpx.Response]] = []

        def trip() -> None:
            monkeypatch.setattr(KnowledgeStore, "job_run", broken)
            asked.append(asyncio.create_task(client.post(f"/v1/sources/{source}/sync")))

        await loop_reports_failure(client, "knowledge_job", trip, within_s=10)
        assert (await asked[0]).is_success, asked[0].result().text


def test_shutdown_waits_less_than_the_platform_grace_before_it_kills() -> None:
    """A loop mid-pass at shutdown is waited for, and the platform kills the process after its grace: a wait at or
    above the smallest grace in the deploy files ends in a kill, not a finished pass."""
    deploy = Path(__file__).parents[3] / "deploy" / "fly"
    graces = [tomllib.loads((deploy / "processes.toml").read_text())["host"]["grace_seconds"]]
    apps = (deploy / "fly.toml", *(deploy / "staging").glob("*.toml"))
    graces += [tomllib.loads(f.read_text())["kill_timeout"] for f in apps]
    # The whole stop: the deadline, then the exit wait once for the tasks left and once for the threads.
    fields = Settings.model_fields
    whole = fields["stop_wait_s"].default + 2 * fields["stop_exit_wait_s"].default
    assert whole < min(graces), (whole, graces)
