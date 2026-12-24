"""The AI Risk reviewer's read of a risk project's knowledge base, by failure mode: a holder of AI Risk manage who is
not listed refused a base made for a risk project, or let into a named base that is not one, or let change what they
read; the base list showing a risk reviewer another named base, or hiding a risk base from them; a base marked `app:
"risk"` made by someone without AI Risk manage, or its mark changed by a PATCH; and a base's detail naming the wrong
reason a person reached it (`reachedAs`: risk_reviewer, listed, owner, creator, team or service). `app` is set at
create only. Tokens are minted and verified as platform-service's are; a person holding AI Risk manage carries it in
a custom role's cells, as the token of a risk lead does."""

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


def _named(*people: tuple[str, str]) -> dict[str, Any]:
    return {"members": {"mode": "named", "principals": [{"id": f"usr_{n}", "level": lv} for n, lv in people]}}


async def _make(client: httpx.AsyncClient, name: str, *, app: str | None = None, **more: Any) -> str:
    body: dict[str, Any] = {"name": name, "owner": f"james@{DOMAIN}", **more}
    if app is not None:
        body["app"] = app
    return data(await client.post("/v1/knowledge-bases", json=body), 201)["id"]


async def test_a_risk_manager_not_listed_reads_a_risk_base_only_and_changes_nothing(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james", risk=True) as james:
        risk_base = await _make(james, "Vendor review", app="risk", access=_named(("james", "editor")))
        plain = await _make(james, "Payroll review", access=_named(("james", "editor")))
    async with _as(engine, tenant, "leo", risk=True, role="viewer") as leo:
        assert (await leo.get(f"/v1/knowledge-bases/{risk_base}")).status_code == 200
        edit = await leo.patch(f"/v1/knowledge-bases/{risk_base}", json={"description": "Changed"})
        assert (edit.status_code, edit.json()["error"]["code"]) == (403, "not_shared"), edit.text
        other = await leo.get(f"/v1/knowledge-bases/{plain}")
        assert (other.status_code, other.json()["error"]["code"]) == (403, "not_shared"), other.text


async def test_the_base_list_shows_a_risk_manager_the_risk_bases_and_no_other_named_base(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _as(engine, tenant, "james", risk=True) as james:
        risk_base = await _make(james, "Vendor review", app="risk", access=_named(("james", "editor")))
        plain = await _make(james, "Payroll review", access=_named(("james", "editor")))
    async with _as(engine, tenant, "leo", risk=True, role="viewer") as leo:
        listed = {r["id"] for r in data(await leo.get("/v1/knowledge-bases"))["data"]}
    async with _as(engine, tenant, "ravi") as ravi:
        theirs = {r["id"] for r in data(await ravi.get("/v1/knowledge-bases"))["data"]}
    assert (risk_base in listed, plain in listed) == (True, False), listed
    assert (risk_base in theirs, plain in theirs) == (False, False), theirs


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


async def test_a_base_detail_names_how_the_caller_reached_it(engine: AsyncEngine, tenant: str) -> None:
    async with _as(engine, tenant, "james", risk=True) as james:
        # Named, with James not on the list: he reaches it as its creator; Nadia as listed; Maya as the owner.
        named = await _make(
            james, "Vendor review", app="risk", access=_named(("nadia", "viewer")), owner=f"maya@{DOMAIN}"
        )
        open_base = await _make(james, "Branch manual")

        async def reached(client: httpx.AsyncClient, kb_id: str) -> str:
            return data(await client.get(f"/v1/knowledge-bases/{kb_id}"))["reachedAs"]

        creator = await reached(james, named)
    async with _as(engine, tenant, "nadia") as nadia:
        listed = await reached(nadia, named)
    async with _as(engine, tenant, "maya") as maya:
        owner = await reached(maya, named)
    async with _as(engine, tenant, "leo", risk=True, role="viewer") as leo:
        reviewer = await reached(leo, named)
    async with _as(engine, tenant, "ravi") as ravi:
        team = await reached(ravi, open_base)
    assert [creator, listed, owner, reviewer, team] == ["creator", "listed", "owner", "risk_reviewer", "team"]
