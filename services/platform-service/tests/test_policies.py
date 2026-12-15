"""Workspace access policies at rest, by failure mode: a policy that starts closed, a change with no audit
entry, a change that leaves tokens on the old permission version, a value the policy does not take stored, and one
tenant's setting reaching another."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access import POLICIES
from ops_access.policies import BY_KEY, KINDS
from ops_identity import dev_service_signer, mint_service_token
from ops_platform.store.policies import Expect, PolicyChanged, PolicyStore
from ops_platform.store.roles import RoleStore
from ops_platform.store.tables import audit_entries, members, tenants
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.ids import new_id, now_iso

from .conftest import DEMO_PASSWORD, SignInRig, seed_tx

DEFAULTS: dict[str, Any] = {
    "requesterMayDecide": True,
    # A one-person workspace meets no security step until a second person joins.
    "securityStepsAlways": False,
    # No floor under the teams' approval rules until the Security team sets one.
    "approvalsFloor": {},
    "extractionFloor": 0.8,
    "stepUp": False,
    "publishReview": {},
    # No team set: a skill written as text publishes with a write the agent decides, shown as a hint.
    "skillPublishStrict": {},
    "companySignInRequired": False,
    "chatThreadsOwnerOnly": True,
    "egressNewHosts": "ask_security",
    "securityTeamAddsSecrets": False,
    "riskBusinessLines": {},
    "riskCorpusKbId": {},
    "memoryRetentionDays": None,
    "reviewSlaHours": 8,
    "mcpConnectionHours": 8,
    "toolWritesNeedApproval": {},
    # Approvals are off by default: no team lists an app whose writes wait.
    "appWritesNeedApproval": {},
    # Derived from appChanges and appChangesByApp for one release: an app is listed when its answer is "none".
    "appsChangeWithoutAsking": {},
    # The new switch and its per-app answers: no team asks until an admin turns it on (derived old keys above).
    "appChanges": {},
    "appChangesByApp": {},
    # No team set: off for every team until one turns it on.
    "aiSteps": {},
    "taskAssist": {},
    "checkBeforeSend": {},
    "pageImages": {},
    "readingTier": {},
    # Per team, no team set: one more ask of a read the model cannot finish, then a person, and Confirm and Approve
    # wait only for a read that needed a person.
    "extractRetries": {},
    "extractAfterRetry": {},
    "confirmNeedsRequired": {},
    # Per team and on unless a team turns it off: {} names no team, so every team masks.
    "aiStepsMaskPersonalData": {},
    # Per team and off until a team turns them on: strict skill publishing, and evals required to publish an agent.
    "evalsRequired": {},
    # No plugin is on until the platform admin turns it on for the install.
}
# What GET /v1/policies lists while the install's AI Risk area is off: the AI Risk settings are left out.
LISTED = {k: v for k, v in DEFAULTS.items() if BY_KEY[k].shown_on != "risk"}
# The AI uses: the one documented exception to open defaults, off until a team turns them on.
OFF_UNTIL_ON = ("aiSteps", "taskAssist", "checkBeforeSend", "pageImages")
ADA = "ada@harborpine.example"


async def tenant(engine: AsyncEngine) -> str:
    t = new_id("ten")
    async with seed_tx(engine, t) as c:
        await c.execute(
            tenants.insert().values(id=t, name=t, status="active", allowed_domains=[], created_at=now_iso())
        )
    return t


async def audit(engine: AsyncEngine, t: str) -> list[tuple[str, str, dict[str, object]]]:
    async with seed_tx(engine, t) as c:
        rows = await c.execute(
            sa.select(audit_entries.c.action, audit_entries.c.target_id, audit_entries.c.detail)
            .where(audit_entries.c.tenant_id == t)
            .order_by(audit_entries.c.at, audit_entries.c.id)
        )
    return [(r.action, r.target_id, r.detail) for r in rows]


async def test_a_new_workspace_has_every_policy_open_but_the_ai_uses_which_start_off(engine: AsyncEngine) -> None:
    assert {p.key: p.default for p in POLICIES} == DEFAULTS
    assert await PolicyStore(TenantDb(engine)).values(await tenant(engine)) == DEFAULTS
    # Per team, and no team named: no team has them until it turns them on.
    assert all(BY_KEY[k].per_team and DEFAULTS[k] == {} for k in OFF_UNTIL_ON)


async def test_a_change_is_audited_with_before_and_after_and_moves_the_permission_version(engine: AsyncEngine) -> None:
    db, t = TenantDb(engine), await tenant(engine)
    store, version = PolicyStore(db), await RoleStore(db).version(t)
    assert await store.set(t, "stepUp", True, by=ADA, request_id="r1") == (False, True)
    assert await store.set(t, "extractionFloor", 0.9, by=ADA, request_id="r2") == (0.8, 0.9)
    assert await store.set(t, "extractionFloor", None, by=ADA, request_id="r3") == (0.9, None)
    assert await store.values(t) == {**DEFAULTS, "stepUp": True, "extractionFloor": None}
    assert await RoleStore(db).version(t) == version + 3
    assert await audit(engine, t) == [
        ("policy.set", "stepUp", {"before": False, "after": True}),
        ("policy.set", "extractionFloor", {"before": 0.8, "after": 0.9}),
        ("policy.set", "extractionFloor", {"before": 0.9, "after": None}),
    ]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stepUp", "yes"),
        ("extractionFloor", 1.5),
        ("extractionFloor", True),
        ("memoryRetentionDays", 0),
        ("memoryRetentionDays", 1.5),
        ("reviewSlaHours", 0),
        ("reviewSlaHours", None),
        ("appWritesNeedApproval", "plugin:opsai.salesforce"),
        ("appWritesNeedApproval", [""]),
        ("appsChangeWithoutAsking", "plugin:opsai.salesforce"),
        ("noSuchPolicy", True),
    ],
)
async def test_a_value_the_policy_does_not_take_is_refused_and_nothing_written(
    engine: AsyncEngine, key: str, value: object
) -> None:
    db, t = TenantDb(engine), await tenant(engine)
    with pytest.raises(ValueError, match=key):
        await PolicyStore(db).set(t, key, value, by=ADA, request_id="r1")
    assert await PolicyStore(db).values(t) == DEFAULTS
    assert await audit(engine, t) == []


async def test_a_team_write_that_expects_a_value_is_refused_when_another_write_changed_it(signin: SignInRig) -> None:
    # Two real teams: the audit entry of a write names its team.
    team_a, _ = await _team_admin(signin, "ana")
    team_b, _ = await _team_admin(signin, "ben")
    t, store = signin.tenant, PolicyStore(TenantDb(signin.engine))
    await store.set(t, "riskBusinessLines", ["A"], by=ADA, request_id="r1", team_id=team_a)
    with pytest.raises(PolicyChanged):
        await store.set(t, "riskBusinessLines", ["B"], by=ADA, request_id="r2", team_id=team_a, only_if=Expect(None))
    assert (await store.values(t))["riskBusinessLines"] == {team_a: ["A"]}
    await store.set(t, "riskBusinessLines", ["B"], by=ADA, request_id="r3", team_id=team_a, only_if=Expect(["A"]))
    # Another team's part is its own: it is unset there, whatever team A holds.
    await store.set(t, "riskBusinessLines", ["C"], by=ADA, request_id="r4", team_id=team_b, only_if=Expect(None))
    assert (await store.values(t))["riskBusinessLines"] == {team_a: ["B"], team_b: ["C"]}
    written = [e for e in await audit(signin.engine, t) if e[0] == "policy.set"]
    assert [e[1] for e in written] == ["riskBusinessLines"] * 3, "the refused write left no entry"


async def test_one_tenants_setting_does_not_reach_another(engine: AsyncEngine) -> None:
    db, a, b = TenantDb(engine), await tenant(engine), await tenant(engine)
    await PolicyStore(db).set(a, "stepUp", True, by=ADA, request_id="r1")
    assert (await PolicyStore(db).values(a))["stepUp"] is True
    assert await PolicyStore(db).values(b) == DEFAULTS


async def test_only_who_holds_settings_manage_changes_a_policy_and_the_change_is_served(signin: SignInRig) -> None:
    email = f"team.admin@{signin.zone}"
    await signin.person(email, role="admin")
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.text("select team_id from members where email = :e"), {"e": email})).scalar_one()
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    other = {"Authorization": f"Bearer {r.json()['data']['token']}", "X-Team-Id": team}
    assert (await signin.public.put("/v1/policies/stepUp", json={"value": True}, headers=other)).status_code == 403
    assert (await signin.public.get("/v1/policies", headers=other)).status_code == 200

    listed = await signin.public.get("/v1/policies", headers=signin.admin)
    assert {p["key"]: p["value"] for p in listed.json()["data"]} == LISTED
    assert next(p for p in listed.json()["data"] if p["key"] == "stepUp")["changedBy"] == "settings.manage"
    put = await signin.public.put("/v1/policies/stepUp", json={"value": True}, headers=signin.admin)
    assert put.status_code == 200, put.text
    assert put.json()["data"] | {"effect": ""} == {
        "key": "stepUp",
        "value": True,
        "default": False,
        "changedBy": "settings.manage",
        "effect": "",
        "kind": "bool",
        "title": "Step-up on every approval",
        "shownOn": "policies",
    }
    listed = await signin.public.get("/v1/policies", headers=signin.admin)
    assert {p["key"]: p["value"] for p in listed.json()["data"]} == {**LISTED, "stepUp": True}
    assert ("policy.set", "stepUp", {"before": False, "after": True}) in await audit(signin.engine, signin.tenant)
    # A token minted after the change carries it, as does /me; services read the value there.
    again = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    # A token carries every policy but the ones decisions read live.
    in_token = {k: v for k, v in DEFAULTS.items() if not BY_KEY[k].live}
    assert again.json()["data"]["principal"]["policies"] == {**in_token, "stepUp": True}
    token = again.json()["data"]["token"]
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    assert claims["policies"] == {**in_token, "stepUp": True}
    me = await signin.public.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["data"]["policies"] == {**DEFAULTS, "stepUp": True}


async def test_a_key_or_value_the_catalogue_does_not_take_is_a_400(signin: SignInRig) -> None:
    for key, value in (("stepUp", 0.5), ("extractionFloor", 2), ("noSuchPolicy", True)):
        r = await signin.public.put(f"/v1/policies/{key}", json={"value": value}, headers=signin.admin)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "policy_value"), r.text


async def test_a_team_admin_sets_memory_retention_and_a_service_reads_it_for_its_own_tenant(signin: SignInRig) -> None:
    email = f"team.admin@{signin.zone}"
    await signin.person(email, role="admin")
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.text("select team_id from members where email = :e"), {"e": email})).scalar_one()
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    admin = {"Authorization": f"Bearer {r.json()['data']['token']}", "X-Team-Id": team}
    # Not a security team admin, but memory retention is any team admin's (chat.manage); stepUp is not.
    assert (await signin.public.put("/v1/policies/stepUp", json={"value": True}, headers=admin)).status_code == 403
    put = await signin.public.put("/v1/policies/memoryRetentionDays", json={"value": 30}, headers=admin)
    assert put.status_code == 200 and put.json()["data"]["value"] == 30, put.text

    def service(scopes: list[str], tenant: str) -> dict[str, str]:
        token = mint_service_token(
            dev_service_signer(), service="agents", audience="platform", tenant_id=tenant, scopes=scopes
        )
        return {"Authorization": f"Bearer {token}"}

    got = await signin.public.get("/v1/policies/memoryRetentionDays", headers=service(["settings:view"], signin.tenant))
    assert got.status_code == 200 and got.json()["data"]["value"] == 30, got.text
    other = await signin.public.get("/v1/policies/memoryRetentionDays", headers=service(["settings:view"], "ten_other"))
    assert other.json()["data"]["value"] is None, "another tenant's value"
    bare = await signin.public.get("/v1/policies/memoryRetentionDays", headers=service([], signin.tenant))
    assert (bare.status_code, bare.json()["error"]["code"]) == (403, "scope_required")


async def _team_admin(signin: SignInRig, name: str, role: str = "admin") -> tuple[str, dict[str, str]]:
    email = f"{name}@{signin.zone}"
    await signin.person(email, role=role)
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.text("select team_id from members where email = :e"), {"e": email})).scalar_one()
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return team, {"Authorization": f"Bearer {r.json()['data']['token']}", "X-Team-Id": team}


async def test_a_team_admin_sets_their_own_teams_publish_reviews_and_no_other_teams(signin: SignInRig) -> None:
    team_a, a = await _team_admin(signin, "ana")
    team_b, b = await _team_admin(signin, "ben")
    _, viewer = await _team_admin(signin, "vic", role="viewer")
    put = await signin.public.put("/v1/policies/publishReview", json={"value": {"agents": "always"}}, headers=a)
    assert put.status_code == 200, put.text
    assert put.json()["data"]["value"] == {team_a: {"agents": "always"}}
    put = await signin.public.put("/v1/policies/publishReview", json={"value": {"skills": "never"}}, headers=b)
    assert put.json()["data"]["value"] == {team_a: {"agents": "always"}, team_b: {"skills": "never"}}, put.text
    refused = await signin.public.put("/v1/policies/publishReview", json={"value": {"agents": "never"}}, headers=viewer)
    assert refused.status_code == 403, refused.text
    bad = await signin.public.put("/v1/policies/publishReview", json={"value": {"agents": "sometimes"}}, headers=a)
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "policy_value"), bad.text
    assert ("policy.set", "publishReview", {"before": None, "after": {"agents": "always"}}) in await audit(
        signin.engine, signin.tenant
    )
    # Read live on each decision, never from a token: a token leaves it out, a service reads it.
    token = a["Authorization"].removeprefix("Bearer ")
    assert "publishReview" not in json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["policies"]
    tools = mint_service_token(
        dev_service_signer(), service="tools", audience="platform", tenant_id=signin.tenant, scopes=["settings:view"]
    )
    live = await signin.public.get("/v1/policies/publishReview", headers={"Authorization": f"Bearer {tools}"})
    assert live.json()["data"]["value"][team_a] == {"agents": "always"}, live.text


async def test_a_team_admin_sets_their_teams_approval_rules_and_the_security_teams_floor_stops_a_looser_one(
    signin: SignInRig,
) -> None:
    """D5: the team's approval rules are `approvals.manage` in the team, which its admin holds and a builder does not;
    the Security team's floor (approvalsFloor) refuses a team's looser value and leaves a stricter one. Until every
    caller passes the record's own area, the only area a team may turn on alone is reviews."""
    team, ana = await _team_admin(signin, "ana")
    _, bo = await _team_admin(signin, "bo", role="builder")
    for unread in ({"agents": True}, {}):
        r = await signin.public.put("/v1/policies/requesterMayDecide", json={"value": unread}, headers=ana)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "policy_value"), r.text
    on = {"value": {"reviews": True}}
    put = await signin.public.put("/v1/policies/requesterMayDecide", json=on, headers=ana)
    assert put.status_code == 200 and put.json()["data"]["value"] == {team: {"reviews": True}}, put.text
    assert put.json()["data"]["changedBy"] == "approvals.manage"
    refused = await signin.public.put("/v1/policies/requesterMayDecide", json=on, headers=bo)
    assert refused.status_code == 403, refused.text
    floor = {"value": {"requesterMayDecide": False}}
    assert (await signin.public.put("/v1/policies/approvalsFloor", json=floor, headers=ana)).status_code == 403
    sec = await signin.security_admin_only(f"sec.floor@{signin.zone}")
    # 0 equals False but every reader tests `is False`, so a 0 floor would save and lock nothing.
    zero = await signin.public.put(
        "/v1/policies/approvalsFloor", json={"value": {"requesterMayDecide": 0}}, headers=sec
    )
    assert (zero.status_code, zero.json()["error"]["code"]) == (400, "policy_value"), zero.text
    put = await signin.public.put("/v1/policies/approvalsFloor", json=floor, headers=sec)
    assert put.status_code == 200, put.text
    looser = await signin.public.put("/v1/policies/requesterMayDecide", json=on, headers=ana)
    assert (looser.status_code, looser.json()["error"]["code"]) == (409, "approval_floor"), looser.text
    stricter = await signin.public.put("/v1/policies/requesterMayDecide", json={"value": False}, headers=ana)
    assert stricter.status_code == 200, stricter.text


