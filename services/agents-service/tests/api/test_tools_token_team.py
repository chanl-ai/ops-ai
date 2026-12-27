"""The team an outgoing tools-service token names, by failure mode: a dev caller reads every team (no active team), so
its grantable-tools read went out with a token naming no team and tools-service listed the tenant's tools instead of the
caller's team's."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api.app import create_app
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_service_kit.settings import Settings
from tests.conftest import fixture_knowledge

from ..conftest import SEED, FakeGraphModels, scripted_model
from ..saves import save_agent
from ..unit.test_tool_directory import Tools, op

FRAUD = "ag_fraud"


def claims(request: httpx.Request) -> dict[str, object]:
    token = request.headers["Authorization"].removeprefix("Bearer ")
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))


@asynccontextmanager
async def _app(tmp_path: Path, gateway: httpx.AsyncClient) -> AsyncGenerator[AsyncClient]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
        gateway=gateway,
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


async def test_a_dev_caller_with_a_team_header_asks_tools_service_for_that_teams_tools(tmp_path: Path) -> None:
    tools = Tools({"local": [op("lookup_account")]})
    asked: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/grantable-operations":
            asked.append(claims(request))
        return tools.handler(request)

    gateway = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://tools")
    async with _app(tmp_path, gateway) as c:
        asked.clear()
        # Not in the list the start-up read kept, so the save asks tools-service again.
        await save_agent(c, FRAUD, {"toolIds": ["salesforce_get_record"]}, headers={"X-Team-Id": "team_cards"})
    assert asked, "the save never read the grantable tools"
    assert {a.get("team_id") for a in asked} == {"team_cards"}, asked
