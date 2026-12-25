"""Saved risk projects, by failure mode: a write served with the area off, with no sign-in or to an API key; a member
without risk.manage creating one; another team reading a team's project, and a second project with no subject;
a bad body accepted or answered 422, and a write accepted on a sample install; a taken name or subject reaching the
knowledge service; the knowledge service down or silent leaving a row or a base; a lost row leaving its base; a
repeated create making a second project or failing to repair; the agent's name copied onto the row; a slow, down or
refusing agents-service failing the hub or showing the subject removed. Knowledge and agents are faked at the HTTP
edge; the platform app, its store and its database are real."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from structlog.testing import capture_logs

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_platform.store.risk_projects import RiskProjects
from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import members, risk_projects, role_assignments
from ops_platform.store.tenancy import TenantDb
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, RUNTIME, SignInRig, seed_tx

PROJECTS = "/v1/risk/projects"
OWNERS = "/v1/risk/owner-options"


def _json(status: int, data: Any) -> httpx.Response:
    body = {"success": status < 400, **({"data": data} if status < 400 else {"error": data})}
    return httpx.Response(status, content=json.dumps(body).encode(), headers={"content-type": "application/json"})


@dataclass
class FakeKnowledge:
    """kb-service's base routes, as the person: create, read one, delete. `mode` makes it refuse connections
    (`down`), accept and never answer (`silent`), or refuse deletes (`no_delete`). A delete that removes a base retires
    its id, and a create under a retired id is refused 409 `id_retired` in every mode, as kb-service refuses it."""

    bases: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    retired: set[str] = field(default_factory=set[str])
    calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    mode: str = "up"
    # Holds each create until this many have arrived, so two creates both pass the platform's checks first.
    together: asyncio.Barrier | None = None
    # Set: the second create past the barrier waits on it, then times out without making anything.
    hold: asyncio.Event | None = None
    past: int = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.method == "POST" and self.together is not None:
            await self.together.wait()
            self.past += 1
            if self.hold is not None and self.past == 2:
                await self.hold.wait()
                raise httpx.ReadTimeout("no answer", request=request)
        assert request.headers["authorization"].startswith("Bearer "), "the person's own sign-in is forwarded"
        team = request.headers.get("x-team-id")
        if self.mode == "down":
            raise httpx.ConnectError("refused", request=request)
        kb_id = request.url.path.rsplit("/", 1)[-1]
        if request.method == "POST":
            body = json.loads(request.content)
            if body["id"] in self.retired:
                return _json(409, {"code": "id_retired", "message": f"The id {body['id']} belonged to a deleted base."})
            if self.mode == "silent":
                self.bases[body["id"]] = {"team": team, **body}
                raise httpx.ReadTimeout("no answer", request=request)
            if self.mode == "making":
                # Makes the base, then is still answering when the request is cancelled.
                self.bases[body["id"]] = {"team": team, **body}
                await asyncio.Event().wait()
            if any(b["name"].lower() == body["name"].lower() and b["team"] == team for b in self.bases.values()):
                return _json(409, {"code": "name_taken", "message": "A knowledge base with this name already exists."})
            if body["id"] in self.bases:
                return _json(409, {"code": "id_taken", "message": f"A knowledge base with id {body['id']} exists."})
            self.bases[body["id"]] = {"team": team, **body}
            return _json(201, {"id": body["id"], "name": body["name"]})
        if request.method == "GET":
            found = self.bases.get(kb_id)
            if found is None or found["team"] != team:
                return _json(404, {"code": "not_found", "message": "No knowledge base."})
            shown = {k: found.get(k) for k in ("name", "description", "owner")}
            return _json(200, {"id": kb_id, "protection": found.get("protection"), **shown})
        if request.method == "DELETE":
            if self.mode == "no_delete":
                return _json(403, {"code": "forbidden", "message": "Your role cannot delete knowledge bases."})
            if self.bases.pop(kb_id, None) is None:
                return _json(404, {"code": "not_found", "message": "No knowledge base."})
            self.retired.add(kb_id)
            return httpx.Response(204)
        raise AssertionError(request.method)

    def made(self) -> list[str]:
        return [p for m, p in self.calls if m == "POST"]


@dataclass
class FakeAgents:
    """agents-service's read of one agent or workflow, as the person: 404 outside the agent's team."""

    agents: dict[str, tuple[str, str]] = field(default_factory=dict[str, tuple[str, str]])
    calls: int = 0
    mode: str = "up"

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.mode == "slow":
            raise httpx.ReadTimeout("slow", request=request)
        if self.mode == "down":
            raise httpx.ConnectError("refused", request=request)
        if self.mode == "refuse":
            return _json(403, {"code": "forbidden", "message": "Your role cannot read agents."})
        listed = request.url.path.rsplit("/", 1)[-1]
        if listed in ("agents", "workflows"):
            # The list, as the person: their team's only, of the kind asked (agt_ or wf_ ids), filtered by name.
            prefix, search = ("agt_" if listed == "agents" else "wf_"), request.url.params.get("search", "").lower()
            rows = [
                {"id": i, "name": n, "teamId": t}
                for i, (n, t) in self.agents.items()
                if i.startswith(prefix) and t == request.headers.get("x-team-id") and search in n.lower()
            ]
            # agents-service's list shape: the rows and their paging, inside the envelope.
            return _json(200, {"data": rows, "pagination": {"page": 1, "hasNext": False}})
        found = self.agents.get(request.url.path.rsplit("/", 1)[-1])
        if found is None or found[1] != request.headers.get("x-team-id"):
            return _json(404, {"code": "not_found", "message": "No agent."})
        return _json(200, {"id": request.url.path.rsplit("/", 1)[-1], "name": found[0], "teamId": found[1]})


@dataclass
class Edge:
    kb: FakeKnowledge
    agents: FakeAgents


def _wire(signin: SignInRig, kb: FakeKnowledge, agents: FakeAgents) -> Edge:
    def client(audience: str, handler: Callable[[httpx.Request], Any]) -> ServiceClient:
        http = httpx.AsyncClient(base_url=f"http://{audience}", transport=httpx.MockTransport(handler))
        return ServiceClient(http, dev_service_signer(), "platform", audience)

    signin.app.state.risk_calls = PersonCalls.build(Settings(), kb=client("kb", kb), agents=client("agents", agents))
    return Edge(kb, agents)


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    return _wire(signin, FakeKnowledge(), FakeAgents())


async def _own_team(signin: SignInRig, email: str, role: str) -> dict[str, str]:
    await signin.person(email, role=role)
    r = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


def _body(name: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "kind": "vendor_feature", "usesAi": True, "residual": "medium", **more}


@pytest.fixture
def area_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPS_FLAGS", raising=False)
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def sample_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "sample")


async def test_a_write_with_the_area_off_is_not_found(area_off: None, signin: SignInRig) -> None:
    edge = _wire(signin, FakeKnowledge(), FakeAgents())
    off = await signin.public.post(PROJECTS, json=_body("Off"), headers=signin.admin)
    assert off.status_code == 404, off.text
    assert edge.kb.calls == []


async def test_a_write_is_refused_unsigned_by_key_or_without_risk_manage(edge: Edge, signin: SignInRig) -> None:
    unsigned = await signin.public.post(PROJECTS, json=_body("Unsigned"))
    assert unsigned.status_code == 401, unsigned.text
    for key in ({"Authorization": "Bearer ok_abc123.secret"}, {"X-Api-Key": "ok_abc123.secret"}):
        by_key = await signin.public.post(PROJECTS, json=_body("By key"), headers=key)
        assert (by_key.status_code, by_key.json()["error"]["code"]) == (401, "person_sign_in_required"), by_key.text
    member = await _own_team(signin, f"risk-member@{signin.zone}", "viewer")
    refused = await signin.public.post(PROJECTS, json=_body("Member"), headers=member)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    assert edge.kb.calls == []


async def test_another_team_cannot_reach_a_project_and_two_without_subject_are_saved(
    edge: Edge, signin: SignInRig
) -> None:
    first = await signin.public.post(PROJECTS, json=_body("Claims triage model"), headers=signin.admin)
    # No residual: the project is Not rated until it is assessed, and lists after every rated one.
    unrated = {k: v for k, v in _body("Payroll vendor").items() if k != "residual"}
    second = await signin.public.post(PROJECTS, json=unrated, headers=signin.admin)
    assert (first.status_code, second.status_code) == (201, 201), (first.text, second.text)
    assert second.json()["data"]["residual"] is None
    mine = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]
    assert [(p["name"], p["residual"]) for p in mine["projects"]] == [
        ("Claims triage model", "medium"),
        ("Payroll vendor", None),
    ], mine["projects"]
    hub = (await signin.public.get(f"{PROJECTS}/{second.json()['data']['id']}/hub", headers=signin.admin)).json()
    assert hub["data"]["stats"]["residual"] is None, hub
    # The owner shows by name, and once their account is gone from the workspace as a former member, never an id.
    owner = hub["data"]["project"]["owner"]
    assert owner and not owner.startswith("usr_"), hub
    # risk_projects is team-owned: on SQL Server the team policy hides the row from a transaction with no team, so the
    # update would change nothing there.
    async with TenantDb(signin.engine).team_tx(signin.tenant, signin.security_team) as c:
        await c.execute(
            sa.text("UPDATE risk_projects SET owner_user_id = 'usr_gone' WHERE id = :id"),
            {"id": second.json()["data"]["id"]},
        )
    gone = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert [p["owner"] for p in gone] == [owner, "Former member"], gone
    other = await _own_team(signin, f"risk-other@{signin.zone}", "admin")
    named = await signin.public.post(
        PROJECTS, json=_body("Sneaky"), headers={**other, "X-Team-Id": signin.security_team}
    )
    assert (named.status_code, named.json()["error"]["code"]) == (403, "team_forbidden"), named.text
    hub = await signin.public.get(f"{PROJECTS}/{first.json()['data']['id']}/hub", headers=other)
    assert hub.status_code == 404, hub.text
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=other)).json()["data"]
    assert (portfolio["source"], portfolio["projects"]) == ("stored", [])


@pytest.mark.parametrize(
    ("change", "field_name"),
    [
        ({"name": ""}, "name"),
        ({"name": "x" * 121}, "name"),
        ({"kind": "spreadsheet"}, "kind"),
        ({"colour": "red"}, "colour"),
        ({"residual": "extreme"}, "residual"),
        ({"subject": {"kind": "agent", "id": "agt_1"}}, "subject"),
        ({"kind": "agent"}, "subject"),
        ({"kind": "workflow", "subject": {"kind": "agent", "id": "agt_1"}}, "subject"),
        ({"kind": "agent", "subject": {"kind": "agent", "id": "agt_missing"}}, "subject"),
    ],
)
async def test_a_bad_body_is_refused_with_400_naming_the_field(
    edge: Edge, signin: SignInRig, change: dict[str, Any], field_name: str
) -> None:
    r = await signin.public.post(PROJECTS, json={**_body("Model card review"), **change}, headers=signin.admin)
    assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
    assert field_name in r.text, r.text
    assert edge.kb.calls == []


async def test_a_write_on_a_sample_install_is_refused_and_makes_no_base(sample_on: None, signin: SignInRig) -> None:
    edge = _wire(signin, FakeKnowledge(), FakeAgents())
    r = await signin.public.post(PROJECTS, json=_body("Sample write"), headers=signin.admin)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text
    assert edge.kb.calls == []
    decision = {"projectId": "rp_1", "assessmentId": "ra_1", "decision": "approved", "decider": f"ana@{signin.zone}"}
    d = await signin.public.post("/v1/risk/reviews/rr_1/decision", json=decision, headers=signin.admin)
    assert (d.status_code, d.json()["error"]["code"]) == (409, "sample_source"), d.text


async def test_a_taken_name_in_any_case_or_a_taken_subject_never_reaches_knowledge(
    edge: Edge, signin: SignInRig
) -> None:
    edge.agents.agents["agt_intake"] = ("Intake assistant", signin.security_team)
    built = {"kind": "agent", "subject": {"kind": "agent", "id": "agt_intake"}}
    assert (await signin.public.post(PROJECTS, json=_body("Vendor review", **built), headers=signin.admin)).is_success
    made = len(edge.kb.made())
    same_name = await signin.public.post(PROJECTS, json=_body("vendor REVIEW"), headers=signin.admin)
    same_subject = await signin.public.post(PROJECTS, json=_body("Second look", **built), headers=signin.admin)
    assert (same_name.status_code, same_subject.status_code) == (409, 409), (same_name.text, same_subject.text)
    assert "Intake assistant" in same_subject.json()["error"]["message"]
    name_err, subject_err = same_name.json()["error"], same_subject.json()["error"]
    assert (name_err["code"], name_err["details"]["field"]) == ("name_taken", "name"), name_err
    held = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"][0]["id"]
    assert (subject_err["code"], subject_err["details"]) == ("subject_taken", {"field": "subject", "projectId": held})
    assert len(edge.kb.made()) == made


async def test_the_picker_searches_the_teams_agents_and_marks_one_already_a_project(
    edge: Edge, signin: SignInRig
) -> None:
    edge.agents.agents |= {
        "agt_intake": ("Intake assistant", signin.security_team),
        "agt_claims": ("Claims helper", signin.security_team),
        "wf_refunds": ("Refund approvals", signin.security_team),
        "agt_theirs": ("Intake twin", signin.ops_team),
    }
    built = {"kind": "agent", "subject": {"kind": "agent", "id": "agt_intake"}}
    made = await signin.public.post(PROJECTS, json=_body("Intake review", **built), headers=signin.admin)
    assert made.status_code == 201, made.text
    every = await signin.public.get("/v1/risk/subject-options", headers=signin.admin)
    assert every.status_code == 200, every.text
    shown = {o["id"]: o["disabled"] for o in every.json()["data"]["data"]}
    assert shown == {
        "agent:agt_intake": "Already a project: Intake review",
        "agent:agt_claims": None,
        "workflow:wf_refunds": None,
    }, shown
    searched = await signin.public.get("/v1/risk/subject-options", params={"search": "intake"}, headers=signin.admin)
    assert [o["id"] for o in searched.json()["data"]["data"]] == ["agent:agt_intake"], searched.text
    edge.agents.mode = "down"
    down = await signin.public.get("/v1/risk/subject-options", headers=signin.admin)
    assert (down.status_code, down.json()["error"]["code"]) == (503, "agents_unavailable"), down.text


async def test_knowledge_down_or_silent_leaves_no_row_and_no_base(edge: Edge, signin: SignInRig) -> None:
    edge.kb.mode = "down"
    down = await signin.public.post(PROJECTS, json=_body("Down"), headers=signin.admin)
    assert (down.status_code, down.json()["error"]["code"]) == (503, "knowledge_unavailable"), down.text
    edge.kb.mode = "silent"
    silent = await signin.public.post(PROJECTS, json=_body("Silent", id="rp_silent1"), headers=signin.admin)
    assert (silent.status_code, silent.json()["error"]["code"]) == (503, "knowledge_unavailable"), silent.text
    assert ("DELETE", "/v1/knowledge-bases/kb_rp_silent1") in edge.kb.calls
    assert edge.kb.bases == {}
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]
    assert portfolio["projects"] == []
    # The dialog keeps the project id after a 503, but Knowledge never issues the id of a base it deleted again: the
    # retry with that id is told so, in words that do not blame the name, and saves nothing. A fresh id saves.
    edge.kb.mode = "up"
    retried = await signin.public.post(PROJECTS, json=_body("Silent", id="rp_silent1"), headers=signin.admin)
    assert (retried.status_code, retried.json()["error"]["code"]) == (409, "id_retired"), retried.text
    assert "already exists" not in retried.json()["error"]["message"], retried.text
    assert edge.kb.bases == {}
    assert (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"] == []
    fresh = await signin.public.post(PROJECTS, json=_body("Silent", id="rp_silent2"), headers=signin.admin)
    assert (fresh.status_code, fresh.json()["data"]["kbId"]) == (201, "kb_rp_silent2"), fresh.text
    assert list(edge.kb.bases) == ["kb_rp_silent2"]


async def test_a_lost_row_removes_its_base_and_a_failed_removal_is_logged(edge: Edge, signin: SignInRig) -> None:
    edge.agents.agents["agt_payroll"] = ("Payroll helper", signin.security_team)
    built = {"kind": "agent", "subject": {"kind": "agent", "id": "agt_payroll"}}
    edge.kb.together = asyncio.Barrier(2)
    pair = await asyncio.gather(
        signin.public.post(PROJECTS, json=_body("Payroll A", **built), headers=signin.admin),
        signin.public.post(PROJECTS, json=_body("Payroll B", **built), headers=signin.admin),
    )
    assert sorted(r.status_code for r in pair) == [201, 409], [r.text for r in pair]
    # The loser of the race is told which of its fields the winner took.
    assert next(r for r in pair if r.status_code == 409).json()["error"]["code"] == "subject_taken"
    assert len(edge.kb.bases) == 1
    edge.kb.mode, edge.kb.together = "no_delete", asyncio.Barrier(2)
    edge.agents.agents["agt_loans"] = ("Loan desk", signin.security_team)
    loans = {"kind": "agent", "subject": {"kind": "agent", "id": "agt_loans"}}
    with capture_logs() as logged:
        again = await asyncio.gather(
            signin.public.post(PROJECTS, json=_body("Loans A", id="rp_loans_a", **loans), headers=signin.admin),
            signin.public.post(PROJECTS, json=_body("Loans B", id="rp_loans_b", **loans), headers=signin.admin),
        )
    assert sorted(r.status_code for r in again) == [201, 409], [r.text for r in again]
    loser = next(r for r in again if r.status_code == 409)
    left = "kb_rp_loans_b" if loser is again[1] else "kb_rp_loans_a"
    assert left in edge.kb.bases
    assert any(e.get("kb_id") == left for e in logged), logged


async def test_a_repeated_create_returns_the_project_or_repairs_its_base(edge: Edge, signin: SignInRig) -> None:
    body = _body("Model inventory", id="rp_inventory")
    first = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    repeat = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert (first.status_code, repeat.status_code) == (201, 200), (first.text, repeat.text)
    assert repeat.json()["data"] == first.json()["data"]
    assert len(edge.kb.made()) == 1
    # The first reply was lost and the form was changed: the person is told the project exists, with its id to open.
    changed = await signin.public.post(PROJECTS, json={**body, "residual": "high"}, headers=signin.admin)
    err = changed.json()["error"]
    assert (changed.status_code, err["code"], err["details"]) == (409, "already_created", {"projectId": "rp_inventory"})
    assert "rp_inventory" not in err["message"], err
    # A base the process made before it stopped, with no row: the same id saves the row on that base.
    me = edge.kb.bases["kb_rp_inventory"]["owner"]

    # The base says whose documents it holds by the project's name, never its raw id, which Knowledge shows to people.
    assert edge.kb.bases["kb_rp_inventory"]["description"] == f"Documents of the AI Risk project {body['name']}."

    def made_by_create(project: str, name: str, *, team: str, owner: str = me) -> dict[str, Any]:
        mark = f"Documents of the AI Risk project {name}."
        return {"id": f"kb_{project}", "team": team, "name": f"Risk: {name}", "description": mark, "owner": owner}

    edge.kb.bases["kb_rp_orphan"] = made_by_create("rp_orphan", "Orphan", team=signin.security_team)
    repaired = await signin.public.post(PROJECTS, json=_body("Orphan", id="rp_orphan"), headers=signin.admin)
    assert repaired.status_code == 201, repaired.text
    assert repaired.json()["data"]["kbId"] == "kb_rp_orphan"
    # A base at the id that this create did not make is never adopted: another team's, one without the marker, or
    # one another person made.
    for project, name, base in (
        ("rp_theirs", "Theirs", made_by_create("rp_theirs", "Theirs", team=signin.ops_team)),
        ("rp_plain", "Plain", {**made_by_create("rp_plain", "Plain", team=signin.security_team), "description": ""}),
        ("rp_lent", "Lent", made_by_create("rp_lent", "Lent", team=signin.security_team, owner="usr_someone_else")),
    ):
        edge.kb.bases[f"kb_{project}"] = base
        refused = await signin.public.post(PROJECTS, json=_body(name, id=project), headers=signin.admin)
        assert refused.status_code == 409, (project, refused.text)
        assert edge.kb.bases[f"kb_{project}"] == base, "a base the create did not make is left as it was"
        # Another team's base clashes on the id alone: the dialog makes a new id, and the name is never blamed.
        if project == "rp_theirs":
            assert refused.json()["error"]["code"] == "id_taken", refused.text
            assert "Rename" not in refused.json()["error"]["message"], refused.text
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]
    assert {"rp_theirs", "rp_plain", "rp_lent"}.isdisjoint(p["id"] for p in portfolio["projects"]), portfolio


async def test_a_new_business_line_typed_by_a_team_admin_is_added_with_the_project_once(
    edge: Edge, signin: SignInRig
) -> None:
    # A team admin types a line the team does not have: it is added to the team's lines with the project.
    made = await signin.public.post(
        PROJECTS,
        json=_body("Suitability checker", id="rp_suitable", businessLine="Wealth advisory"),
        headers=signin.admin,
    )
    assert (made.status_code, made.json()["data"]["businessLine"]) == (201, "Wealth advisory"), made.text
    lines = (await signin.public.get("/v1/risk/business-lines", headers=signin.admin)).json()["data"]["data"]
    assert lines == ["Wealth advisory"], lines
    # The same line in another case is the team's line, not a second one.
    again = await signin.public.post(
        PROJECTS, json=_body("Suitability two", id="rp_suitable2", businessLine="wealth advisory"), headers=signin.admin
    )
    assert again.status_code == 201, again.text
    assert again.json()["data"]["businessLine"] == "Wealth advisory", again.text
    assert (await signin.public.get("/v1/risk/business-lines", headers=signin.admin)).json()["data"]["data"] == [
        "Wealth advisory"
    ]


async def test_a_repeated_create_with_a_differently_spaced_or_cased_line_answers_the_saved_project(
    edge: Edge, signin: SignInRig
) -> None:
    # The line is saved tidied (and in the team's spelling), so the repeat compares the tidied line, not the raw one.
    body = _body("Spacing check", id="rp_spacing", businessLine="wealth  advisory")
    first = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert (first.status_code, first.json()["data"]["businessLine"]) == (201, "wealth advisory"), first.text
    again = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert again.status_code == 200, again.text
    cased = _body("Case check", id="rp_casecheck", businessLine="WEALTH ADVISORY")
    assert (await signin.public.post(PROJECTS, json=cased, headers=signin.admin)).status_code == 201
    repeat = await signin.public.post(PROJECTS, json=cased, headers=signin.admin)
    assert repeat.status_code == 200, repeat.text


async def risk_reader(signin: SignInRig, email: str, *, team: str | None = None) -> dict[str, str]:
    """Headers of a person whose role grants risk.manage (the AI Risk permission) but not team.manage: in their
    own team, or as a viewer of `team` acting there."""
    role = await signin.public.post(
        "/v1/roles",
        json={"name": f"Risk reader {email}", "permissions": [{"area": "risk", "action": "manage", "scope": "all"}]},
        headers=signin.admin,
    )
    assert role.status_code == 201, role.text
    user = await signin.person(email, role="viewer")
    async with seed_tx(signin.engine, signin.tenant) as c:
        if team is None:
            team = (await c.execute(sa.select(members.c.team_id).where(members.c.user_id == user))).scalar_one()
        else:
            at = now_iso()
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=signin.tenant, team_id=team, user_id=user, email=email,
                    role="viewer", status="active", created_at=at, updated_at=at,
                )
            )  # fmt: skip
            await mirror_membership(
                c, tenant_id=signin.tenant, team_id=team, user_id=user, member_role="viewer",
                security_team=signin.security_team, granted_by="test", at=at,
            )  # fmt: skip
        await c.execute(
            role_assignments.insert().values(
                id=f"ras_{user[-12:]}", tenant_id=signin.tenant, subject_kind="person", subject_id=user,
                role_id=role.json()["data"]["id"], team_id=team, granted_by="test", reason="test",
                source="grant", created_at="2026-12-13T00:00:00Z",
            )
        )  # fmt: skip
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    return {"Authorization": f"Bearer {signed.json()['data']['token']}", "X-Team-Id": str(team)}


async def test_only_a_team_admin_adds_a_business_line_here_or_with_a_project(edge: Edge, signin: SignInRig) -> None:
    reader = await risk_reader(signin, f"line-reader@{signin.zone}")
    assert (await signin.public.get("/v1/risk/business-lines", headers=reader)).status_code == 200
    added = await signin.public.post("/v1/risk/business-lines", json={"name": "Treasury"}, headers=reader)
    assert (added.status_code, added.json()["error"]["code"]) == (403, "admin_required"), added.text
    refused = await signin.public.post(PROJECTS, json=_body("Reader project", businessLine="Treasury"), headers=reader)
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, "validation_failed"), refused.text
    assert refused.json()["error"]["details"]["field"] == "businessLine", refused.text
    assert edge.kb.calls == []
    assert (await signin.public.get("/v1/risk/business-lines", headers=reader)).json()["data"]["data"] == []


async def test_a_new_line_past_the_teams_limit_refuses_the_create_before_anything_is_saved(
    edge: Edge, signin: SignInRig
) -> None:
    full = [f"Line {i}" for i in range(50)]
    put = await signin.public.put("/v1/policies/riskBusinessLines", json={"value": full}, headers=signin.admin)
    assert put.is_success, put.text
    r = await signin.public.post(PROJECTS, json=_body("Over the limit", businessLine="Line 51"), headers=signin.admin)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "too_many_lines"), r.text
    rows = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert "Over the limit" not in [p["name"] for p in rows]
    assert edge.kb.calls == []


async def _names(signin: SignInRig) -> list[str]:
    rows = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    return [p["name"] for p in rows]


async def test_a_team_admin_deletes_a_project_with_its_base_and_an_audit_entry(edge: Edge, signin: SignInRig) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Delete me"), headers=signin.admin)).json()["data"]
    gone = await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=signin.admin)
    assert gone.status_code == 204, gone.text
    assert made["kbId"] not in edge.kb.bases and "Delete me" not in await _names(signin)
    audit = (await signin.public.get("/v1/audit?action=risk_project.deleted", headers=signin.admin)).json()["data"]
    assert audit["pagination"]["total"] == 1, audit
    added = (await signin.public.get("/v1/audit?action=risk_project.created", headers=signin.admin)).json()["data"]
    assert [e["summary"] for e in added["data"] + audit["data"]] == [
        "Added the risk project Delete me",
        "Deleted the risk project Delete me",
    ], (added, audit)
    again = await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=signin.admin)
    assert again.status_code == 404, again.text


async def test_a_project_deleted_as_the_runtime_user_takes_its_assessments_with_it(
    edge: Edge, signin: SignInRig
) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Runtime delete"), headers=signin.admin)).json()["data"]
    answers = {
        "decides": "internal",
        "personalData": "no",
        "actsOnOutput": "advice",
        "vendorModel": "no",
        "reach": "under_100",
    }
    submitted = await signin.public.post(
        f"{PROJECTS}/{made['id']}/assessments", json={"answers": answers}, headers=signin.admin
    )
    assert submitted.status_code == 201, submitted.text
    count = sa.text("SELECT count(*) FROM risk_assessments WHERE project_id = :p")
    db = TenantDb(signin.engine)
    async with db.team_tx(signin.tenant, signin.security_team) as c:
        assert (await c.execute(count, {"p": made["id"]})).scalar_one() == 1
    # The runtime user holds no DELETE on risk_assessments, so only the cascade can remove them. The rig's app connects
    # as the SQL Server administrator, which would pass either way; here the delete runs as the runtime user itself
    # (PostgreSQL's tenant role is what a store transaction already is).
    async with db.team_tx(signin.tenant, signin.security_team) as c:
        mssql = c.dialect.name == "mssql"
        if mssql:
            await c.execute(sa.text(f"EXECUTE AS USER = N'{RUNTIME}'"))
        try:
            deleted = await c.execute(sa.text("DELETE FROM risk_projects WHERE id = :p"), {"p": made["id"]})
        finally:
            if mssql:
                await c.execute(sa.text("REVERT"))
    assert deleted.rowcount == 1
    async with db.team_tx(signin.tenant, signin.security_team) as c:
        assert (await c.execute(count, {"p": made["id"]})).scalar_one() == 0


async def test_a_person_who_is_not_a_team_admin_cannot_delete_a_project(edge: Edge, signin: SignInRig) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Kept project"), headers=signin.admin)).json()["data"]
    reader = await risk_reader(signin, f"delete-reader@{signin.zone}")
    # The reader's own team holds no project; the admin's is in another team, so it is refused, not found.
    refused = await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=reader)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    assert made["kbId"] in edge.kb.bases and "Kept project" in await _names(signin)


async def test_a_risk_user_in_the_same_team_who_is_not_its_admin_cannot_delete_its_project(
    edge: Edge, signin: SignInRig
) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Same team kept"), headers=signin.admin)).json()["data"]
    reader = await risk_reader(signin, f"same-team-reader@{signin.zone}", team=edge.kb.bases[made["kbId"]]["team"])
    seen = await signin.public.get("/v1/risk/portfolio", headers=reader)
    assert "Same team kept" in [p["name"] for p in seen.json()["data"]["projects"]], seen.text
    refused = await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=reader)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    assert made["kbId"] in edge.kb.bases and "Same team kept" in await _names(signin)


async def test_a_delete_when_knowledge_is_down_keeps_the_project_and_a_retry_finishes_it(
    edge: Edge, signin: SignInRig
) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Retry delete"), headers=signin.admin)).json()["data"]
    edge.kb.mode = "down"
    down = await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=signin.admin)
    assert (down.status_code, down.json()["error"]["code"]) == (503, "knowledge_unavailable"), down.text
    assert "Retry delete" in await _names(signin)
    edge.kb.mode = "up"
    assert (await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=signin.admin)).status_code == 204
    assert "Retry delete" not in await _names(signin)


async def test_a_project_whose_base_was_already_deleted_is_still_deleted(edge: Edge, signin: SignInRig) -> None:
    made = (await signin.public.post(PROJECTS, json=_body("Base gone"), headers=signin.admin)).json()["data"]
    edge.kb.bases.pop(made["kbId"])
    assert (await signin.public.delete(f"{PROJECTS}/{made['id']}", headers=signin.admin)).status_code == 204
    assert "Base gone" not in await _names(signin)


async def test_a_saved_create_repeats_after_its_line_is_removed_and_an_id_clash_is_not_a_name_clash(
    edge: Edge, signin: SignInRig
) -> None:
    lines = await signin.public.put(
        "/v1/policies/riskBusinessLines", json={"value": ["Retail lending"]}, headers=signin.admin
    )
    assert lines.is_success, lines.text
    admin = signin.admin
    body = _body("Branch chatbot", id="rp_branch", businessLine="Retail lending")
    first = await signin.public.post(PROJECTS, json=body, headers=admin)
    assert first.status_code == 201, first.text
    cleared = await signin.public.put("/v1/policies/riskBusinessLines", json={"value": []}, headers=admin)
    assert cleared.is_success, cleared.text
    # The first reply was lost; the line has gone since, and the repeat still answers with the saved project.
    repeat = await signin.public.post(PROJECTS, json=body, headers=admin)
    assert (repeat.status_code, repeat.json()["data"]["id"]) == (200, "rp_branch"), repeat.text
    # Another team's row already holds the id: the database refuses the row on its key, and the answer says the id
    # is in use, not that the name is.
    at = now_iso()
    async with TenantDb(signin.engine).team_tx(signin.tenant, signin.ops_team) as c:
        await c.execute(
            risk_projects.insert().values(
                tenant_id=signin.tenant, id="rp_twin", team_id=signin.ops_team, name="Twin", name_key="twin",
                owner_user_id="usr_x", uses_ai=True, status="scoping", kb_id="kb_elsewhere", revision=0,
                created_by="usr_x", created_at=at, updated_at=at,
            )
        )  # fmt: skip
    twin = await signin.public.post(PROJECTS, json=_body("Twin", id="rp_twin"), headers=admin)
    assert (twin.status_code, twin.json()["error"]["code"]) == (409, "id_taken"), twin.text
    assert "kb_rp_twin" not in edge.kb.bases, "the base made for the refused row is removed"


async def test_a_create_cancelled_after_its_base_is_made_removes_the_base(
    edge: Edge, signin: SignInRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The client goes away (or the server stops the request) while the row is being saved: the base made for it is
    # removed, so the name is free for the next create.
    saving = asyncio.Event()

    async def stuck(*_args: Any, **_kwargs: Any) -> None:
        saving.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(RiskProjects, "insert", stuck)
    request = asyncio.create_task(
        signin.public.post(PROJECTS, json=_body("Cancelled model", id="rp_cancelled"), headers=signin.admin)
    )
    await asyncio.wait_for(saving.wait(), timeout=10)
    assert "kb_rp_cancelled" in edge.kb.bases
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    for _ in range(50):
        if "kb_rp_cancelled" not in edge.kb.bases:
            break
        await asyncio.sleep(0.02)
    assert ("DELETE", "/v1/knowledge-bases/kb_rp_cancelled") in edge.kb.calls
    assert "kb_rp_cancelled" not in edge.kb.bases


async def _cancel_once_made(kb: FakeKnowledge, kb_id: str, send: Any) -> None:
    """Starts `send`, cancels it once Knowledge holds `kb_id` while still answering, then waits for the delete."""
    request = asyncio.create_task(send)
    for _ in range(500):
        if kb_id in kb.bases:
            break
        await asyncio.sleep(0.01)
    assert kb_id in kb.bases, "Knowledge made the base before the cancel"
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    for _ in range(50):
        if kb_id not in kb.bases:
            break
        await asyncio.sleep(0.02)


async def test_a_create_cancelled_while_knowledge_makes_the_base_removes_it(edge: Edge, signin: SignInRig) -> None:
    edge.kb.mode = "making"
    send = signin.public.post(PROJECTS, json=_body("Half made", id="rp_half_made"), headers=signin.admin)
    await _cancel_once_made(edge.kb, "kb_rp_half_made", send)
    edge.kb.mode = "up"
    assert ("DELETE", "/v1/knowledge-bases/kb_rp_half_made") in edge.kb.calls
    assert "kb_rp_half_made" not in edge.kb.bases


async def test_two_overlapping_creates_of_one_id_never_delete_the_saved_projects_base(
    edge: Edge, signin: SignInRig
) -> None:
    async def overlap(first: dict[str, Any], second: dict[str, Any]) -> list[httpx.Response]:
        edge.kb.together, edge.kb.past = asyncio.Barrier(2), 0
        return list(
            await asyncio.gather(
                signin.public.post(PROJECTS, json=first, headers=signin.admin),
                signin.public.post(PROJECTS, json=second, headers=signin.admin),
            )
        )

    same = _body("Fraud model", id="rp_fraud")
    pair = await overlap(same, same)
    assert sorted(r.status_code for r in pair) == [200, 201], [r.text for r in pair]
    assert pair[0].json()["data"] == pair[1].json()["data"]
    other = _body("Credit model", id="rp_credit")
    pair = await overlap(other, {**other, "residual": "high"})
    assert sorted(r.status_code for r in pair) == [201, 409], [r.text for r in pair]
    # The loser's base call times out while the winner saves its row.
    edge.kb.together, edge.kb.past, edge.kb.hold = asyncio.Barrier(2), 0, asyncio.Event()
    late = _body("Late model", id="rp_late")
    tasks = [asyncio.create_task(signin.public.post(PROJECTS, json=late, headers=signin.admin)) for _ in range(2)]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    edge.kb.hold.set()
    answers = sorted(r.status_code for r in await asyncio.gather(*tasks))
    assert answers == [200, 201], [t.result().text for t in tasks]
    assert [p for m, p in edge.kb.calls if m == "DELETE"] == []
    assert {"kb_rp_fraud", "kb_rp_credit", "kb_rp_late"} <= set(edge.kb.bases), edge.kb.bases
    portfolio = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]
    assert {p["id"] for p in portfolio["projects"]} == {"rp_fraud", "rp_credit", "rp_late"}, portfolio


async def test_the_hub_shows_the_agents_current_name_or_removed(edge: Edge, signin: SignInRig) -> None:
    edge.agents.agents["agt_claims"] = ("Claims assistant", signin.security_team)
    made = await signin.public.post(
        PROJECTS,
        json=_body("Claims", kind="agent", subject={"kind": "agent", "id": "agt_claims"}),
        headers=signin.admin,
    )
    hub = f"{PROJECTS}/{made.json()['data']['id']}/hub"
    edge.agents.agents["agt_claims"] = ("Claims assistant v2", signin.security_team)
    renamed = (await signin.public.get(hub, headers=signin.admin)).json()["data"]
    assert renamed["subject"] == {"kind": "agent", "id": "agt_claims", "name": "Claims assistant v2", "removed": False}
    assert (renamed["kbId"], renamed["project"]["kind"]) == (made.json()["data"]["kbId"], "agent")
    del edge.agents.agents["agt_claims"]
    gone = (await signin.public.get(hub, headers=signin.admin)).json()["data"]
    assert gone["subject"] == {"kind": "agent", "id": "agt_claims", "name": None, "removed": True}


@pytest.mark.parametrize("mode", ["slow", "down", "refuse"])
async def test_a_slow_down_or_refusing_agents_service_opens_the_hub_without_a_name(
    edge: Edge, signin: SignInRig, mode: str
) -> None:
    edge.agents.agents["agt_mail"] = ("Mail sorter", signin.security_team)
    made = await signin.public.post(
        PROJECTS,
        json=_body("Mail", kind="agent", subject={"kind": "agent", "id": "agt_mail"}),
        headers=signin.admin,
    )
    edge.agents.mode, edge.agents.calls = mode, 0
    r = await signin.public.get(f"{PROJECTS}/{made.json()['data']['id']}/hub", headers=signin.admin)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["subject"] == {"kind": "agent", "id": "agt_mail", "name": None, "removed": False}
    assert edge.agents.calls == 1


async def _teammate(signin: SignInRig, email: str) -> str:
    """A person added to the rig admin's teams as a viewer: someone a project can be given to."""
    user, now = await signin.person(email), now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        for team in (signin.security_team, signin.ops_team):
            await c.execute(
                members.insert().values(
                    id=new_id("mem"), tenant_id=signin.tenant, team_id=team, user_id=user, email=email,
                    role="viewer", status="active", created_at=now, updated_at=now,
                )
            )  # fmt: skip
    return user