async def test_only_the_security_team_lets_a_team_send_page_images(signin: SignInRig) -> None:
    """The page image leaves for the model provider: a team's own admin cannot turn it on for the team; a
    Security admin acting in that team can, and it applies to that team alone."""
    _, ana = await _team_admin(signin, "ana")
    refused = await signin.public.put("/v1/policies/pageImages", json={"value": True}, headers=ana)
    assert refused.status_code == 403, refused.text
    in_ops = {**signin.admin, "X-Team-Id": signin.ops_team}
    put = await signin.public.put("/v1/policies/pageImages", json={"value": True}, headers=in_ops)
    assert put.status_code == 200, put.text
    assert put.json()["data"]["value"] == {signin.ops_team: True}


async def test_a_team_admin_sets_how_an_unfinished_read_is_handled_for_their_team_and_a_viewer_cannot(
    signin: SignInRig,
) -> None:
    """The three choices documents-service and agents-service read live: a value outside a choice is refused, and a
    viewer, who lacks documents.manage, changes none of them."""
    team, ana = await _team_admin(signin, "ana")
    _, viewer = await _team_admin(signin, "vic", role="viewer")
    chosen = {"extractRetries": "2", "extractAfterRetry": "fail", "confirmNeedsRequired": "every"}
    got: dict[str, tuple[int, Any, Any]] = {}
    for key, value in chosen.items():
        put = await signin.public.put(f"/v1/policies/{key}", json={"value": value}, headers=ana)
        refused = await signin.public.put(f"/v1/policies/{key}", json={"value": value}, headers=viewer)
        body: dict[str, Any] = put.json().get("data") or {}
        got[key] = (put.status_code, body.get("value"), body.get("changedBy"))
        assert refused.status_code == 403, (key, refused.text)
    assert got == {k: (200, {team: v}, "documents.manage") for k, v in chosen.items()}, got
    bad = await signin.public.put("/v1/policies/extractRetries", json={"value": "3"}, headers=ana)
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "policy_value"), bad.text


