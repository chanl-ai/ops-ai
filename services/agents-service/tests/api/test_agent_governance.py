"""An agent's owner, sponsor and data class, by failure mode: a data class reported lower than the tools the agent
holds (or as public when nobody knows), a class declared below the tools' saved anyway, a new agent owned by someone
outside its team, and a save that changes nothing recorded as a change. Through the real app; platform-service and
tools-service are HTTP stand-ins answering the routes this service calls."""

from __future__ import annotations

import ast
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agents.activities.tool_directory import ToolsOperations
from ops_agents.api import app as app_module
from ops_agents.store.base import metadata
from ops_agents.store.outbox import agents_outbox
from ops_agents.store.tenancy import current_tenant, tenant_scope, tenant_tx
from ops_engine.store import metadata as engine_metadata
from ops_identity import (
    ACTING_FOR_HEADER,
    ActingForTokens,
    Auth,
    Identity,
    ServiceAuth,
    ServiceClient,
    dev_service_signer,
    service_verifiers,
)
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import mint
from ops_service_kit.settings import Settings
from tests.conftest import SEED, FakeGraphModels, fixture_knowledge, scripted_model
from tests.saves import save_agent

from ..unit.test_tool_directory import op
from .test_write_approval_policy import PLATFORM, introspect, jwks

TENANT, TEAM, OTHER_TEAM = "local", "team_ops", "team_lending"
BEA, ADA, VIK = "bea@harborpine.example", "ada@harborpine.example", "vik@harborpine.example"
KIM = "kim@harborpine.example"  # an admin of the workspace, in no team below