async def test_the_creator_picks_a_teammate_as_owner_from_options_that_carry_user_ids(
    edge: Edge, signin: SignInRig
) -> None:
    mate = await _teammate(signin, f"risk-owner@{signin.zone}")
    options = await signin.public.get(OWNERS, params={"search": "risk-owner"}, headers=signin.admin)
    assert options.status_code == 200, options.text
    assert [o["id"] for o in options.json()["data"]["data"]] == [mate], options.text
    # A stored owner is labelled by `ids`, so the picker shows a name for a saved id.
    named = await signin.public.get(OWNERS, params={"ids": [mate]}, headers=signin.admin)
    assert [o["label"] for o in named.json()["data"]["data"]] == [f"risk-owner@{signin.zone}"], named.text
    member = await _own_team(signin, f"risk-owner-viewer@{signin.zone}", "viewer")
    refused = await signin.public.get(OWNERS, headers=member)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    made = await signin.public.post(PROJECTS, json=_body("Owned by a teammate", ownerUserId=mate), headers=signin.admin)
    assert (made.status_code, made.json()["data"]["ownerUserId"]) == (201, mate), made.text
    assert edge.kb.bases[made.json()["data"]["kbId"]]["owner"] == mate
    mine = await signin.public.post(PROJECTS, json=_body("Owned by the creator"), headers=signin.admin)
    assert mine.status_code == 201, mine.text
    me = (await signin.public.get("/v1/me", headers=signin.admin)).json()["data"]["user"]["id"]
    assert mine.json()["data"]["ownerUserId"] == me, mine.text