async def test_every_member_reads_the_policies_and_only_the_cell_holder_changes_one(signin: SignInRig) -> None:
    # Policies are not secret: a team admin and a viewer read every value; a change stays per cell.
    for name, role in (("tara", "admin"), ("val", "viewer")):
        _, who = await _team_admin(signin, name, role=role)
        listed = await signin.public.get("/v1/policies", headers=who)
        assert listed.status_code == 200, listed.text
        assert {p["key"]: p["value"] for p in listed.json()["data"]} == LISTED
        one = await signin.public.get("/v1/policies/reviewSlaHours", headers=who)
        assert one.status_code == 200 and one.json()["data"]["value"] == 8, one.text
    refused = await signin.public.put("/v1/policies/reviewSlaHours", json={"value": 4}, headers=who)
    assert refused.status_code == 403, refused.text


async def test_every_policy_says_how_it_is_drawn_and_what_it_is_called(signin: SignInRig) -> None:
    """The Policies page draws each row from its kind and title: a policy added without them would show as a
    blank row or be guessed from its value's shape."""
    rows = (await signin.public.get("/v1/policies", headers=signin.admin)).json()["data"]
    assert {r["key"]: r["kind"] for r in rows} == {p.key: p.kind for p in POLICIES if p.shown_on != "risk"}
    assert all(r["kind"] in KINDS and r["title"] for r in rows), rows
    shown = {r["key"]: r["shownOn"] for r in rows}
    assert (shown["appChangesByApp"], shown["appsChangeWithoutAsking"], shown["stepUp"]) == (
        "approvals",
        "approvals",
        "policies",
    )


