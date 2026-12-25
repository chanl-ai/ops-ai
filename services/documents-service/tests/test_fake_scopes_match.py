"""The fake documents-service refuses a call as the real one does, so a test of a service cannot pass on a scope the
deployed service would refuse. Each route in the fake's table goes to the real app twice: with every other scope the
table names, which must be refused 403 `scope_required`, and with only the route's own, which must not be."""

from __future__ import annotations

import re

import pytest

from ops_documents_client.testing import ROUTE_SCOPES, RouteScope
from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S

from .conftest import Make

ACTIONS = {route.action for route in ROUTE_SCOPES}


def _as_agents(tenant: str, scopes: list[str]) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="documents",
        tenant_id=tenant,
        scopes=scopes,
        team_id="team_ops",
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("route", ROUTE_SCOPES, ids=lambda r: f"{r.method} {r.path}")
async def test_each_faked_route_needs_the_scope_the_table_names(make: Make, route: RouteScope) -> None:
    url = re.sub(r"\{\w+\}", "x1", route.path)
    s = make()
    async with s.client as c:
        others = [f"documents:{a}" for a in sorted(ACTIONS - {route.action})]
        refused = await c.request(route.method, url, headers=_as_agents(s.tenant, others), json={})
        own = await c.request(route.method, url, headers=_as_agents(s.tenant, [f"documents:{route.action}"]), json={})
    code = refused.json().get("error", {}).get("code")
    assert (refused.status_code, code) == (403, "scope_required"), (others, refused.text)
    assert "scope_required" not in own.text, f"documents:{route.action} alone was refused: {own.text}"
