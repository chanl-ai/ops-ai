"""A person's Try signs in the way their app card says, by failure mode: a person with no sign-in of their own sees
"needs sign-in" on the card while their Try runs on the team's token; a person with their own sign-in is shown
connected while their Try sends another token."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings
from ops_tools.modules.seed import load
from ops_tools.store.modules import Module, ModuleStore

from .conftest import build_app, opa_client
from .test_calls import bank_module
from .test_connection_test import JAMES, MAYA, SETTINGS, TEAM, System, connection
from .test_review_decisions import introspect, jwks, person

TRY = "/v1/tool-modules/tries"
TOOL = "limited_crm"


@pytest.fixture
def system() -> System:
    return System()


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], system: System
) -> AsyncIterator[httpx.AsyncClient]:
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    settings = Settings()
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="tools", verifiers=service_verifiers(settings, "tools"), scopes=settings.service_scopes),
    )
    async with opa_client() as opa:
        app = build_app(engine, seed, tenant, auth=auth, upstream=system.client(), opa=opa)
        hooks = {"response": [response_checker(app)]}
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks) as c,
        ):
            yield c


async def _tool_on(engine: AsyncEngine, tenant: str, conn: str) -> None:
    """A read tool of the team's whose address is the connection's."""
    module = bank_module(tenant, "crm")
    module |= {"team_id": TEAM, "egress_hosts": ["crm.bank.test"], "connection_id": conn}
    await ModuleStore(engine).put(cast(Module, module), expected_revision=None)


async def _card(client: httpx.AsyncClient, tenant: str, conn: str, who: tuple[str, dict[str, str]]) -> dict[str, Any]:
    r = await client.get(f"/v1/apps/{conn}", headers=person(tenant, *who))
    assert r.status_code == 200, r.text
    return r.json()["data"]["card"]


async def _try(client: httpx.AsyncClient, tenant: str, who: tuple[str, dict[str, str]]) -> dict[str, Any]:
    r = await client.post(TRY, json={"tool": TOOL, "input": {}}, headers=person(tenant, *who))
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def test_a_person_with_no_sign_in_of_their_own_is_shown_needs_sign_in_and_their_try_never_uses_the_teams(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, system: System
) -> None:
    conn = await connection(client, engine, tenant, SETTINGS)
    await _tool_on(engine, tenant, conn)
    card = await _card(client, tenant, conn, MAYA)
    tried = await _try(client, tenant, MAYA)
    assert card["appState"] == "needs_sign_in", card
    assert "at-team" not in system.seen, (system.seen, tried)
    assert tried["kind"] == "ran" and tried["output"]["error"]["code"] == "CONNECTION_NOT_LINKED", tried


async def test_a_person_with_their_own_sign_in_is_shown_connected_and_their_try_sends_it(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, system: System
) -> None:
    conn = await connection(client, engine, tenant, SETTINGS)
    await _tool_on(engine, tenant, conn)
    card = await _card(client, tenant, conn, JAMES)
    tried = await _try(client, tenant, JAMES)
    assert card["appState"] == "connected", card
    assert system.seen == ["at-james"], (system.seen, tried)
