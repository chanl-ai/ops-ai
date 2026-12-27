"""An app that needs no sign-in (Website), by failure mode: its card reads connected while its Test answers that it must
be signed in first, a sentence about a sign-in the app does not have."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_plugin_sdk import Plugin
from ops_plugin_sdk.loader import Loaded
from ops_service_kit.settings import Settings
from ops_tools.modules.seed import load
from ops_tools.plugins.host import PluginHost
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings

from .conftest import build_app
from .test_app_accounts import admin
from .test_plugin_credentials import INSTALL
from .test_review_decisions import introspect, jwks

WEB = Plugin.beside(str(Path(__file__).resolve().parents[3] / "builtin-plugins/ops_plugin_web/__init__.py"))
APP = f"plugin:{WEB.manifest.id}"


@pytest.fixture
def sent() -> list[str]:
    """Each address the app's account was asked to read."""
    return []


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], sent: list[str]
) -> AsyncIterator[httpx.AsyncClient]:
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    settings = Settings()
    services = ServiceAuth(
        audience="tools", verifiers=service_verifiers(settings, "tools"), scopes=settings.service_scopes
    )
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0, services=services), services
    )
    store = ConnectionStore(engine, INSTALL)
    host = PluginHost(ModuleStore(engine), PluginBindings(engine), {}, [Loaded("web", WEB, None)], store)

    async def nobody_answers(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(404)

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(nobody_answers))
    app = build_app(engine, seed, tenant, auth=auth, install_clients=INSTALL, plugins=host, upstream=upstream)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c:
        yield c


async def test_an_app_that_needs_no_sign_in_reads_connected_and_its_test_passes(
    client: httpx.AsyncClient, tenant: str, sent: list[str]
) -> None:
    on = await client.put(f"/v1/apps/{APP}/team", json={"enabled": True, "sandbox": False}, headers=admin(tenant))
    assert on.status_code == 200, on.text
    conn = on.json()["data"]["connectionId"]
    card = (await client.get(f"/v1/apps/{APP}", headers=admin(tenant))).json()["data"]["card"]
    tested = await client.post(f"/v1/apps/{APP}/accounts/{conn}/test", json={"account": "team"}, headers=admin(tenant))
    assert card["appState"] == "connected", card
    assert tested.status_code == 200, tested.text
    assert tested.json()["data"]["health"]["status"] == "ok", tested.text
    assert sent == [], "the test read a system the app does not have"
    after = (await client.get(f"/v1/apps/{APP}", headers=admin(tenant))).json()["data"]["card"]
    assert after["appState"] == "connected", after