async def test_an_owner_outside_the_team_is_refused_before_a_line_or_base_is_made(
    edge: Edge, signin: SignInRig
) -> None:
    stranger = await signin.person(f"risk-stranger@{signin.zone}")
    r = await signin.public.post(
        PROJECTS,
        json=_body("Stranger owned", ownerUserId=stranger, businessLine="Card lending"),
        headers=signin.admin,
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
    assert r.json()["error"]["details"]["field"] == "ownerUserId", r.text
    assert edge.kb.calls == []
    assert (await signin.public.get("/v1/risk/business-lines", headers=signin.admin)).json()["data"]["data"] == []
    rows = (await signin.public.get("/v1/risk/portfolio", headers=signin.admin)).json()["data"]["projects"]
    assert "Stranger owned" not in [p["name"] for p in rows]


async def test_a_repeat_with_another_owner_is_refused_and_the_same_owner_answers_the_saved_project(
    edge: Edge, signin: SignInRig
) -> None:
    mate = await _teammate(signin, f"risk-repeat-owner@{signin.zone}")
    body = _body("Repeat owner", id="rp_repeat_owner", ownerUserId=mate)
    assert (await signin.public.post(PROJECTS, json=body, headers=signin.admin)).status_code == 201
    same = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert (same.status_code, same.json()["data"]["ownerUserId"]) == (200, mate), same.text
    other = await signin.public.post(PROJECTS, json={**body, "ownerUserId": None}, headers=signin.admin)
    assert (other.status_code, other.json()["error"]["code"]) == (409, "already_created"), other.text


async def test_a_new_projects_base_is_open_to_its_team_and_contributors_are_not_accepted(
    edge: Edge, signin: SignInRig
) -> None:
    made = await signin.public.post(PROJECTS, json=_body("Vendor review"), headers=signin.admin)
    assert made.status_code == 201, made.text
    base = edge.kb.bases[made.json()["data"]["kbId"]]
    # A base made with no people list is open to its team, so no list and the whole team read the same.
    access: dict[str, Any] = base.get("access") or {}
    members: dict[str, Any] = access.get("members") or {}
    mode = members.get("mode", "all")
    mate = await _teammate(signin, f"risk-helper@{signin.zone}")
    asked = _body("Claims triage", contributors=[{"userId": mate, "level": "viewer"}])
    refused = await signin.public.post(PROJECTS, json=asked, headers=signin.admin)
    assert (mode, refused.status_code, len(edge.kb.bases)) == ("all", 400, 1), (base, refused.text)
