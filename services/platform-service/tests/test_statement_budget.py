"""Every GET route of platform-service in its statement budget (`budgets.toml`, data-access standard DA1 and DA6), by
failure mode: a list whose statements grow with its rows, a route over its row, and a route that opens more
transactions or checks out more connections than its row lists. Each list the routes read grows by `n` people,
invites, keys, teams, custom roles and a person's grants of them, break-glass rows, the admin's connected assistants,
sign-in secrets and providers per seeding; the internal app's one GET is held by
the same file."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event

from ops_identity import ServiceClient, dev_service_signer
from ops_identity.testing import service_token
from ops_platform.as_person import PersonCalls
from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import (
    api_keys,
    members,
    risk_entries,
    risk_projects,
    role_assignments,
    roles,
    sessions,
    signin_break_glass,
    teams,
    users,
)
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.logging import captured_logging
from ops_service_kit.settings import Settings
from ops_service_kit.testing import SIZES, Seeded, SeedTeam, StatementBudget, budget_check, get_routes, over_budget

from .conftest import CALLER, MCP_URL, Platform, SignInRig
from .test_mcp_oauth import REGISTRATION
from .test_risk_projects import FakeAgents, FakeKnowledge

BUDGETS = Path(__file__).parents[1] / "budgets.toml"

statement_budget = pytest.fixture(budget_check)


@pytest.fixture(autouse=True)
def risk_area_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Risk area's routes answer only with their flag on; on here, so their budget is of the read, not the 404."""
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')


@pytest.fixture
def app(signin: SignInRig) -> FastAPI:
    return signin.app


@pytest.fixture
def client(signin: SignInRig) -> httpx.AsyncClient:
    return signin.public


@pytest.fixture
def seed_team(signin: SignInRig) -> SeedTeam:
    """`n` more people in the Security team (the rig admin's acting team), invites, API keys, teams, custom roles,
    sign-in secrets and OIDC providers; once, a SAML provider and a test sign-in through it for the ids their paths
    name."""
    ids: dict[str, str] = {
        "team_id": signin.ops_team,
        "role_id": "viewer",
        "key": "requesterMayDecide",
        # The Risk area's sample records (seed/risk-sample.json).
        "project_id": "prj_atlas",
        "assessment_id": "asm_atlas_cra",
    }

    async def seed(n: int) -> Seeded:
        now = now_iso()
        if "client_id" not in ids:
            # An assistant registered once, for the consent page's query and the connections the admin holds.
            made = await signin.public.post("/oauth/register", json=REGISTRATION)
            assert made.status_code == 201, made.text
            ids["client_id"] = made.json()["client_id"]
            ids["resource"] = f"{MCP_URL}/mcp/{signin.ops_team}"
            me = await signin.public.get("/v1/me", headers=signin.admin)
            ids["admin_id"] = me.json()["data"]["user"]["id"]
        async with signin.engine.begin() as c:
            for _ in range(n):
                user, team, role = new_id("usr"), new_id("team"), new_id("role")
                email = f"{user}@{signin.zone}"
                await c.execute(
                    users.insert().values(
                        id=user, tenant_id=signin.tenant, email=email, name=user, status="active", created_at=now
                    )
                )
                await c.execute(
                    members.insert().values(
                        id=new_id("mem"), tenant_id=signin.tenant, team_id=signin.security_team, user_id=user,
                        email=email, role="viewer", status="active", created_at=now, updated_at=now,
                    )
                )  # fmt: skip
                await mirror_membership(
                    c, tenant_id=signin.tenant, team_id=signin.security_team, user_id=user, member_role="viewer",
                    security_team=signin.security_team, granted_by="test", at=now,
                )  # fmt: skip
                ids.setdefault("person_id", user)
                # A break-glass row, a connected assistant of the admin's and a custom role given to the person.
                await c.execute(
                    signin_break_glass.insert().values(
                        tenant_id=signin.tenant, user_id=user, added_by="test", added_at=now
                    )
                )  # fmt: skip
                await c.execute(
                    sessions.insert().values(
                        id=new_id("ses"), tenant_id=signin.tenant, user_id=ids["admin_id"], auth_method="password",
                        refresh_hash=new_id("rh"), expires_at="2999-01-01T00:00:00.000Z", created_at=now,
                        last_seen_at=now, kind="mcp", client_id=ids["client_id"], team_id=signin.ops_team,
                        resource=ids["resource"], code_used_at=now,
                    )
                )  # fmt: skip
                await c.execute(
                    teams.insert().values(
                        id=team, tenant_id=signin.tenant, name=f"T {team}", owner_groups=[], scope="owned",
                        created_at=now,
                    )
                )  # fmt: skip
                await c.execute(
                    roles.insert().values(
                        tenant_id=signin.tenant, id=role, name=f"R {role}", builtin=False, description="",
                        created_at=now,
                    )
                )  # fmt: skip
                await c.execute(
                    role_assignments.insert().values(
                        id=new_id("ras"), tenant_id=signin.tenant, subject_kind="person", subject_id=ids["person_id"],
                        role_id=role, team_id=signin.security_team, granted_by="test", reason="test", source="grant",
                        created_at=now,
                    )
                )  # fmt: skip
                key = new_id("key")
                await c.execute(
                    api_keys.insert().values(
                        id=key, tenant_id=signin.tenant, team_id=signin.security_team, name="ci", prefix=key,
                        secret_hash="0" * 64, scopes=["read"], created_by=user, created_at=now,
                    )
                )  # fmt: skip
        emails = [f"{new_id('inv')}@{signin.zone}" for _ in range(n)]
        invited = await signin.public.post(
            "/v1/settings/members/invite", headers=signin.admin, json={"emails": emails, "role": "viewer"}
        )
        assert invited.status_code == 200, invited.text
        ids.setdefault("token", invited.json()["data"]["invites"][0]["token"])
        for i in range(n):
            put = await signin.public.put(
                f"/v1/settings/sign-in/secrets/BANK_{n}_{i}", json={"value": "s3cret"}, headers=signin.admin
            )
            assert put.status_code == 200, put.text
            await signin.oidc(f"o{n}x{i}.{signin.zone}")
        if "sp_id" not in ids:
            provider = await signin.saml(f"saml.{signin.zone}")
            listed = (await signin.public.get("/v1/settings/sign-in/providers", headers=signin.admin)).json()["data"]
            # The metadata path names the provider's service-provider id, the last part of its consumer URL.
            ids["sp_id"] = next(p for p in listed if p["id"] == provider)["saml"]["acsUrl"].rsplit("/", 1)[1]
            tried = await signin.public.post(f"/v1/settings/sign-in/providers/{provider}/test", headers=signin.admin)
            assert tried.status_code == 200, tried.text
            ids["flow_id"] = str(tried.json()["data"]["flowId"])
        return Seeded(headers=signin.admin, ids=dict(ids))

    return seed


