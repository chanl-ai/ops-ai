"""The knowledge sources a team can read, by failure mode: an app that is off is listed among them, or one that is on
reads as connected before anyone has signed its team login in."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.resolve import mint_service_token
from ops_identity.service_keys import dev_service_signer
from ops_service_kit.settings import Settings
from ops_tools.modules.seed import load
from ops_tools.store.modules import ModuleStore

from .conftest import build_app
from .test_app_credential_edit import granting
from .test_plugins import host as plugin_host
from .test_review_decisions import REVIEWS, introspect, jwks, person
from .test_sign_in_place import ID, admin, signin_client
from .test_sign_in_refused import _account, _complete, _started  # pyright: ignore[reportPrivateUsage]


async def test_an_app_that_is_off_is_listed_as_off_and_not_among_the_readable_sources(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    store = ModuleStore(engine)
    await load(store, seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    settings = Settings()
    services = ServiceAuth(
        audience="tools",
        verifiers=service_verifiers(settings, "tools"),
        scopes={**settings.service_scopes, "kb": ["tools:view", "tools:run"]},
    )
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0, services=services), services
    )
    app = build_app(engine, seed, tenant, auth=auth, reviews=REVIEWS, plugins=plugin_host(engine, store))
    token = mint_service_token(
        dev_service_signer(),
        service="kb",
        audience="tools",
        tenant_id=tenant,
        scopes=["tools:view"],
        team_id="team_platform",
    )
    kb = {"Authorization": f"Bearer {token}"}
    # App states are asked as the person, with kb-service's token beside theirs.
    james = person(tenant, "James Richardson", {"team_platform": "builder"})
    as_james = {**james, "X-Service-Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c:
        readable = (await c.get("/v1/knowledge-sources", headers=kb)).json()["data"]
        off = await c.get("/v1/knowledge-sources/off", headers=as_james)
        offering = (await c.get("/v1/apps", params={"offers": "knowledge"}, headers=james)).json()["data"]
        nothing = {"offers": "knowledge", "search": "no such app"}
        searched = (await c.get("/v1/apps", params=nothing, headers=james)).json()["data"]
        # A caller with no right to view connections: a service token scoped to tools alone.
        refused = await c.get("/v1/knowledge-sources/off", headers=kb)
    assert off.status_code == 200, off.text
    listed = {(s["plugin"], s["source"]): s["appState"] for s in off.json()["data"]}
    assert listed.get(("test.desk", "pages")) in ("off", "needs_auth_config"), listed
    assert "test.desk" not in {s["plugin"] for s in readable}, readable
    offered = {a["id"] for a in offering["data"]}
    assert "plugin:test.desk" in offered and offering["pagination"]["total"] == len(offered), offering
    assert searched["pagination"]["total"] == 0, searched
    assert refused.status_code == 403 and "data" not in refused.json(), refused.text


async def test_an_app_reads_as_connected_only_once_the_team_login_is_signed_in(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> None:
    async with signin_client(engine, seed, tenant, catalog_tools, upstream=granting()) as c:

        async def status() -> str | None:
            listed = (await c.get("/v1/knowledge-sources", headers=admin(tenant))).json()["data"]
            return next(s["connectionStatus"] for s in listed if s["plugin"] == ID)

        account = await _account(c, tenant)
        before = await status()
        state = await _started(c, admin(tenant), account)
        done = await _complete(c, admin(tenant), account, state=state, code="the-code")
        assert done.status_code == 200, done.text
        assert (before, await status()) == ("draft", "healthy")