@pytest.fixture
def risk_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')


async def test_business_lines_are_listed_with_risk_on_and_take_names_of_80(risk_on: None, signin: SignInRig) -> None:
    rows = (await signin.public.get("/v1/policies", headers=signin.admin)).json()["data"]
    assert next(r["shownOn"] for r in rows if r["key"] == "riskBusinessLines") == "risk"
    long = await signin.public.put("/v1/policies/riskBusinessLines", json={"value": ["x" * 81]}, headers=signin.admin)
    assert long.status_code == 400, long.text
    put = await signin.public.put(
        "/v1/policies/riskBusinessLines", json={"value": ["Retail lending"]}, headers=signin.admin
    )
    assert put.status_code == 200, put.text
    assert put.json()["data"]["value"] == {signin.security_team: ["Retail lending"]}


async def test_business_lines_set_through_policies_keep_the_add_routes_limit_of_50(
    risk_on: None, signin: SignInRig
) -> None:
    """The add route stops at 50 lines; the policy route writes the same value, so it must stop there too."""
    lines = [f"Line {n}" for n in range(51)]
    over = await signin.public.put("/v1/policies/riskBusinessLines", json={"value": lines}, headers=signin.admin)
    assert over.status_code == 400, over.text
    put = await signin.public.put("/v1/policies/riskBusinessLines", json={"value": lines[:50]}, headers=signin.admin)
    assert put.status_code == 200, put.text
    shown = await signin.public.get("/v1/risk/business-lines", headers=signin.admin)
    assert len(shown.json()["data"]["data"]) == 50, shown.text


