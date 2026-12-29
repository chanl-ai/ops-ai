"""Tools that only load knowledge, by failure mode: an agent is offered a website's page tools, which need a source's
settings no agent has; Salesforce's article tools, which an agent can call, are kept from it; the app's page and card
count loading tools as tools to add; a sync, a preview, a picker or a watched folder is refused a loading tool its team
took out of the app; an agent's, a workflow's or a person's call of it is let through; and the refusal of a workflow's
call names a place that does not put the tool back, or the tool's own reply hides that a call is refused: the tool is
hidden, its app is not published, or it drifted from what was reviewed."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

import ops_tools.registry as reg
from ops_identity import Auth, Identity, ServiceAuth, dev_service_signer, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_plugin_sdk import Plugin
from ops_plugin_sdk.loader import Loaded
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings
from ops_tools.modules.seed import load
from ops_tools.plugins.host import PluginHost, module_id_of
from ops_tools.registry import ToolRegistry
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.egress import EgressStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings

from .conftest import build_app, opa_client, service_headers
from .test_acting_for import acting
from .test_app_accounts import admin
from .test_personal_sign_in import TEAM
from .test_plugin_credentials import INSTALL
from .test_review_decisions import PLATFORM, introspect, jwks

BUILTIN = Path(__file__).resolve().parents[3] / "builtin-plugins"
LOADERS = ("web", "confluence", "s3", "sharepoint")
PLUGINS = {n: Plugin.beside(str(BUILTIN / f"ops_plugin_{n}/__init__.py")) for n in (*LOADERS, "salesforce")}
WEB = PLUGINS["web"].manifest.id


def _auth() -> Auth:
    settings = Settings()
    services = ServiceAuth(
        audience="tools", verifiers=service_verifiers(settings, "tools"), scopes=settings.service_scopes
    )
    return Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0, services=services), services
    )


@pytest.fixture
def host(engine: AsyncEngine) -> PluginHost:
    loaded = [Loaded(n, p, None) for n, p in PLUGINS.items()]
    return PluginHost(ModuleStore(engine), PluginBindings(engine), {}, loaded, ConnectionStore(engine, INSTALL))


PAGE = "<html><head><title>Fees</title></head><body><p>The wire fee is 20 dollars.</p></body></html>"


async def _site(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/fees":
        return httpx.Response(200, text=PAGE, headers={"Content-Type": "text/html"})
    return httpx.Response(404)


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, host: PluginHost, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    """The gateway with the five apps, and one listed site for the Website app to read."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    await EgressStore(engine).add(tenant, "host", "example.test", actor="test", note="", at=datetime.now(UTC))
    async with opa_client() as opa, httpx.AsyncClient(transport=httpx.MockTransport(_site)) as site:
        app = build_app(
            engine, seed, tenant, opa=opa, auth=_auth(), install_clients=INSTALL, plugins=host, upstream=site
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c:
            yield c


async def test_agents_are_offered_salesforces_article_tools_and_no_tool_that_only_loads_knowledge(
    local_catalog: Any, host: PluginHost, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for p in PLUGINS.values():
        await host.bindings.put(tenant, TEAM, p.manifest.id, enabled=True, connection_id=None, settings={}, by="test")
    monkeypatch.setattr(reg, "acting_team", lambda: TEAM)
    rows = await ToolRegistry(local_catalog, host.store, host).grantable(tenant)
    offered = {r["name"] for r in rows}
    assert not sorted(n for n in offered if n.startswith(tuple(f"{x}_" for x in LOADERS)))
    salesforce = PLUGINS["salesforce"].manifest
    assert {salesforce.operation(t.name) for t in salesforce.tools} <= offered


async def test_an_app_that_only_loads_knowledge_counts_no_tools_and_says_what_it_does(
    client: httpx.AsyncClient, tenant: str
) -> None:
    app = f"/v1/apps/plugin:{WEB}"
    on = await client.put(f"{app}/team", json={"enabled": True, "sandbox": False}, headers=admin(tenant))
    assert on.status_code == 200, on.text
    page = (await client.get(app, headers=admin(tenant))).json()["data"]
    assert page["tools"] == [], page["tools"]
    card = page["card"]
    assert (card["toolsCount"], card["toolsAdded"], card["knowledgeOnly"]) == (0, 0, True), card


async def test_only_the_services_that_read_sources_call_a_loading_tool_the_team_took_out(
    client: httpx.AsyncClient, host: PluginHost, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "path", [str(BUILTIN), *sys.path])  # the app's tool is a function of its own package
    page = f"/v1/apps/plugin:{WEB}"
    on = await client.put(f"{page}/team", json={"enabled": True, "sandbox": False}, headers=admin(tenant))
    assert on.status_code == 200, on.text
    await host.bindings.set_tools(tenant, TEAM, WEB, [])

    async def called(service: str, act: str, **more: str) -> tuple[int, str]:
        token = service_token(
            dev_service_signer(),
            service=service,
            audience="tools",
            tenant_id=tenant,
            team_id=TEAM,
            scopes=["knowledge:run"] if service == "kb" else None,
            ttl_s=TEST_TOKEN_TTL_S,
        )
        body = {
            "tool": "web_get_page",
            "input": {"source": {"start": ["https://example.test/fees"]}, "id": "https://example.test/fees"},
            "key": new_id("call"),
            "runContext": {"act": act, "environment": "live"},
        }
        r = await client.post("/v1/calls", json=body, headers={"Authorization": f"Bearer {token}", **more})
        return r.status_code, r.text

    status, said = await called("kb", "kb-preview")
    assert status == 200 and "wire fee" in said, said
    # A watched folder's app names its own hosts; a website's are open to kb-service alone, a later check.
    status, said = await called("files", "watch")
    assert status == 200 and "EGRESS_DENIED" in said, said
    james = acting(tenant, team=TEAM, signer=PLATFORM)
    # What a caller says it is changes nothing: only the signed service does.
    for act, person in (("graph", {}), ("kb-preview", {}), ("agent:ag_x", {"X-Acting-For": james})):
        status, said = await called("agents", act, **person)
        assert status == 403 and "TOOL_NOT_ADDED" in said, f"{act}: {said}"
    # The app's page has no place to put such a tool back, so it offers no way to take one out.
    gone = await client.delete(f"{page}/tools/web_list_pages", headers=admin(tenant))
    assert (gone.status_code, gone.json()["error"]["code"]) == (400, "loads_knowledge"), gone.text


async def test_the_refusal_of_a_loading_tool_taken_out_names_the_command_that_puts_it_back(
    client: httpx.AsyncClient, host: PluginHost, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "path", [str(BUILTIN), *sys.path])
    app, tool = f"plugin:{WEB}", "web_get_page"
    signer = dev_service_signer()

    def workflow() -> dict[str, str]:
        signed = service_token(
            signer,
            service="agents",
            audience="tools",
            tenant_id=tenant,
            team_id=TEAM,
            scopes=["tools:view"],
            ttl_s=TEST_TOKEN_TTL_S,
        )
        return {"Authorization": f"Bearer {signed}"}

    async def refused() -> str | None:
        """The tool's reply says why a call of it is refused, and a workflow's call is refused with the same words."""
        r = await client.get(f"/v1/tools/{tool}", headers=workflow())
        assert r.status_code == 200, r.text
        about = r.json()["data"]
        assert about["loadsKnowledge"] is True
        body = {
            "tool": tool,
            "input": {"source": {"start": ["https://example.test/fees"]}, "id": "https://example.test/fees"},
            "key": new_id("call"),
            "runContext": {"act": "graph", "environment": "live"},
        }
        call = await client.post("/v1/calls", json=body, headers=workflow())
        if about["unavailable"] is None:
            assert call.status_code == 200, call.text
            return None
        error = call.json()["error"]
        assert call.status_code == 403 and error["code"] == about["unavailable"]["code"], call.text
        assert about["unavailable"]["message"] in error["message"], error
        return f"{error['code']}: {error['message']}"

    async def turned(on: bool) -> None:
        r = await client.put(f"/v1/apps/{app}/team", json={"enabled": on, "sandbox": False}, headers=admin(tenant))
        assert r.status_code == 200, r.text

    await turned(True)
    assert await refused() is None
    await host.bindings.set_tools(tenant, TEAM, WEB, [])
    said = await refused() or ""
    assert "TOOL_NOT_ADDED" in said and f"`opsai apps add-tool {app} {tool}`" in said and "Tools tab" not in said, said
    added = await client.post(f"/v1/apps/{app}/tools", json={"tools": [tool]}, headers=admin(tenant))
    assert added.status_code == 200, added.text
    assert await refused() is None
    await turned(False)
    assert "APP_OFF_FOR_TEAM" in (await refused() or "")


@pytest.mark.parametrize("why", ["operation_hidden", "module_not_published", "module_drifted"])
async def test_a_tool_whose_every_call_is_refused_says_so_before_it_is_called(
    client: httpx.AsyncClient, host: PluginHost, tenant: str, why: str
) -> None:
    on = await client.put(
        f"/v1/apps/plugin:{WEB}/team", json={"enabled": True, "sandbox": False}, headers=admin(tenant)
    )
    assert on.status_code == 200, on.text
    row = await host.store.get(tenant, module_id_of(PLUGINS["web"].manifest))
    assert row is not None
    shown = [{**o, "enabled": o["name"] != "web_get_page"} for o in row["operations"]]
    changed: Any = {
        "operation_hidden": {"operations": shown},
        "module_not_published": {"status": "draft"},
        "module_drifted": {"drift": True},
    }[why]
    await host.store.put({**row, **changed}, expected_revision=row["revision"])  # pyright: ignore[reportArgumentType]
    service = service_headers(tenant, team=TEAM)
    about = await client.get("/v1/tools/web_get_page", headers=service)
    assert about.status_code == 200, about.text
    refused: Any = about.json()["data"]["unavailable"]
    assert refused is not None and refused["code"] == why, refused
