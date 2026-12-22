"""AI Risk stored records, by failure mode: an install with the area on and no source set still serving the sample, and
starting without a knowledge address; a current admin losing the AI Risk permission, or a viewer or builder gaining it;
the migration that grants it to existing roles missing one, raising a tenant's version twice or not at all, or writing
again on a second run; another team's or another project's risks, assessments and activity reaching a reader; a change
from a stale copy overwriting a newer one; a retried create saving twice; counts, bands and ratings disagreeing with
the saved risks, or a rating taken from the client; a project approved while a sign-off waits, or left approved after a
risk changes; a drafted risk accepted twice, a half-written draft after a failed answer, or a draft that slips past the
hourly ask limit; an owner who is not a member of the team; a sample install accepting a write. Knowledge and agents
are faked at the HTTP edge; the platform app, its store and its database are real.

Pinned here, because the plan does not fix them: request and reply field names (`id` is the client's record id,
`revision`, `likelihood`, `impact`, `residualLikelihood`, `residualImpact`, `dueOn`, `origin`, `owner`), the error codes
`stale_revision`, `already_created`, `no_assessment`, `sign_off_waiting`, `owner_not_member`, and the permission cell
`risk.manage`. Not covered here: the review decision route and the workflow (T3, T8, T9's decision legs, T14, T15)."""

from __future__ import annotations

import asyncio
import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from ops_platform import __main__ as entry
from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import members, role_assignments
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings, endpoint_env

from .conftest import DEMO_PASSWORD, SignInRig, alembic_config, seed_tx
from .test_risk_corpus import Kb, Rig  # pyright: ignore[reportPrivateUsage]
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    FakeAgents,
    _body,  # pyright: ignore[reportPrivateUsage]
    _own_team,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
)
from .test_self_approval_migration import _run  # pyright: ignore[reportPrivateUsage]

RISK_PERMISSION = "20261222_0100_risk_register"
BEFORE_RISK_PERMISSION = "20261220_1300_self_approve_reset"
LOWEST = {
    "decides": "internal",
    "personalData": "no",
    "actsOnOutput": "advice",
    "vendorModel": "no",
    "reach": "under_100",
}


@dataclass
class Answers(Kb):
    """The knowledge fake that records who asked each question and fails every answer from the `fail_from`th on."""

    sent: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    fail_from: int | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/answers"):
            self.sent.append((request.headers.get("authorization", ""), request.headers.get("x-team-id", "")))
            if self.fail_from is not None and len(self.sent) >= self.fail_from:
                raise httpx.ConnectError("refused", request=request)
        return await super().__call__(request)


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def rig(stored: None, signin: SignInRig) -> Rig:
    kb, agents = Answers(), FakeAgents()
    _wire(signin, kb, agents)
    return Rig(kb, agents)


@pytest.fixture
def no_source_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """The area on and no OPS_RISK_SOURCE, set before `signin` builds the app, which reads its settings once."""
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.delenv("OPS_RISK_SOURCE", raising=False)


@pytest.fixture
def sample_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


@pytest.fixture
def one_ask_an_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_RISK_ASKS_PER_HOUR", "1")


def _risk(**more: Any) -> dict[str, Any]:
    return {
        "id": new_id("re"),
        "title": "Model gives credit advice",
        "cause": "The prompt allows product advice",
        "consequence": "Customers act on unsuitable advice",
        "category": "Data privacy",
        "origin": "internal",
        "likelihood": 4,
        "impact": 5,
        **more,
    }


def _rows(r: httpx.Response) -> list[dict[str, Any]]:
    assert r.status_code == 200, r.text
    return r.json()["data"]["data"]