def person(email: str, role: str, team: str = TEAM, *, acting: str | None = None) -> dict[str, str]:
    """A signed-in person with `role` in `team` (and in `acting`, the team the request acts in, when it differs)."""
    teams = [team] if acting in (None, team) else [team, acting]
    claims = {
        "sub": email.split("@", maxsplit=1)[0],
        "email": email,
        "name": email.split("@", maxsplit=1)[0].title(),
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": TENANT,
        "team_ids": teams,
        "roles": dict.fromkeys(teams, role),
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": acting or team}


BUILDER, ADMIN = person(BEA, "builder"), person(ADA, "admin")


def draft_agent_cells() -> tuple[str, ...]:
    """The cells tools-service sends with draft_agent, read from its table of Workspace routes as text: a service's
    tests never import another service, and a list kept here would pass while the real call is refused."""
    source = Path(__file__).resolve().parents[3] / "tools-service/src/ops_tools/mcp_tools.py"
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_WORKSPACE_ROUTES":
            assert isinstance(node.value, ast.Dict)
            for key, row in zip(node.value.keys, node.value.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "draft_agent" and isinstance(row, ast.Tuple):
                    return tuple(ast.literal_eval(row.elts[-1]))
    raise AssertionError(f"draft_agent is not in _WORKSPACE_ROUTES of {source}")


async def tools_service(acting_for: str | None = None) -> dict[str, str]:
    """tools-service's token in `TEAM`, with the token platform-service signs for the person its call acts for (the
    Ops assistant's draft_agent and an MCP link both call so)."""
    scopes = list(draft_agent_cells())
    token = service_token(
        dev_service_signer(),
        service="tools",
        audience="agents",
        tenant_id=TENANT,
        scopes=scopes,
        team_id=TEAM,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    headers = {"Authorization": f"Bearer {token}"}
    if acting_for is not None:
        people = ActingForTokens.for_dev(PLATFORM, service="tools", audience="agents")
        headers[ACTING_FOR_HEADER] = await people.token(tenant_id=TENANT, email=acting_for, team_id=TEAM)
    return headers


def _ok(r: httpx.Response, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


def _envelope(data: Any) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data})


@dataclass
class Platform:
    """platform-service as this service reads it: the team policies, a team's people and the names of teams and
    people. `unread` names the policies it cannot answer, `people_unread` is a team's people unanswered, and `down`
    makes every read fail."""

    policies: dict[str, Any] = field(default_factory=dict[str, Any])
    # team id -> email -> (name, role, admin)
    members: dict[str, dict[str, tuple[str, str, bool]]] = field(
        default_factory=lambda: {
            TEAM: {BEA: ("Bea Lindqvist", "Builder", False), ADA: ("Ada Mbeki", "Admin", True)},
            OTHER_TEAM: {VIK: ("Vik Anand", "Builder", False)},
        }
    )
    unread: set[str] = field(default_factory=set[str])
    people_unread: bool = False
    down: bool = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.down:
            return httpx.Response(503)
        if path.startswith("/v1/policies/"):
            key = path.rsplit("/", 1)[1]
            return (
                httpx.Response(503) if key in self.unread else _envelope({"key": key, "value": self.policies.get(key)})
            )
        if path == "/v1/team-people":
            if self.people_unread:
                return httpx.Response(503)
            team = self.members.get(request.url.params["teamId"], {})
            asked = {e.lower() for e in request.url.params.get_list("emails")}
            people = [
                {"email": e, "name": name, "role": role, "admin": admin}
                for e, (name, role, admin) in team.items()
                if e in asked
            ]
            admins = [{"email": e, "name": name} for e, (name, _, admin) in team.items() if admin]
            return _envelope({"people": people, "admins": admins})
        return _envelope([])


@dataclass
class Tools:
    """tools-service's grantable operations as it answers them; `down` makes it unreachable."""

    rows: list[dict[str, Any]]
    down: bool = False

    def handler(self, _request: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if self.down else _envelope(self.rows)


def tool(name: str, data_class: str | None) -> dict[str, Any]:
    """A grantable row of a module with `data_class`; None is a tool that names no module and so carries none."""
    return {**op(name), **({"dataClassification": data_class} if data_class else {"moduleId": None})}


@dataclass
class Rig:
    client: AsyncClient
    platform: Platform
    tools: Tools
    engine: AsyncEngine
    runtime: Any

    async def agent(self, headers: dict[str, str] = BUILDER, name: str = "Payee Checker", **more: Any) -> str:
        made = _ok(
            await self.client.post("/v1/agents", json={"name": name, "role": "Checks payees", **more}, headers=headers),
            201,
        )
        return str(made["id"])

    async def governance(self, agent_id: str, headers: dict[str, str] = BUILDER) -> Any:
        return _ok(await self.client.get(f"/v1/agents/{agent_id}", headers=headers))["governance"]

    async def set(self, agent_id: str, body: dict[str, Any], headers: dict[str, str] = BUILDER) -> httpx.Response:
        return await self.client.put(f"/v1/agents/{agent_id}/governance", json=body, headers=headers)

    async def audit(self, action: str) -> list[dict[str, Any]]:
        """The audit entries of `action` this service has written, oldest first, each with its actor."""
        with tenant_scope(TENANT):
            async with tenant_tx(self.engine) as c:
                rows = (await c.execute(sa.select(agents_outbox).order_by(agents_outbox.c.created_at))).mappings().all()
        return [{**r["payload"], "actor": r["actor"]} for r in rows if r["payload"].get("action") == action]


@asynccontextmanager
async def rig(monkeypatch: pytest.MonkeyPatch, tools: list[dict[str, Any]] | None = None) -> AsyncGenerator[Rig]:
    """The app with a signed-in person's token checked as platform-service's, reading the team's policies and people
    from a stand-in platform-service and its grantable tools from a stand-in tools-service."""
    platform, directory = Platform(), Tools(tools or [])
    edge = httpx.AsyncClient(transport=httpx.MockTransport(platform.handler), base_url="http://platform")
    built = app_module.service_client

    def service_client(
        settings: Settings, http: httpx.AsyncClient, audience: str, *, scopes: list[str] | None = None
    ) -> ServiceClient | None:
        if audience != "platform":
            return built(settings, http, audience, scopes=scopes)
        asks = scopes or ["settings:view"]
        return ServiceClient(edge, dev_service_signer(), "agents", "platform", asks, tenant=current_tenant)

    monkeypatch.setattr(app_module, "service_client", service_client)
    settings = Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED, platform_url="http://platform.invalid")
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)
    services = ServiceAuth(
        audience="agents", verifiers=service_verifiers(settings, "agents"), scopes=settings.service_scopes
    )
    identity = Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0, services=services)
    auth = Auth(identity, services)
    app = app_module.create_app(
        settings,
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        auth=auth,
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        rt = app.state.runtime
        tools_edge = httpx.AsyncClient(transport=httpx.MockTransport(directory.handler), base_url="http://tools")
        service = ServiceClient(tools_edge, dev_service_signer(), "agents", "tools", tenant=current_tenant)
        rt.tool_directory = ToolsOperations(service, ttl_s=0)
        yield Rig(client, platform, directory, engine, rt)


async def test_the_data_class_is_the_highest_of_the_tools_and_never_public_when_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = [tool("read_ledger", "confidential"), tool("list_branches", "public"), tool("look_up_rate", "internal")]
    async with rig(monkeypatch, offered) as r:
        aid = await r.agent()
        granted = ["read_ledger", "list_branches", "look_up_rate", "workflow:dispute_email"]
        _ok(await save_agent(r.client, aid, {"toolIds": granted}, headers=BUILDER))
        r.tools.rows = offered[:2]  # look_up_rate is no longer offered: a stale grant
        data_class = (await r.governance(aid))["dataClass"]
        assert (data_class["value"], data_class["status"], data_class["fromTools"], data_class["declared"]) == (
            "confidential",
            "from_tools",
            "confidential",
            None,
        ), data_class
        assert sorted(data_class["notCounted"]) == ["look_up_rate", "workflow:dispute_email"], data_class
        assert data_class["toolsUnread"] is False

        below = await r.set(aid, {"dataClass": "internal"})
        assert (below.status_code, below.json()["error"]["code"]) == (422, "class_below_tools"), below.text
        assert (await r.governance(aid))["dataClass"]["declared"] is None, "a refused class was saved"
        above = _ok(await r.set(aid, {"dataClass": "restricted"}))["governance"]["dataClass"]
        assert (above["value"], above["status"], above["declared"], above["fromTools"]) == (
            "restricted",
            "declared",
            "restricted",
            "confidential",
        ), above

        r.tools.down = True
        unread = (await r.governance(aid))["dataClass"]
        assert (unread["value"], unread["status"], unread["toolsUnread"], unread["declared"]) == (
            None,
            "unknown",
            True,
            "restricted",
        ), unread


async def test_a_new_agent_is_owned_by_the_person_who_makes_it_only_when_they_are_in_its_team(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def owner(headers: dict[str, str], read_as: dict[str, str] = BUILDER) -> str | None:
        made = (await r.governance(await r.agent(headers), read_as))["owner"]
        return made["email"] if made else None

    async with rig(monkeypatch) as r:
        assert await owner(BUILDER) == BEA
        assert await owner(await tools_service(acting_for=BEA)) == BEA, "the person a service acts for made it"

        visiting = person(KIM, "admin", acting=OTHER_TEAM)
        assert await owner(visiting, visiting) is None, "owned by a person who is not in the agent's team"
        assert await owner(await tools_service(acting_for=KIM)) is None
        assert await owner(await tools_service()) is None, "no person made it"

        r.platform.down = True
        aid = await r.agent()  # still 201
        unread = await r.governance(aid)
        assert (unread["owner"], unread["sponsor"]) == (None, None), unread


async def test_a_save_that_changes_nothing_leaves_no_audit_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    async with rig(monkeypatch) as r:
        aid = await r.agent()
        _ok(await r.set(aid, {"owner": ADA}))
        _ok(await r.set(aid, {"owner": ADA, "sponsor": ADA, "dataClass": None}))  # as the agent already is
        entries = await r.audit("agent.governance.changed")
        assert [(e["targetId"], e["detail"]["field"]) for e in entries] == [(aid, "owner")], entries

        # A change of each of the three leaves its own entry and saves no draft. A save rewrites version 1 under the
        # same number until a publish request names it, so one does first: any save now opens version 2.
        ask = {"version": 1, "note": "go"}
        _ok(await r.client.post(f"/v1/agents/{aid}/publish-requests", json=ask, headers=BUILDER), 201)
        after = _ok(await r.set(aid, {"owner": BEA, "sponsor": None, "dataClass": "restricted"}))
        entries = await r.audit("agent.governance.changed")
        changes = {(e["detail"]["field"], e["detail"]["before"], e["detail"]["after"]) for e in entries}
        assert {("owner", ADA, BEA), ("sponsor", ADA, None), ("dataClass", None, "restricted")} <= changes, entries
        assert len(entries) == 4, entries
        assert after["version"] == 1, "a change of who answers for the agent saved a draft"
