"""The Risk area's reads, by failure mode: served while the install has not turned risk_area on; an answer that is not
the typed contract or does not say it is sample data; a record another team names; and a person reading in a team they
are not in. The rig's client checks every answer against the committed OpenAPI document."""

from __future__ import annotations

import pytest

from .conftest import DEMO_PASSWORD, SignInRig

ROUTES = (
    "/v1/risk/portfolio",
    "/v1/risk/projects/prj_atlas/hub",
    "/v1/risk/assessments/asm_atlas_cra/draft",
)


@pytest.fixture
def risk_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')


@pytest.fixture
def risk_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPS_FLAGS", raising=False)


async def test_every_risk_route_is_not_found_while_the_flag_is_off(risk_off: None, signin: SignInRig) -> None:
    for path in ROUTES:
        r = await signin.public.get(path, headers=signin.admin)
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


async def test_an_unknown_project_or_assessment_is_not_found(risk_on: None, signin: SignInRig) -> None:
    for path in ("/v1/risk/projects/prj_nope/hub", "/v1/risk/assessments/asm_nope/draft"):
        r = await signin.public.get(path, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)


async def test_a_person_reading_in_a_team_they_are_not_in_is_refused(risk_on: None, signin: SignInRig) -> None:
    email = f"risk-viewer@{signin.zone}"
    await signin.person(email)
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    token = {"Authorization": f"Bearer {r.json()['data']['token']}"}
    # Their own team reads; the rig's operations team, which they are not in, is refused on every route.
    assert (await signin.public.get(ROUTES[0], headers=token)).status_code == 200
    for path in ROUTES:
        r = await signin.public.get(path, headers={**token, "X-Team-Id": signin.ops_team})
        assert r.status_code == 403, (path, r.text)
        assert r.json()["error"]["code"] == "team_forbidden"
