"""The Risk area by failure mode: served while the install has not turned risk_area on; an answer that is not the typed
contract or does not say it is sample data; an unknown record; a person reading or writing in a team they are not in;
a route that asks the source for another team than the one the caller acts in; a role without the area's cell (Chat
user reads nothing, Viewer only reads, Reviewer does not edit); an API key on a write; a bad range, metric, question or
instruction; a sample write that claims it was kept; and an answer citing a passage it does not carry. The rig's client
checks every answer against the committed OpenAPI document."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ops_platform.risk import RiskAssessmentDraft, SampleRiskSource
from ops_service_kit.ids import new_id

from .conftest import DEMO_PASSWORD, Platform, SignInRig

DRAFT = "/v1/risk/assessments/asm_atlas_cra"
ROUTES = (
    "/v1/risk/portfolio",
    "/v1/risk/projects/prj_atlas/hub",
    f"{DRAFT}/draft",
    "/v1/risk/overview",
)
ANSWERS = "/v1/risk/knowledge/answers"
DECISION = f"{DRAFT}/risks/r1/decision"
REWRITE = f"{DRAFT}/risks/r1/rewrite"
REGENERATE = f"{DRAFT}/risks/r1/regenerate"
ASKS = f"{DRAFT}/questions/C23/asks"
QUESTION = {"question": "Which policy covers a vendor changing its model provider?"}
# Each write with a body it accepts, by the cell it needs.
WRITES: dict[str, tuple[str, dict[str, str] | None]] = {
    "run": (ANSWERS, QUESTION),
    "run ": (ASKS, QUESTION),
    "edit": (REWRITE, {"instruction": "Say which vendor and how many days' notice."}),
    "edit ": (REGENERATE, None),
    "decide": (DECISION, {"decision": "accept"}),
}
SEED = Path(__file__).parents[1] / "seed" / "risk-sample.json"


@pytest.fixture
def risk_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')


@pytest.fixture
def risk_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPS_FLAGS", raising=False)


async def _as(signin: SignInRig, role: str) -> dict[str, str]:
    """A signed-in person holding `role` in a team of their own."""
    email = f"risk-{new_id('p')}@{signin.zone}"
    await signin.person(email, role=role)
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


async def test_every_risk_route_is_not_found_while_the_flag_is_off(risk_off: None, signin: SignInRig) -> None:
    for path in ROUTES:
        r = await signin.public.get(path, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)
        assert (await signin.public.get(path)).status_code == 401, path
    for path, body in WRITES.values():
        r = await signin.public.post(path, json=body, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)
        assert (await signin.public.post(path, json=body)).status_code == 401, path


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
    # Every passage a risk cites is in the draft's evidence, by number.
    evidence = {c["n"] for c in draft["evidence"]}
    assert evidence and all(c["n"] in evidence for r in draft["risks"] for c in r["citations"])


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
        email = f"risk-other@{signin.zone}"
        await signin.person(email)
        r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
        other = await signin.public.get(ROUTES[2], headers={"Authorization": f"Bearer {r.json()['data']['token']}"})
        assert other.status_code == 404, other.text
    finally:
        signin.app.state.risk_source = sample


async def test_a_write_on_another_teams_draft_is_refused(risk_on: None, signin: SignInRig) -> None:
    # A builder holds every risk cell, so only the draft's team stops them: the write reads the draft through the
    # source for the acting team before it changes anything, and a team outside theirs is refused outright.
    sample = signin.app.state.risk_source

    class OwnedBySecurity(SampleRiskSource):
        async def draft(self, tenant_id: str, team_id: str, assessment_id: str) -> RiskAssessmentDraft | None:
            return await sample.draft(tenant_id, team_id, assessment_id) if team_id == signin.security_team else None

    signin.app.state.risk_source = OwnedBySecurity(sample.data)
    try:
        own = await signin.public.post(
            DECISION, json={"decision": "accept"}, headers={**signin.admin, "X-Team-Id": signin.security_team}
        )
        assert own.status_code == 200, own.text
        builder = await _as(signin, "builder")
        for path, body in (WRITES["run "], WRITES["edit"], WRITES["edit "], WRITES["decide"]):
            r = await signin.public.post(path, json=body, headers=builder)
            assert r.status_code == 404, (path, r.text)
            r = await signin.public.post(path, json=body, headers={**builder, "X-Team-Id": signin.security_team})
            assert r.status_code == 403, (path, r.text)
            assert r.json()["error"]["code"] == "team_forbidden"
    finally:
        signin.app.state.risk_source = sample


async def test_a_chat_user_reads_no_risk_route(risk_on: None, signin: SignInRig) -> None:
    chat_user = await _as(signin, "chat_user")
    for path in ROUTES:
        r = await signin.public.get(path, headers=chat_user)
        assert r.status_code == 403, (path, r.text)
        assert r.json()["error"]["code"] == "role_required"


async def test_a_viewer_only_reads_and_a_reviewer_does_not_edit(risk_on: None, signin: SignInRig) -> None:
    viewer, reviewer = await _as(signin, "viewer"), await _as(signin, "approver")
    assert (await signin.public.get(ROUTES[3], headers=viewer)).status_code == 200
    for cell, (path, body) in WRITES.items():
        r = await signin.public.post(path, json=body, headers=viewer)
        assert r.status_code == 403, (cell, r.text)
        assert r.json()["error"]["code"] == "role_required"
        r = await signin.public.post(path, json=body, headers=reviewer)
        # The second line asks and decides but does not rewrite the draft.
        assert r.status_code == (403 if cell.strip() == "edit" else 200), (cell, r.text)


async def test_a_bad_overview_range_or_metric_is_refused(risk_on: None, signin: SignInRig) -> None:
    ok = await signin.public.get(
        ROUTES[3], params={"from": "2026-09-14", "to": "2026-10-31", "metric": "above_appetite"}, headers=signin.admin
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()["data"]
    assert (data["source"], data["metric"]) == ("sample", "above_appetite")
    assert all("2026-09-14" <= w["weekOf"] <= "2026-10-31" for w in data["weeks"]) and data["weeks"]
    cells = {(c["likelihood"], c["impact"]) for c in data["heatMap"]}
    assert cells == {(lk, im) for lk in range(1, 6) for im in range(1, 6)}
    for params in (
        {"from": "2026-10-31", "to": "2026-09-14"},  # from after to
        {"from": "2025-01-01", "to": "2026-03-01"},  # longer than 13 months
        {"metric": "revenue"},
    ):
        r = await signin.public.get(ROUTES[3], params=params, headers=signin.admin)
        assert r.status_code == 400, (params, r.text)
        assert r.json()["error"]["code"] == "validation_failed"


async def test_a_bad_question_or_instruction_is_refused(risk_on: None, signin: SignInRig) -> None:
    for path in (ANSWERS, ASKS):
        for question in ("", "   ", "x" * 501):
            r = await signin.public.post(path, json={"question": question}, headers=signin.admin)
            assert r.status_code == 400, (path, len(question), r.text)
            assert r.json()["error"]["code"] == "validation_failed"
    for instruction in ("", "x" * 1001):
        r = await signin.public.post(REWRITE, json={"instruction": instruction}, headers=signin.admin)
        assert r.status_code == 400, (len(instruction), r.text)
        assert r.json()["error"]["code"] == "validation_failed"


async def test_an_api_key_writes_nothing(risk_on: None, platform: Platform) -> None:
    # A key holds only its KEY_GRANTS and no risk cell; the Risk routes take a person's session only, so a key is
    # refused before any cell is read.
    person = await platform.person(roles=("admin",))
    key = await platform.api_key(person, scopes=("read", "write"))
    for path, body in WRITES.values():
        for headers in ({"Authorization": f"Bearer {key}"}, {"X-Api-Key": key}):
            r = await platform.public.post(path, json=body, headers=headers)
            assert r.status_code == 401, (path, r.text)
            # The code says a person's sign-in is needed, so a script author knows a different key will not help.
            assert r.json()["error"]["code"] == "person_required", (path, r.text)


async def test_a_risk_with_no_evidence_cannot_be_accepted(risk_on: None, signin: SignInRig) -> None:
    # r4 has no supporting evidence in the sample; it goes to the business as a question, never straight to accepted.
    r = await signin.public.post(f"{DRAFT}/risks/r4/decision", json={"decision": "accept"}, headers=signin.admin)
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "validation_failed"


async def test_a_sample_write_says_it_was_not_kept(risk_on: None, signin: SignInRig) -> None:
    before = (await signin.public.get(ROUTES[2], headers=signin.admin)).json()["data"]
    for cell, (path, body) in WRITES.items():
        r = await signin.public.post(path, json=body, headers=signin.admin)
        assert r.status_code == 200, (cell, r.text)
        assert r.json()["data"]["source"] == "sample", cell
    decided = (await signin.public.post(DECISION, json={"decision": "accept"}, headers=signin.admin)).json()["data"]
    assert (decided["riskId"], decided["decision"]) == ("r1", "accepted")
    rewritten = (await signin.public.post(REWRITE, json=WRITES["edit"][1], headers=signin.admin)).json()["data"]
    assert rewritten["risk"]["id"] == "r1" and rewritten["risk"]["risk"]
    # Nothing was stored: the draft reads as it did before every write.
    assert (await signin.public.get(ROUTES[2], headers=signin.admin)).json()["data"] == before


async def test_every_citation_an_answer_names_is_in_the_reply(risk_on: None, signin: SignInRig, tmp_path: Path) -> None:
    for path in (ANSWERS, ASKS):
        data = (await signin.public.post(path, json=QUESTION, headers=signin.admin)).json()["data"]
        named = {int(n) for n in re.findall(r"\[(\d+)\]", data["answer"])}
        assert named and named <= {c["n"] for c in data["citations"]}, data
    # A seed answer naming a passage it does not carry stops the service at start, not on the first question.
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    seed["answers"][0]["answer"] += " [99]"
    bad = tmp_path / "risk-sample.json"
    bad.write_text(json.dumps(seed), encoding="utf-8")
    with pytest.raises(ValueError, match="99"):
        SampleRiskSource.from_file(bad)


async def test_a_decision_or_ask_on_a_record_the_draft_lacks_is_not_found(risk_on: None, signin: SignInRig) -> None:
    for path, body in (
        (f"{DRAFT}/risks/r99/decision", {"decision": "accept"}),
        (f"{DRAFT}/risks/r99/rewrite", WRITES["edit"][1]),
        (f"{DRAFT}/risks/r99/regenerate", None),
        (f"{DRAFT}/questions/Q99/asks", QUESTION),
    ):
        r = await signin.public.post(path, json=body, headers=signin.admin)
        assert r.status_code == 404, (path, r.text)
