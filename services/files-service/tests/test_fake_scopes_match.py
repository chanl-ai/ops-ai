"""The fake files-service refuses a call as the real one does, so a test of a service cannot pass on a scope the
deployed service would refuse. Each route in the fake's table goes to the real app twice: with every other scope a
service may hold for files, which must be refused 403 `scope_required`, and with only the route's own, which must
not be."""

from __future__ import annotations

import re

import pytest

from ops_files_client.testing import ROUTE_SCOPES, RouteScope
from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from tests import test_api
from tests.test_api import Client

# The files-service tests' app fixture, defined beside the API tests.
client = test_api.client

# `kb` may hold these three; only the scanner may hold `files:decide`.
KB_ACTIONS = {"view", "create", "edit"}
# The scan hook checks its scope in the handler, after the body is valid; every other route checks before the body.
BODIES = {"/v1/files/scan-results": {"fileId": "x1", "status": "clean", "engine": "clamav"}}


def _as(service: str, tenant: str, scopes: list[str]) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service=service,
        audience="files",
        tenant_id=tenant,
        scopes=scopes,
        team_id="team_ops",
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("route", ROUTE_SCOPES, ids=lambda r: f"{r.method} {r.path}")
async def test_each_faked_route_needs_the_scope_the_table_names(client: Client, tenant: str, route: RouteScope) -> None:
    url = re.sub(r"\{\w+\}", "x1", route.path)
    body = BODIES.get(route.path, {})
    others = [f"files:{a}" for a in sorted(KB_ACTIONS - {route.action})]
    owner = "scanner" if route.action == "decide" else "kb"
    async with client() as c:
        refused = await c.request(route.method, url, headers=_as("kb", tenant, others), json=body)
        own = await c.request(route.method, url, headers=_as(owner, tenant, [f"files:{route.action}"]), json=body)
    code = refused.json().get("error", {}).get("code")
    assert (refused.status_code, code) == (403, "scope_required"), (others, refused.text)
    assert "scope_required" not in own.text, f"files:{route.action} alone was refused: {own.text}"
