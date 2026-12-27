"""AI Risk's one list of assessment questions and risk levels (GET /v1/risk/assessment-form) and the retry rule of the
intake it describes, by failure mode: the list offering an answer the intake refuses, scoring one differently, or
leaving out one it accepts; the levels it gives disagreeing with the bands scoring uses, the filters the inventory takes
or the levels a new project may start at; a retried intake saving a second assessment and a second audit entry. The
platform app, its store and its database are real; Knowledge and agents are faked at the HTTP edge as in the other risk
tests."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_platform.risk_intake import AssessmentIn, RiskLevelIn
from ops_service_kit.settings import Settings

from .conftest import SignInRig
from .test_risk_assessment import LOWEST
from .test_risk_projects import PROJECTS, Edge, FakeAgents, FakeKnowledge

FORM = "/v1/risk/assessment-form"
INVENTORY = "/v1/risk/inventory"
# The words for a project with no level, decided once for every screen. The one place a test names them.
UNRATED_WORDS = "Not assessed"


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


async def _form(signin: SignInRig) -> dict[str, Any]:
    r = await signin.public.get(FORM, headers=signin.admin)
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True, r.text
    return r.json()["data"]


async def _project(signin: SignInRig, name: str) -> dict[str, Any]:
    r = await signin.public.post(PROJECTS, json={"name": name, "kind": "model", "usesAi": True}, headers=signin.admin)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _enum(prop: dict[str, Any], schema: dict[str, Any]) -> list[str]:
    """The values a request field accepts, inline or through a named definition."""
    if "enum" in prop:
        return prop["enum"]
    return schema["$defs"][prop["$ref"].rsplit("/", 1)[1]]["enum"]


def _level_for(points: int, levels: list[dict[str, Any]]) -> str:
    """The level whose band starts highest without passing `points`, read from the form's own bands."""
    return max((x for x in levels if x["minPoints"] <= points), key=lambda x: x["minPoints"])["value"]


async def test_every_answer_the_form_lists_is_accepted_and_scores_the_points_and_level_it_lists(
    edge: Edge, signin: SignInRig
) -> None:
    form = await _form(signin)
    # The five questions in the order the console draws them, each with at least two answers.
    assert [q["key"] for q in form["questions"]] == list(LOWEST), form["questions"]
    project = await _project(signin, "Every listed answer")
    floor = {q["key"]: min(q["options"], key=lambda o: o["points"]) for q in form["questions"]}
    seen: list[tuple[str, str, int, str]] = []
    wanted: list[tuple[str, str, int, str]] = []
    for q in form["questions"]:
        for option in q["options"]:
            chosen = {k: o["value"] for k, o in floor.items()} | {q["key"]: option["value"]}
            points = sum(floor[k]["points"] for k in floor if k != q["key"]) + option["points"]
            r = await signin.public.post(
                f"{PROJECTS}/{project['id']}/assessments", json={"answers": chosen}, headers=signin.admin
            )
            assert r.status_code == 201, f"{q['key']}={option['value']}: {r.text}"
            saved = r.json()["data"]
            seen.append((q["key"], option["value"], saved["points"], saved["riskLevel"]))
            wanted.append((q["key"], option["value"], points, _level_for(points, form["levels"])))
    assert seen == wanted


async def test_the_form_agrees_with_every_request_check_it_stands_for(edge: Edge, signin: SignInRig) -> None:
    form = await _form(signin)
    # Answers: what the intake's request accepts, question by question, is what the form lists.
    schema = AssessmentIn.model_json_schema(by_alias=True)
    accepted = {key: _enum(prop, schema) for key, prop in schema["$defs"]["AssessmentAnswers"]["properties"].items()}
    listed = {q["key"]: [o["value"] for o in q["options"]] for q in form["questions"]}
    assert listed == accepted
    # Levels: what a hand-set level accepts, plus the unrated row the inventory filter takes.
    by_hand = RiskLevelIn.model_json_schema(by_alias=True)
    set_by_hand = _enum(by_hand["properties"]["riskLevel"], by_hand)
    assert sorted(x["value"] for x in form["levels"]) == sorted(set_by_hand), form["levels"]
    assert form["unrated"]["value"] == "not_rated" and form["unrated"]["label"] == UNRATED_WORDS, form["unrated"]
    for value in [*(x["value"] for x in form["levels"]), form["unrated"]["value"]]:
        r = await signin.public.get(INVENTORY, params={"riskLevel": value}, headers=signin.admin)
        assert r.status_code == 200, f"inventory filter {value}: {r.text}"
    # Starting levels: a new project starts at exactly the levels the form marks, and is refused any other.
    for x in form["levels"]:
        body = {"name": f"Starts {x['value']}", "kind": "model", "usesAi": True, "residual": x["value"]}
        r = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
        assert (r.status_code == 201) == x["onCreate"], f"create at {x['value']}: {r.text}"


async def test_a_retried_intake_with_the_same_id_saves_one_assessment_and_one_audit_entry(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Retried intake")
    at = f"{PROJECTS}/{project['id']}/assessments"
    answers = {**LOWEST, "decides": "customers", "vendorModel": "yes"}
    body = {"id": f"ra_{secrets.token_hex(6)}", "answers": answers}
    first = await signin.public.post(at, json=body, headers=signin.admin)
    again = await signin.public.post(at, json=body, headers=signin.admin)
    assert (first.status_code, again.status_code) == (201, 200), (first.text, again.text)
    assert again.json()["data"] == first.json()["data"], again.text
    changed = await signin.public.post(
        at, json={**body, "answers": {**answers, "reach": "over_10000"}}, headers=signin.admin
    )
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "already_created"), changed.text
    saved = (await signin.public.get(at, headers=signin.admin)).json()["data"]
    assert saved["pagination"]["total"] == 1, saved
    audit = (await signin.public.get("/v1/audit?action=risk_project.assessed", headers=signin.admin)).json()["data"]
    assert audit["pagination"]["total"] == 1, audit
