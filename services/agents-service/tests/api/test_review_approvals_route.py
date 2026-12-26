"""tools-service mints an approval only for approvers agents-service recorded, read from `GET /v1/review-approvals`,
by failure mode: the route lists an approver of another input of the call, or answers a service without agents:view."""

from __future__ import annotations

from pathlib import Path

from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.api.agent_registry import SEED_TEAM
from ops_agents.api.app import create_app
from ops_agents.store.base import metadata
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store import metadata as engine_metadata
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_service_kit.settings import Settings

from ..conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model

RUN = "run_review_route"


async def test_the_route_lists_only_this_inputs_approvers_and_only_to_a_service(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"
    engine = create_async_engine(url)
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    with tenant_scope("local"):
        reviews = ReviewStore(engine)
        await reviews.approve(RUN, "s1", "m.okafor@bank.test", "hash_a", distinct=False, team_id=SEED_TEAM)
        await reviews.approve(RUN, "s1", "a.lindqvist@bank.test", "hash_b", distinct=False, team_id=SEED_TEAM)
    app = create_app(
        Settings(database_url=url, seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )
    token = service_token(
        dev_service_signer(),
        service="tools",
        audience="agents",
        tenant_id="local",
        scopes=["agents:view"],
        team_id=SEED_TEAM,
    )
    tools = {"Authorization": f"Bearer {token}"}
    params = {"thread": RUN, "step": "s1", "inputHash": "hash_a"}
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c,
    ):
        listed = await c.get("/v1/review-approvals", params=params, headers=tools)
        bare = service_token(dev_service_signer(), service="tools", audience="agents", tenant_id="local")
        unscoped = await c.get("/v1/review-approvals", params=params, headers={"Authorization": f"Bearer {bare}"})
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"] == {"approvers": ["m.okafor@bank.test"], "askedBy": None}, listed.text
    assert unscoped.status_code == 403, unscoped.text
