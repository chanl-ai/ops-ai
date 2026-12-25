"""A risk project's knowledge base, by failure mode: a base marked `app: "risk"` made by someone without AI Risk
manage, or its mark changed by a PATCH. `app` is set at create only. Tokens are minted and verified as
platform-service's are; a person holding AI Risk manage carries it in a custom role's cells, as the token of a risk
lead does."""

from __future__ import annotations

from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access import encode_grid
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_policy import mint
from ops_service_kit.settings import Settings

from .test_bases_and_sources import data
from .test_ownership import PLATFORM, _jwks, _no_keys  # pyright: ignore[reportPrivateUsage]

TEAM = "team_ops"
DOMAIN = "harborpine.example"
RISK_ROLE = "role_ai_risk"
RISK_GRID = {RISK_ROLE: encode_grid([("risk", "manage", "all")])}


def _as(engine: AsyncEngine, tenant: str, name: str, *, risk: bool = False, role: str = "builder") -> httpx.AsyncClient:
    """kb-service as platform-service would sign `name` in: a member of the team in `role`, holding AI Risk manage
    through a custom role when `risk`."""
    auth = Auth(
        Identity(audience="kb", jwks=_jwks, introspect=_no_keys, key_cache_s=0),
        ServiceAuth(audience="kb", verifiers=service_verifiers(Settings(), "kb")),
    )
    app = create_kb_app(
        engine, auth=auth, files=KnowledgeFiles(Path(mkdtemp(prefix="kb-files-"))), agents=StaticAgents()
    )
    claims: dict[str, Any] = {
        "sub": f"usr_{name}",
        "email": f"{name}@{DOMAIN}",
        "email_verified": True,
        "name": name,
        "kind": "person",
        "security_team": "team_security",
        "aud": ["kb"],
        "tenant_id": tenant,
        "team_ids": [TEAM],
        "roles": {TEAM: role},
        "access": {TEAM: [role, RISK_ROLE] if risk else [role]},
        "grids": RISK_GRID if risk else {},
        "perm_version": 1,
        "auth_method": "session",
    }
    headers = {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": TEAM}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://kb", headers=headers)


async def _make(client: httpx.AsyncClient, name: str, *, app: str | None = None, **more: Any) -> str:
    body: dict[str, Any] = {"name": name, "owner": f"james@{DOMAIN}", **more}
    if app is not None:
        body["app"] = app
    return data(await client.post("/v1/knowledge-bases", json=body), 201)["id"]


async def test_a_base_marked_risk_needs_ai_risk_manage_and_a_patch_never_changes_the_mark(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "ravi") as ravi:
        refused = await ravi.post("/v1/knowledge-bases", json={"name": "Sneaky", "owner": "ravi", "app": "risk"})
        assert refused.status_code == 403, refused.text
        plain = await _make(ravi, "Payroll review")
    async with _as(engine, tenant, "james", risk=True) as james:
        risk_base = await _make(james, "Vendor review", app="risk")
        await james.patch(f"/v1/knowledge-bases/{risk_base}", json={"app": "other", "description": "Changed"})
        await james.patch(f"/v1/knowledge-bases/{plain}", json={"app": "risk"})
        marks = [data(await james.get(f"/v1/knowledge-bases/{k}")).get("app") for k in (risk_base, plain)]
    assert marks == ["risk", None], marks
