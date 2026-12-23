"""A risk project's assessment intake (POST /v1/risk/projects/{id}/assessments, GET .../assessment, PUT
.../risk-level), by failure mode: points at a band's edge giving the wrong risk level; a submitted assessment leaving
the Portfolio and the inventory on the old level; a missing answer or an unknown option saved; a review added when its
answer is No, or missing when it is Yes; a level set by hand with no reason, or without an audit entry naming the
reason; a person without risk.manage or of another team submitting, and a risk user who is not the team's admin
setting a level by hand. Knowledge and agents are faked at the HTTP edge; the platform app, its store and its database
are real."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, SignInRig
from .test_risk_projects import (
    PROJECTS,
    Edge,
    FakeAgents,
    FakeKnowledge,
    risk_reader,
    sample_on,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)

INVENTORY = "/v1/risk/inventory"


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Set before `signin` builds the app, which reads its settings once.
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    kb, agents = FakeKnowledge(), FakeAgents()

    def client(audience: str, handler: Callable[[httpx.Request], Any]) -> ServiceClient:
        http = httpx.AsyncClient(base_url=f"http://{audience}", transport=httpx.MockTransport(handler))
        return ServiceClient(http, dev_service_signer(), "platform", audience)

    signin.app.state.risk_calls = PersonCalls.build(Settings(), kb=client("kb", kb), agents=client("agents", agents))
    return Edge(kb, agents)


# The five questions' answers, each named by its option; the points beside each are the ones the screen shows.
LOWEST = {
    "decides": "internal",  # 0; person 4, customers 2
    "personalData": "no",  # 0; yes 2, not_sure 1
    "actsOnOutput": "advice",  # 0; unchecked 3, checked_first 1
    "vendorModel": "no",  # 0; yes 1
    "reach": "under_100",  # 0; up_to_10000 1, over_10000 3
}


def _answers(**changed: str) -> dict[str, str]:
    return {**LOWEST, **changed}


async def _project(signin: SignInRig, name: str) -> dict[str, Any]:
    body = {"name": name, "kind": "model", "usesAi": True}
    r = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def _submit(signin: SignInRig, project_id: str, answers: dict[str, str], headers: Any = None) -> Any:
    return await signin.public.post(
        f"{PROJECTS}/{project_id}/assessments", json={"answers": answers}, headers=headers or signin.admin
    )


async def test_points_at_each_bands_edge_give_its_risk_level(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Band edges")
    edges = [
        (_answers(actsOnOutput="unchecked"), 3, "low"),
        (_answers(actsOnOutput="unchecked", vendorModel="yes"), 4, "medium"),
        (_answers(decides="customers", actsOnOutput="unchecked", vendorModel="yes"), 6, "medium"),
        (_answers(decides="customers", actsOnOutput="unchecked", vendorModel="yes", reach="up_to_10000"), 7, "high"),
        (_answers(decides="person", personalData="yes", actsOnOutput="unchecked", vendorModel="yes"), 10, "high"),
        (
            _answers(
                decides="person", personalData="yes", actsOnOutput="unchecked", vendorModel="yes", reach="up_to_10000"
            ),
            11,
            "critical",
        ),
    ]
    seen: list[tuple[int, str]] = []
    for answers, _, _ in edges:
        r = await _submit(signin, project["id"], answers)
        assert r.status_code == 201, r.text
        seen.append((r.json()["data"]["points"], r.json()["data"]["riskLevel"]))
    assert seen == [(points, level) for _, points, level in edges]


async def test_a_submitted_assessment_sets_the_level_the_portfolio_and_inventory_read(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage model")
    high = _answers(decides="customers", actsOnOutput="unchecked", vendorModel="yes", reach="up_to_10000")
    assert (await _submit(signin, project["id"], high)).status_code == 201
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert [(p["name"], p["residual"]) for p in portfolio] == [("Claims triage model", "high")], portfolio
    latest = await signin.public.get(f"{PROJECTS}/{project['id']}/assessment", headers=signin.admin)
    assert latest.status_code == 200, latest.text
    assert (latest.json()["data"]["riskLevel"], latest.json()["data"]["answers"]) == ("high", high), latest.text
    critical = _answers(decides="person", personalData="yes", actsOnOutput="unchecked", reach="over_10000")
    assert (await _submit(signin, project["id"], critical)).status_code == 201
    listed = (await signin.public.get(INVENTORY, params={"riskLevel": "critical"}, headers=signin.admin)).json()
    assert [(e["name"], e["riskLevel"]) for e in listed["data"]["data"]] == [("Claims triage model", "critical")], (
        listed
    )


async def test_a_project_with_no_assessment_reads_as_none_and_another_teams_project_as_404(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Not yet assessed")
    r = await signin.public.get(f"{PROJECTS}/{project['id']}/assessment", headers=signin.admin)
    assert (r.status_code, r.json()["data"]) == (200, None), r.text
    other = await risk_reader(signin, f"assess-peek@{signin.zone}")
    theirs = await signin.public.get(f"{PROJECTS}/{project['id']}/assessment", headers=other)
    assert (theirs.status_code, theirs.json()["error"]["code"]) == (404, "not_found"), theirs.text


async def test_a_missing_answer_or_unknown_option_is_refused_with_400_and_saves_nothing(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Bad answers")
    missing = {k: v for k, v in LOWEST.items() if k != "reach"}
    for answers, field in ((missing, "reach"), (_answers(vendorModel="maybe"), "vendorModel")):
        r = await _submit(signin, project["id"], answers)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
        assert field in r.text, r.text
    latest = await signin.public.get(f"{PROJECTS}/{project['id']}/assessment", headers=signin.admin)
    assert (latest.status_code, latest.json()["data"]) == (200, None), latest.text


async def test_personal_data_and_a_vendor_model_each_add_their_review_and_no_adds_none(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Vendor chatbot review")
    both = (await _submit(signin, project["id"], _answers(personalData="yes", vendorModel="yes"))).json()["data"]
    assert sorted((r["kind"], r["status"]) for r in both["reviews"]) == [("privacy", "waiting"), ("vendor", "waiting")]
    unsure = (await _submit(signin, project["id"], _answers(personalData="not_sure"))).json()["data"]
    assert unsure["reviews"] == [], unsure


async def test_a_level_set_by_hand_needs_a_reason_and_records_it_in_the_audit_log(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Loan approval pilot")
    assert (
        await _submit(signin, project["id"], _answers(decides="person", actsOnOutput="unchecked"))
    ).status_code == 201
    level = f"{PROJECTS}/{project['id']}/risk-level"
    for body in ({"riskLevel": "critical"}, {"riskLevel": "critical", "reason": "  "}):
        r = await signin.public.put(level, json=body, headers=signin.admin)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
    reason = "The pilot region approves unsecured loans without review."
    r = await signin.public.put(level, json={"riskLevel": "critical", "reason": reason}, headers=signin.admin)
    assert r.status_code == 200, r.text
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert [p["residual"] for p in portfolio] == ["critical"], portfolio
    audit = (await signin.public.get("/v1/audit?action=risk_project.risk_level_set", headers=signin.admin)).json()[
        "data"
    ]
    assert audit["pagination"]["total"] == 1, audit
    entry = json.dumps(audit["data"][0])
    assert reason in entry and "high" in entry and "critical" in entry, entry


async def test_a_new_assessment_keeps_a_hand_set_level_and_records_its_own_beside_it(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Payroll anomaly model")
    assert (await _submit(signin, project["id"], LOWEST)).status_code == 201
    reason = "Payroll runs for every branch on this model's flags."
    level = f"{PROJECTS}/{project['id']}/risk-level"
    put = await signin.public.put(level, json={"riskLevel": "critical", "reason": reason}, headers=signin.admin)
    assert put.status_code == 200, put.text
    again = await _submit(signin, project["id"], _answers(decides="person"))
    assert again.status_code == 201, again.text
    held = {k: again.json()["data"][k] for k in ("riskLevel", "projectLevel", "levelSource", "levelReason")}
    computed = held["riskLevel"]
    assert computed != "critical" and held == {
        "riskLevel": computed,
        "projectLevel": "critical",
        "levelSource": "manual",
        "levelReason": reason,
    }, held
    latest = (await signin.public.get(f"{PROJECTS}/{project['id']}/assessment", headers=signin.admin)).json()["data"]
    assert {k: latest[k] for k in held} == held, latest
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert [p["residual"] for p in portfolio] == ["critical"], portfolio


async def test_an_assessment_and_a_hand_set_level_read_as_edits_with_a_line_that_keeps_the_reason(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage model")
    submitted = await _submit(signin, project["id"], _answers(decides="person"))
    assert submitted.status_code == 201, submitted.text
    computed = submitted.json()["data"]["riskLevel"]
    reason = "Claims over the limit are paid without a second look."
    level = f"{PROJECTS}/{project['id']}/risk-level"
    assert (
        await signin.public.put(level, json={"riskLevel": "critical", "reason": reason}, headers=signin.admin)
    ).status_code == 200
    # The Audit page's Edited filter and the CSV export both hold the two entries, each with a line a person reads.
    edited = await signin.public.get("/v1/audit", params={"kind": "edited"}, headers=signin.admin)
    lines = {e["action"]: e["summary"] for e in edited.json()["data"]["data"]}
    assert lines.get("risk_project.assessed", "").startswith("Assessed Claims triage model:"), lines
    assert lines.get("risk_project.risk_level_set") == (
        f"Set the risk level of Claims triage model from {computed} to critical by hand: {reason}"
    ), lines
    exported = await signin.public.get(
        "/v1/audit/export", params={"format": "csv", "action": "risk_project.risk_level_set"}, headers=signin.admin
    )
    assert exported.status_code == 200 and lines["risk_project.risk_level_set"] in exported.text, exported.text


async def test_a_level_set_by_hand_on_a_project_not_yet_assessed_reads_from_not_assessed(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Treasury forecasting model")
    reason = "Treasury signs it off for every desk."
    level = f"{PROJECTS}/{project['id']}/risk-level"
    set_ = await signin.public.put(level, json={"riskLevel": "high", "reason": reason}, headers=signin.admin)
    assert set_.status_code == 200 and set_.json()["data"]["previousLevel"] is None, set_.text
    edited = await signin.public.get("/v1/audit", params={"kind": "edited"}, headers=signin.admin)
    lines = {e["action"]: e["summary"] for e in edited.json()["data"]["data"]}
    assert lines.get("risk_project.risk_level_set") == (
        f"Set the risk level of Treasury forecasting model from Not assessed to high by hand: {reason}"
    ), lines


async def test_only_the_projects_team_with_risk_manage_submits_and_only_its_admin_sets_a_level(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Kept assessment")
    other = await risk_reader(signin, f"assess-other@{signin.zone}")
    theirs = await _submit(signin, project["id"], LOWEST, headers=other)
    assert theirs.status_code == 404, theirs.text
    team = edge.kb.bases[project["kbId"]]["team"]
    reader = await risk_reader(signin, f"assess-reader@{signin.zone}", team=team)
    assert (await _submit(signin, project["id"], LOWEST, headers=reader)).status_code == 201
    r = await signin.public.put(
        f"{PROJECTS}/{project['id']}/risk-level", json={"riskLevel": "low", "reason": "Reviewed."}, headers=reader
    )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required"), r.text


async def test_a_person_without_risk_manage_is_refused_all_three_intake_routes(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Refused intake")
    email = f"assess-viewer@{signin.zone}"
    await signin.person(email, role="viewer")
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    viewer = {"Authorization": f"Bearer {signed.json()['data']['token']}"}
    at = f"{PROJECTS}/{project['id']}"
    seen = {
        "read": await signin.public.get(f"{at}/assessment", headers=viewer),
        "submit": await _submit(signin, project["id"], LOWEST, headers=viewer),
        "level": await signin.public.put(
            f"{at}/risk-level", json={"riskLevel": "low", "reason": "No."}, headers=viewer
        ),
    }
    codes = {k: (r.status_code, r.json()["error"]["code"]) for k, r in seen.items()}
    assert codes == dict.fromkeys(seen, (403, "admin_required")), codes
    latest = await signin.public.get(f"{at}/assessment", headers=signin.admin)
    assert latest.json()["data"] is None, latest.text


@pytest.mark.usefixtures("sample_on")
async def test_a_sample_install_refuses_an_assessment_and_a_level_set_with_409(signin: SignInRig) -> None:
    at = f"{PROJECTS}/rp_sample_any"
    submitted = await _submit(signin, "rp_sample_any", LOWEST)
    level = await signin.public.put(
        f"{at}/risk-level", json={"riskLevel": "low", "reason": "Reviewed."}, headers=signin.admin
    )
    codes = [(r.status_code, r.json()["error"]["code"]) for r in (submitted, level)]
    assert codes == [(409, "sample_source")] * 2, codes


async def test_another_teams_project_is_not_found_when_setting_its_level(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Other team level")
    email = f"level-other@{signin.zone}"
    await signin.person(email, role="admin")
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    other = {"Authorization": f"Bearer {signed.json()['data']['token']}"}
    r = await signin.public.put(
        f"{PROJECTS}/{project['id']}/risk-level", json={"riskLevel": "low", "reason": "Not mine."}, headers=other
    )
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), r.text


async def test_a_new_project_cannot_start_at_critical_without_an_assessment(edge: Edge, signin: SignInRig) -> None:
    r = await signin.public.post(
        PROJECTS,
        json={"name": "Critical at create", "kind": "model", "usesAi": True, "residual": "critical"},
        headers=signin.admin,
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
    assert "residual" in r.text, r.text
    assert edge.kb.calls == []


async def _assessments_of(signin: SignInRig, project_id: str) -> int:
    # risk_assessments is team-owned: on SQL Server its team policy hides every row from a transaction with no team,
    # so a count taken without one reads 0 whether or not the cascade ran.
    async with TenantDb(signin.engine).team_tx(signin.tenant, signin.security_team) as c:
        found = await c.execute(
            sa.text("SELECT count(*) FROM risk_assessments WHERE project_id = :p"), {"p": project_id}
        )
        return found.scalar_one()


async def test_an_assessed_project_is_deleted_with_its_assessments(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Assessed then deleted")
    assert (await _submit(signin, project["id"], LOWEST)).status_code == 201
    # The same read sees the row first, so the 0 after the delete is the cascade and not a read that cannot see it.
    assert await _assessments_of(signin, project["id"]) == 1
    gone = await signin.public.delete(f"{PROJECTS}/{project['id']}", headers=signin.admin)
    assert gone.status_code == 204, gone.text
    assert await _assessments_of(signin, project["id"]) == 0