@pytest.fixture
def sample_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


async def test_every_get_stays_in_its_budget(sample_source: None, statement_budget: StatementBudget) -> None:
    problems = await statement_budget(BUDGETS)
    assert problems == [], "\n".join(problems)


@pytest.fixture
def stored_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


async def test_the_risk_reads_on_saved_projects_stay_in_their_budget(
    stored_source: None, signin: SignInRig, tmp_path: Path
) -> None:
    """The portfolio and the hub on the stored source, at 5 and 50 saved projects, one of them standing for an agent;
    held to the `stored` rows of budgets.toml, every other route being measured by the test above."""
    agents = FakeAgents(agents={"agt_budget": ("Budget agent", signin.security_team)})

    def client(audience: str, handler: FakeAgents | FakeKnowledge) -> ServiceClient:
        http = httpx.AsyncClient(base_url=f"http://{audience}", transport=httpx.MockTransport(handler))
        return ServiceClient(http, dev_service_signer(), "platform", audience)

    signin.app.state.risk_calls = PersonCalls.build(
        Settings(), kb=client("kb", FakeKnowledge()), agents=client("agents", agents)
    )
    me = (await signin.public.get("/v1/me", headers=signin.admin)).json()["data"]["user"]["id"]
    ids: dict[str, str] = {}

    async def seed(n: int) -> Seeded:
        now = now_iso()
        async with signin.engine.begin() as c:
            for _ in range(n):
                project = new_id("rp").lower()
                subject = (None, None) if ids else ("agent", "agt_budget")
                ids.setdefault("project_id", project)
                await c.execute(
                    risk_projects.insert().values(
                        tenant_id=signin.tenant, id=project, team_id=signin.security_team, name=f"P {project}",
                        name_key=f"p {project}", kind="agent" if subject[0] else "vendor_feature",
                        subject_kind=subject[0], subject_id=subject[1], business_line=None, owner_user_id=me,
                        uses_ai=True, status="scoping", residual="medium", kb_id=f"kb_{project}", revision=0,
                        created_by=me, created_at=now, updated_at=now,
                    )
                )  # fmt: skip
                await c.execute(
                    risk_entries.insert().values(
                        tenant_id=signin.tenant, id=new_id("re").lower(), team_id=signin.security_team,
                        project_id=project, title="Open risk", category="Fairness", likelihood=3, impact=3,
                        inherent_score=9, status="open", origin="internal", revision=0, created_by=me,
                        created_at=now, updated_at=now,
                    )
                )  # fmt: skip
        return Seeded(headers=signin.admin, ids=dict(ids))

    rows: dict[str, Any] = tomllib.loads(BUDGETS.read_text())
    only = {f"GET {r}": {"not_budgeted": "measured on the sample source"} for r in get_routes(signin.app)}
    only.update(rows["stored"])
    held = tmp_path / "budgets.toml"
    held.write_text(
        "".join(f'["{k}"]\n' + "".join(f"{f} = {v!r}\n" for f, v in row.items()) for k, row in only.items())
    )
    with captured_logging("statement-budget") as stream:
        problems = await over_budget(signin.app, signin.public, seed, held, stream)
    assert problems == [], "\n".join(problems)
    assert agents.calls >= len(SIZES), "the hub read its saved project's agent"

    # The statement count stays flat whatever the team holds, so the rows a hub reads are checked on the statements: its
    # risk read names its project, while the team has 50 projects with an open risk each.
    sent: list[str] = []
    engine = signin.app_engine.sync_engine

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        sent.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        hub = await signin.public.get(f"/v1/risk/projects/{ids['project_id']}/hub", headers=signin.admin)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    assert hub.status_code == 200, hub.text
    reads = [s for s in sent if re.search(r"from\s+risk_entries", s, re.I)]
    assert reads and all(re.search(r"risk_entries\.project_id\s*=", s) for s in reads), reads


async def test_the_internal_get_stays_in_its_budget(platform: Platform) -> None:
    app, client = platform.internal_app, platform.internal

    tenant = (await platform.person()).tenant_id
    token = service_token(CALLER, service="agents", audience="platform", tenant_id=tenant)

    async def seed(_n: int) -> Seeded:
        return Seeded(headers={"Authorization": f"Bearer {token}"})

    with captured_logging("statement-budget") as stream:
        problems = await over_budget(app, client, seed, BUDGETS, stream)
    assert problems == [], "\n".join(problems)