async def _project(signin: SignInRig, name: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    made = await signin.public.post(PROJECTS, json=_body(name), headers=headers or signin.admin)
    assert made.status_code == 201, made.text
    return made.json()["data"]


async def _risks(signin: SignInRig, project_id: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return await signin.public.get(f"{PROJECTS}/{project_id}/risks", headers=headers or signin.admin)


async def _add(signin: SignInRig, project_id: str, **more: Any) -> dict[str, Any]:
    made = await signin.public.post(f"{PROJECTS}/{project_id}/risks", json=_risk(**more), headers=signin.admin)
    assert made.status_code == 201, made.text
    return made.json()["data"]


async def _assess(signin: SignInRig, project_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    r = await signin.public.post(
        f"{PROJECTS}/{project_id}/assessments", json={"answers": LOWEST}, headers=headers or signin.admin
    )
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def _audited(signin: SignInRig, action: str, project_id: str) -> list[dict[str, Any]]:
    found = await signin.public.get(f"/v1/audit?action={action}", headers=signin.admin)
    assert found.status_code == 200, found.text
    return [e for e in found.json()["data"]["data"] if e.get("targetId") == project_id]


async def _set_status(signin: SignInRig, project_id: str, status: str) -> None:
    async with TenantDb(signin.engine).team_tx(signin.tenant, signin.security_team) as c:
        await c.execute(sa.text("UPDATE risk_projects SET status = :s WHERE id = :id"), {"s": status, "id": project_id})


async def _in_security_team(signin: SignInRig, email: str, role: str, role_id: str | None = None) -> dict[str, str]:
    """Headers of a person acting in the Security team (the one the rig's projects belong to) as `role`, who also holds
    the custom role `role_id` there when given."""
    user, at = await signin.person(email, role="viewer"), now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            members.insert().values(
                id=new_id("mem"), tenant_id=signin.tenant, team_id=signin.security_team, user_id=user, email=email,
                role=role, status="active", created_at=at, updated_at=at,
            )
        )  # fmt: skip
        await mirror_membership(
            c, tenant_id=signin.tenant, team_id=signin.security_team, user_id=user, member_role=role,
            security_team=signin.security_team, granted_by="test", at=at,
        )  # fmt: skip
        if role_id is not None:
            await c.execute(
                role_assignments.insert().values(
                    id=new_id("ras"), tenant_id=signin.tenant, subject_kind="person", subject_id=user, role_id=role_id,
                    team_id=signin.security_team, granted_by="test", reason="test", source="grant", created_at=at,
                )
            )  # fmt: skip
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {signed.json()['data']['token']}", "X-Team-Id": signin.security_team}


# T1
async def test_an_install_with_no_source_set_saves_projects(no_source_set: None, signin: SignInRig) -> None:
    _wire(signin, Kb(), FakeAgents())
    made = await signin.public.post(PROJECTS, json=_body("Default source"), headers=signin.admin)
    assert made.status_code == 201, made.text


def test_the_service_names_the_knowledge_setting_when_the_area_is_on_and_starts_without_it_when_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    async def serve(settings: Settings) -> None:
        started.append(settings.risk_source)

    def nothing(*_args: object, **_kwargs: object) -> None:
        return None

    # Only the outside world: the keys, the schema check, the log setup and the server itself.
    for name in ("require_keys", "require_current_schema", "configure_logging"):
        monkeypatch.setattr(entry, name, nothing)
    monkeypatch.setattr(entry, "serve", serve)
    monkeypatch.delenv("OPS_RISK_SOURCE", raising=False)
    monkeypatch.delenv(endpoint_env("kb"), raising=False)
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    with pytest.raises(SystemExit) as refused:
        entry.main()
    assert endpoint_env("kb") in str(refused.value), refused.value
    assert started == []
    monkeypatch.delenv("OPS_FLAGS")
    entry.main()
    assert len(started) == 1


# T2
async def test_only_a_holder_of_the_ai_risk_permission_opens_the_risk_routes(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    role = await signin.public.post(
        "/v1/roles",
        json={"name": "Risk only", "permissions": [{"area": "risk", "action": "manage", "scope": "all"}]},
        headers=signin.admin,
    )
    assert role.status_code == 201, role.text
    only = await _in_security_team(signin, f"risk-only@{signin.zone}", "viewer", role.json()["data"]["id"])
    viewer = await _in_security_team(signin, f"risk-viewer@{signin.zone}", "viewer")
    builder = await _in_security_team(signin, f"risk-builder@{signin.zone}", "builder")
    routes = [f"{PROJECTS}/{project['id']}/risks", f"{PROJECTS}/{project['id']}/assessments", "/v1/risk/portfolio"]
    opened = {who: [(await signin.public.get(p, headers=h)).status_code for p in routes] for who, h in
              (("admin", signin.admin), ("only", only))}  # fmt: skip
    refused = {who: [(await signin.public.get(p, headers=h)).status_code for p in routes] for who, h in
               (("viewer", viewer), ("builder", builder))}  # fmt: skip
    assert opened == {"admin": [200, 200, 200], "only": [200, 200, 200]}, opened
    assert refused == {"viewer": [403, 403, 403], "builder": [403, 403, 403]}, refused


def _risk_grants(url: str, tenant: str) -> tuple[list[tuple[str, str]], int]:
    """The (role, scope) pairs holding `risk.manage` in `tenant`, and its permission version."""
    held, version = asyncio.run(
        _run(
            url,
            tenant,
            [
                (
                    "SELECT role_id, scope FROM role_permissions WHERE tenant_id = :t AND area = 'risk' "
                    "AND action = 'manage' ORDER BY role_id",
                    {"t": tenant},
                ),
                ("SELECT permission_version FROM tenants WHERE id = :t", {"t": tenant}),
            ],
        )
    )
    return [(r[0], r[1]) for r in held], version[0][0]


def _risk_revision() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / f"migrations/versions/{RISK_PERMISSION}.py"
    spec = importlib.util.spec_from_file_location(RISK_PERMISSION, path)
    assert spec and spec.loader
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    return revision


async def _grant_again(url: str, revision: ModuleType) -> list[int]:
    """The revision's grant statements run a second time with no tenant context, as a deploy runs them: the rows its
    UPDATE and its INSERT each wrote."""
    engine = create_async_engine(url)
    wrote: list[int] = []
    try:
        async with engine.begin() as c:
            for statement in revision.grants(engine.dialect.name):
                result = await c.execute(sa.text(statement))
                if statement.startswith(("UPDATE tenants", "INSERT INTO role_permissions")):
                    wrote.append(result.rowcount)
    finally:
        await engine.dispose()
    return wrote


def test_the_grant_migration_gives_each_role_holding_manage_access_the_ai_risk_permission_and_runs_once(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The chain runs where the rows are: env.py reads the URL from Settings.
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    now = now_iso()
    # Per tenant, its roles as (id, builtin, cells). A holds manage access in two roles, B in one, C in none.
    seeded: dict[str, list[tuple[str, bool, list[tuple[str, str, str]]]]] = {
        "A": [
            ("admin", True, [("access", "manage", "all"), ("cases", "view", "all")]),
            ("auditor", False, [("access", "manage", "all")]),
            ("reader", False, [("cases", "view", "all")]),
        ],
        "B": [("admin", True, [("access", "manage", "all")]), ("viewer", True, [("cases", "view", "all")])],
        "C": [("reader", False, [("cases", "view", "all")])],
    }
    tenants = {name: new_id("ten") for name in seeded}
    command.downgrade(alembic_config(), BEFORE_RISK_PERMISSION)
    try:
        for name, roles in seeded.items():
            tenant = tenants[name]
            writes: list[tuple[str, dict[str, Any]]] = [
                (
                    "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                    "VALUES (:t, :t, 'active', '[]', :now)",
                    {"t": tenant, "now": now},
                )
            ]
            for role, builtin, cells in roles:
                writes.append(
                    (
                        "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
                        "VALUES (:t, :id, :id, :b, '', :now)",
                        {"t": tenant, "id": role, "b": builtin, "now": now},
                    )
                )
                writes += [
                    (
                        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
                        "VALUES (:t, :r, :a, :x, :s)",
                        {"t": tenant, "r": role, "a": a, "x": x, "s": s},
                    )
                    for a, x, s in cells
                ]
            asyncio.run(_run(database_url, tenant, writes))
        versions = {name: _risk_grants(database_url, tenant)[1] for name, tenant in tenants.items()}
    finally:
        command.upgrade(alembic_config(), "head")
    after = {name: _risk_grants(database_url, tenant) for name, tenant in tenants.items()}
    assert {name: held for name, (held, _) in after.items()} == {
        "A": [("admin", "all"), ("auditor", "all")],
        "B": [("admin", "all")],
        "C": [],
    }, after
    # A tenant's version rises once however many roles it gained, and not at all when it gained none.
    assert {name: version - versions[name] for name, (_, version) in after.items()} == {"A": 1, "B": 1, "C": 0}, after
    # A second run finds every holder already granted: no row written, no version raised.
    assert asyncio.run(_grant_again(database_url, _risk_revision())) == [0, 0]
    assert {name: _risk_grants(database_url, tenant) for name, tenant in tenants.items()} == after


# T4
async def test_another_team_or_another_project_reaches_none_of_a_projects_risks_assessments_or_activity(
    rig: Rig, signin: SignInRig
) -> None:
    mine, second = await _project(signin, "Claims triage"), await _project(signin, "Payroll vendor")
    risk = await _add(signin, mine["id"], title="Only on claims triage")
    assessment = await _assess(signin, mine["id"])
    assert [r["id"] for r in _rows(await _risks(signin, mine["id"]))] == [risk["id"]]
    assert _rows(await _risks(signin, second["id"])) == []
    other = await _own_team(signin, f"risk-other@{signin.zone}", "admin")
    seen = [
        (await signin.public.get(f"{PROJECTS}/{mine['id']}/{tail}", headers=other)).status_code
        for tail in ("risks", "assessments", f"assessments/{assessment['id']}", "activity")
    ]
    assert seen == [404, 404, 404, 404], seen
    here = await signin.public.get(f"{PROJECTS}/{mine['id']}/assessments/{assessment['id']}", headers=signin.admin)
    wrong = await signin.public.get(f"{PROJECTS}/{second['id']}/assessments/{assessment['id']}", headers=signin.admin)
    assert (here.status_code, wrong.status_code) == (200, 404), (here.text, wrong.text)
    assert _rows(await signin.public.get(f"{PROJECTS}/{second['id']}/assessments", headers=signin.admin)) == []
    activity = await signin.public.get(f"{PROJECTS}/{second['id']}/activity", headers=signin.admin)
    assert "Only on claims triage" not in activity.text and activity.status_code == 200, activity.text
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=other)).json()["data"]
    assert portfolio["summary"]["openRisks"] == 0 and portfolio["projects"] == [], portfolio


# T5
async def test_a_risk_or_project_changed_from_a_stale_copy_is_refused_with_the_reload_words(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    risk = await _add(signin, project["id"])
    path = f"{PROJECTS}/{project['id']}/risks/{risk['id']}"
    first = await signin.public.patch(
        path, json={"revision": risk["revision"], "mitigation": "Review"}, headers=signin.admin
    )
    assert first.status_code == 200 and first.json()["data"]["revision"] > risk["revision"], first.text
    stale = await signin.public.patch(
        path, json={"revision": risk["revision"], "mitigation": "Other"}, headers=signin.admin
    )
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale_revision"), stale.text
    assert "reload" in stale.json()["error"]["message"].lower(), stale.text
    assert "revision" in project, project
    edit = {"name": "Claims triage v2", "revision": project["revision"]}
    assert (
        await signin.public.patch(f"{PROJECTS}/{project['id']}", json=edit, headers=signin.admin)
    ).status_code == 200
    old = await signin.public.patch(f"{PROJECTS}/{project['id']}", json=edit, headers=signin.admin)
    assert (old.status_code, old.json()["error"]["code"]) == (409, "stale_revision"), old.text


# T6
async def test_a_retried_create_saves_one_risk_one_draft_and_one_sign_off_with_one_audit_entry_each(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    body = _risk()
    path = f"{PROJECTS}/{project['id']}/risks"
    twice = [await signin.public.post(path, json=body, headers=signin.admin) for _ in range(2)]
    assert [r.status_code for r in twice] == [201, 200], [r.text for r in twice]
    assert twice[0].json()["data"]["id"] == twice[1].json()["data"]["id"] == body["id"]
    changed = await signin.public.post(path, json={**body, "title": "Another risk"}, headers=signin.admin)
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "already_created"), changed.text
    assert len(_rows(await _risks(signin, project["id"]))) == 1
    assert len(await _audited(signin, "risk_entry.create", project["id"])) == 1
    assessment = await _assess(signin, project["id"])
    draft = {"id": new_id("rd")}
    drafted = [
        await signin.public.post(f"/v1/risk/assessments/{assessment['id']}/draft", json=draft, headers=signin.admin)
        for _ in range(2)
    ]
    assert all(r.is_success for r in drafted), [r.text for r in drafted]
    assert len(await _audited(signin, "risk_draft.create", project["id"])) == 1
    sign_off = {"id": new_id("rr")}
    signed = [
        await signin.public.post(f"{PROJECTS}/{project['id']}/sign-off", json=sign_off, headers=signin.admin)
        for _ in range(2)
    ]
    assert all(r.is_success for r in signed), [r.text for r in signed]
    assert len(await _audited(signin, "risk_project.request_sign_off", project["id"])) == 1


# T7
async def test_counts_ratings_and_status_tiles_are_worked_out_on_the_server_from_the_saved_risks(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    past, ahead = "2020-01-01", "2099-01-01"
    fixture = [  # open: five; closed: the two marked; one open risk is past due, and a closed one is too
        {"category": "Data privacy", "likelihood": 4, "impact": 5, "residualLikelihood": 2, "residualImpact": 2},
        {"category": "Data privacy", "likelihood": 2, "impact": 2, "dueOn": past, "close": True},
        {"category": "Data privacy", "likelihood": 3, "impact": 3, "dueOn": ahead},
        {"category": "Fairness", "likelihood": 5, "impact": 5},
        {"category": "Fairness", "likelihood": 1, "impact": 3, "close": True},
        {"category": "Vendor dependency", "likelihood": 2, "impact": 4, "dueOn": past},
        {"category": "Vendor dependency", "likelihood": 1, "impact": 1},
    ]
    for row in fixture:
        risk = await _add(signin, project["id"], **{k: v for k, v in row.items() if k != "close"})
        if row.get("close"):
            closed = await signin.public.post(
                f"{PROJECTS}/{project['id']}/risks/{risk['id']}/close",
                json={"revision": risk["revision"]},
                headers=signin.admin,
            )
            assert closed.status_code == 200, closed.text
    sent = await signin.public.post(
        f"{PROJECTS}/{project['id']}/risks", json=_risk(inherentScore=1), headers=signin.admin
    )
    assert (sent.status_code, sent.json()["error"]["code"]) == (400, "validation_failed"), sent.text
    reviewing, approved = await _project(signin, "In review one"), await _project(signin, "Approved one")
    await _set_status(signin, reviewing["id"], "in_review")
    await _set_status(signin, approved["id"], "approved")
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]
    summary = portfolio["summary"]
    assert (summary["openRisks"], summary["mitigationsOverdue"], summary["projectsWithOverdueMitigations"]) == (5, 1, 1)
    mix = {c["name"]: (c["high"], c["medium"], c["low"], c["total"]) for c in portfolio["categories"]}
    assert mix == {"Data privacy": (0, 1, 1, 2), "Fairness": (1, 0, 0, 1), "Vendor dependency": (0, 1, 1, 2)}, mix
    assert summary["projectsInReview"] == 1
    assert [p["status"] for p in portfolio["projects"]].count("approved") == 1, portfolio["projects"]


# T9
async def test_a_second_sign_off_is_refused_while_one_waits_and_a_change_after_approval_needs_changes(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    path = f"{PROJECTS}/{project['id']}/sign-off"
    none = await signin.public.post(path, json={"id": new_id("rr")}, headers=signin.admin)
    assert (none.status_code, none.json()["error"]["code"]) == (409, "no_assessment"), none.text
    await _assess(signin, project["id"])
    first = await signin.public.post(path, json={"id": new_id("rr")}, headers=signin.admin)
    assert first.is_success, first.text
    again = await signin.public.post(path, json={"id": new_id("rr")}, headers=signin.admin)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "sign_off_waiting"), again.text
    approved = await _project(signin, "Approved one")
    risk = await _add(signin, approved["id"])
    await _set_status(signin, approved["id"], "approved")
    edit = await signin.public.patch(
        f"{PROJECTS}/{approved['id']}/risks/{risk['id']}",
        json={"revision": risk["revision"], "mitigation": "Added"},
        headers=signin.admin,
    )
    assert edit.status_code == 200, edit.text
    hub = (await signin.public.get(f"{PROJECTS}/{approved['id']}/hub", headers=signin.admin)).json()["data"]
    assert hub["project"]["status"] == "changes_needed", hub["project"]


# T10 and T11
async def _drafted(signin: SignInRig, rig: Rig) -> tuple[dict[str, Any], httpx.Response]:
    project = await _project(signin, "Claims triage")
    assessment = await _assess(signin, project["id"])
    made = await signin.public.post(
        f"/v1/risk/assessments/{assessment['id']}/draft", json={"id": new_id("rd")}, headers=signin.admin
    )
    return {"project": project, "assessment": assessment}, made


async def test_accepting_a_drafted_risk_twice_adds_one_register_entry(rig: Rig, signin: SignInRig) -> None:
    made, drafted = await _drafted(signin, rig)
    assert drafted.is_success, drafted.text
    shown = await signin.public.get(f"/v1/risk/assessments/{made['assessment']['id']}/draft", headers=signin.admin)
    item = next(r for r in shown.json()["data"]["risks"] if r["evidence"] == "supported")
    accept = {"category": "Data privacy", "likelihood": 3, "impact": 3}
    path = f"/v1/risk/assessments/{made['assessment']['id']}/draft/items/{item['id']}/accept"
    twice = [await signin.public.post(path, json=accept, headers=signin.admin) for _ in range(2)]
    assert all(r.is_success for r in twice), [r.text for r in twice]
    assert twice[0].json()["data"]["id"] == twice[1].json()["data"]["id"]
    assert len(_rows(await _risks(signin, made["project"]["id"]))) == 1


async def test_a_failed_answer_saves_no_draft_and_every_answer_is_asked_as_the_officer(
    rig: Rig, signin: SignInRig
) -> None:
    kb = rig.kb
    assert isinstance(kb, Answers)
    kb.fail_from = 2
    made, failed = await _drafted(signin, rig)
    assert (failed.status_code, failed.json()["error"]["code"]) == (503, "knowledge_unavailable"), failed.text
    path = f"/v1/risk/assessments/{made['assessment']['id']}/draft"
    assert (await signin.public.get(path, headers=signin.admin)).status_code == 404
    assert await _audited(signin, "risk_draft.create", made["project"]["id"]) == []
    kb.fail_from = None
    again = await signin.public.post(path, json={"id": new_id("rd")}, headers=signin.admin)
    assert again.is_success, again.text
    assert set(kb.sent) == {(signin.admin["Authorization"], signin.security_team)}, kb.sent


async def test_a_person_with_fewer_asks_left_than_the_draft_has_questions_is_refused_before_any_is_asked(
    one_ask_an_hour: None, rig: Rig, signin: SignInRig
) -> None:
    _made, refused = await _drafted(signin, rig)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "ask_limit"), refused.text
    assert rig.kb.asked == []


# T12
async def test_an_owner_who_is_not_a_member_of_the_team_is_refused_with_the_words_to_pick_a_member(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage")
    owners = (await signin.public.get("/v1/risk/owner-options", headers=signin.admin)).json()["data"]["data"]
    stranger = await signin.person(f"stranger@{signin.zone}", role="viewer")
    path = f"{PROJECTS}/{project['id']}"
    member = await signin.public.patch(
        path, json={"owner": owners[0]["id"], "revision": project["revision"]}, headers=signin.admin
    )
    assert member.status_code == 200, member.text
    refused = await signin.public.patch(
        path, json={"owner": stranger, "revision": member.json()["data"]["revision"]}, headers=signin.admin
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "owner_not_member"), refused.text
    assert "member" in refused.json()["error"]["message"].lower(), refused.text


# T13
async def test_every_new_write_route_answers_the_sample_refusal_on_a_sample_install(
    sample_source: None, signin: SignInRig
) -> None:
    shown = await signin.public.get("/v1/risk/portfolio", headers=signin.admin)
    assert (shown.status_code, shown.json()["data"]["source"]) == (200, "sample"), "the area is on, on a sample install"
    project, risk, assessment, item = new_id("rp"), new_id("re"), new_id("as"), new_id("di")
    draft = f"/v1/risk/assessments/{assessment}/draft"
    writes: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", f"{PROJECTS}/{project}/risks", _risk()),
        ("PATCH", f"{PROJECTS}/{project}/risks/{risk}", {"revision": 0, "mitigation": "x"}),
        ("POST", f"{PROJECTS}/{project}/risks/{risk}/close", {"revision": 0}),
        ("PATCH", f"{PROJECTS}/{project}", {"name": "x", "revision": 0}),
        ("POST", f"{PROJECTS}/{project}/sign-off", {"id": new_id("rr")}),
        ("POST", draft, {"id": new_id("rd")}),
        ("POST", f"{draft}/items/{item}/accept", {"category": "Data privacy", "likelihood": 3, "impact": 3}),
        ("POST", f"{draft}/items/{item}/rewrite", {"text": "x"}),
        ("POST", f"{draft}/items/{item}/regenerate", {}),
        ("POST", f"{draft}/items/{item}/ask", {"question": "x"}),
    ]
    answered: list[tuple[str, int, str | None]] = []
    for method, path, body in writes:
        r = await signin.public.request(method, path, json=body, headers=signin.admin)
        error: dict[str, Any] = r.json().get("error") or {}
        answered.append((path.split(project)[-1] or path, r.status_code, error.get("code")))
    assert [(s, c) for _, s, c in answered] == [(409, "sample_source")] * len(writes), answered