async def test_a_team_lists_the_apps_whose_writes_wait_through_the_route(signin: SignInRig) -> None:
    """appWritesNeedApproval takes a list, which a route typed for switches and numbers would refuse."""
    put = await signin.public.put(
        "/v1/policies/appWritesNeedApproval", json={"value": ["plugin:opsai.salesforce"]}, headers=signin.admin
    )
    assert put.status_code == 200, put.text
    assert put.json()["data"]["kind"] == "names"
    value = put.json()["data"]["value"]
    assert list(value.values()) == [["plugin:opsai.salesforce"]], value


async def test_a_team_admin_switches_an_apps_ask_before_changes_off_and_a_builder_cannot(signin: SignInRig) -> None:
    """appsChangeWithoutAsking is a team admin's (settings.manage): a builder manages apps but does not decide whether
    their writes stop asking the person in chat."""
    body = {"value": ["plugin:opsai.salesforce"]}
    put = await signin.public.put("/v1/policies/appsChangeWithoutAsking", json=body, headers=signin.admin)
    assert put.status_code == 200 and put.json()["data"]["kind"] == "names", put.text
    assert list(put.json()["data"]["value"].values()) == [["plugin:opsai.salesforce"]], put.text
    email = f"b.lane@{signin.zone}"
    user = await signin.person(email, role="builder")
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.select(members.c.team_id).where(members.c.user_id == user))).scalar_one()
    token = (await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})).json()
    builder = {"Authorization": f"Bearer {token['data']['token']}", "X-Team-Id": team}
    refused = await signin.public.put("/v1/policies/appsChangeWithoutAsking", json={"value": []}, headers=builder)
    assert refused.status_code == 403, refused.text
