"""The Risk area's reads, by failure mode: served while the install has not turned risk_area on; an answer that is not
the typed contract or does not say it is sample data; an unknown record; a member of the team who lacks access.manage;
a person reading in a team they are not in; and a route that asks the source for another team than the one the caller
acts in. The rig's client checks every answer against the committed OpenAPI document."""

from __future__ import annotations

import pytest

from ops_platform.risk import RiskAssessmentDraft, SampleRiskSource

from .conftest import DEMO_PASSWORD, SignInRig

ROUTES = (
    "/v1/risk/portfolio",
    "/v1/risk/projects/prj_atlas/hub",
    "/v1/risk/assessments/asm_atlas_cra/draft",
    # The New project picker: the gate runs before the sample check, so it refuses as the reads do.
    "/v1/risk/subject-options",
    "/v1/risk/owner-options",
    "/v1/risk/business-lines",
    "/v1/risk/owner-options",
)


async def member_of_own_team(signin: SignInRig, email: str, role: str) -> dict[str, str]:
    """Headers of a signed-in person who is a member, with `role`, of a team of their own."""
    await signin.person(email, role=role)
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


@pytest.fixture
def risk_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


@pytest.fixture
def risk_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPS_FLAGS", raising=False)


async def test_every_risk_route_is_not_found_while_the_flag_is_off(risk_off: None, signin: SignInRig) -> None:
    # A malformed id too: the flag answers before the path is validated, so the area is never shown to exist.
    for path in (*ROUTES, "/v1/risk/projects/a.b/hub"):
        r = await signin.public.get(path, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)


async def test_a_member_without_access_manage_gets_not_found_while_the_flag_is_off(
    risk_off: None, signin: SignInRig
) -> None:
    token = await member_of_own_team(signin, f"risk-viewer-off@{signin.zone}", "viewer")
    for path in ROUTES:
        r = await signin.public.get(path, headers=token)
        assert r.status_code == 404, (path, r.text)


async def test_each_risk_route_answers_its_model_marked_sample(risk_on: None, signin: SignInRig) -> None:
    portfolio = (await signin.public.get(ROUTES[0], headers=signin.admin)).json()["data"]
    assert portfolio["source"] == "sample"
    assert portfolio["projects"][0]["residual"] == "high"
    assert {p["id"] for p in portfolio["projects"]} >= {"prj_atlas", "prj_claims_copilot"}

    hub = (await signin.public.get(ROUTES[1], headers=signin.admin)).json()["data"]
    assert (hub["source"], hub["project"]["id"]) == ("sample", "prj_atlas")
    assert hub["stats"]["risks"] == hub["stats"]["internalRisks"] + hub["stats"]["thirdPartyRisks"]

    draft = (await signin.public.get(ROUTES[2], headers=signin.admin)).json()["data"]
    assert (draft["source"], draft["projectName"]) == ("sample", "Atlas virtual assistant")
    assert draft["currentQuestionId"] in {q["id"] for q in draft["questions"]}


async def test_the_new_project_picker_on_a_sample_install_says_so_without_asking_agents(
    risk_on: None, signin: SignInRig
) -> None:
    # A sample install may name no agents endpoint at all: the refusal comes before one is needed.
    r = await signin.public.get("/v1/risk/subject-options", headers=signin.admin)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text


async def test_an_unknown_project_or_assessment_is_not_found(risk_on: None, signin: SignInRig) -> None:
    for path in ("/v1/risk/projects/prj_nope/hub", "/v1/risk/assessments/asm_nope/draft"):
        r = await signin.public.get(path, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)


async def test_a_member_without_access_manage_is_refused_every_risk_route(risk_on: None, signin: SignInRig) -> None:
    token = await member_of_own_team(signin, f"risk-member@{signin.zone}", "viewer")
    for path in ROUTES:
        r = await signin.public.get(path, headers=token)
        assert r.status_code == 403, (path, r.text)


async def test_a_person_reading_in_a_team_they_are_not_in_is_refused(risk_on: None, signin: SignInRig) -> None:
    token = await member_of_own_team(signin, f"risk-admin@{signin.zone}", "admin")
    # Their own team reads; the rig's operations team, which they are not in, is refused on every route.
    assert (await signin.public.get(ROUTES[0], headers=token)).status_code == 200
    for path in ROUTES:
        r = await signin.public.get(path, headers={**token, "X-Team-Id": signin.ops_team})
        assert r.status_code == 403, (path, r.text)
        assert r.json()["error"]["code"] == "team_forbidden"


async def test_another_teams_caller_cannot_read_this_teams_assessment(risk_on: None, signin: SignInRig) -> None:
    # The sample answers every team alike; a stored source answers only the owning team. Owned by the Security team
    # here, so the route must ask for the team the caller acts in, never one it was given.
    sample = signin.app.state.risk_source

    class OwnedBySecurity(SampleRiskSource):
        async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None:
            return await sample.draft(tenant_id, team_id, assessment_id) if team_id == signin.security_team else None

    signin.app.state.risk_source = OwnedBySecurity(sample.data)
    try:
        own = await signin.public.get(ROUTES[2], headers={**signin.admin, "X-Team-Id": signin.security_team})
        assert own.status_code == 200, own.text
        other_team = await member_of_own_team(signin, f"risk-other@{signin.zone}", "admin")
        other = await signin.public.get(ROUTES[2], headers=other_team)
        assert other.status_code == 404, other.text
    finally:
        signin.app.state.risk_source = sample
