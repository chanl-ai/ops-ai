"""A risk project's evidence file (GET /v1/risk/projects/{id}/evidence), by failure mode: the file missing the
project's own audit entries or holding another project's; a download that leaves no audit entry; another team's
project answered; the area off answered; a risk user without audit view given entries the Audit page hides from them;
a project with more entries than one export holds loaded whole; a sample install handing out fictional evidence.
Knowledge and agents are faked at the HTTP edge; the platform app, its store and its database are real."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, SignInRig
from .test_risk_assessment import LOWEST
from .test_risk_projects import (
    PROJECTS,
    Edge,
    FakeAgents,
    FakeKnowledge,
    risk_reader,
    sample_on,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)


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


async def _project(signin: SignInRig, name: str) -> dict[str, Any]:
    body = {"name": name, "kind": "model", "usesAi": True}
    r = await signin.public.post(PROJECTS, json=body, headers=signin.admin)
    assert r.status_code == 201, r.text
    return r.json()["data"]


async def _submit(signin: SignInRig, project_id: str, answers: dict[str, str]) -> Any:
    return await signin.public.post(
        f"{PROJECTS}/{project_id}/assessments", json={"answers": answers}, headers=signin.admin
    )


def _evidence(project_id: str) -> str:
    return f"{PROJECTS}/{project_id}/evidence"


async def _download(signin: SignInRig, project_id: str, headers: Any = None) -> Any:
    return await signin.public.get(_evidence(project_id), headers=headers or signin.admin)


async def test_the_file_holds_the_project_its_assessment_and_only_its_own_audit_entries(
    edge: Edge, signin: SignInRig
) -> None:
    project = await _project(signin, "Claims triage evidence")
    other = await _project(signin, "Unrelated chatbot")
    assert (await _submit(signin, project["id"], LOWEST)).status_code == 201
    assert (await _submit(signin, other["id"], LOWEST)).status_code == 201
    level = {"riskLevel": "high", "reason": "Second line review asked for it."}
    r = await signin.public.put(f"{PROJECTS}/{project['id']}/risk-level", json=level, headers=signin.admin)
    assert r.status_code == 200, r.text

    r = await _download(signin, project["id"])

    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json"), r.headers
    assert "attachment" in r.headers["content-disposition"], r.headers
    assert project["id"] in r.headers["content-disposition"], r.headers
    body = r.json()
    assert body["project"]["project"]["id"] == project["id"], body["project"]
    assert "documentGroups" in body["project"], body["project"]
    assert body["assessment"]["riskLevel"] is not None, body["assessment"]
    actions = sorted(e["action"] for e in body["auditEntries"])
    assert actions == ["risk_project.assessed", "risk_project.created", "risk_project.risk_level_set"], actions
    assert {e["targetId"] for e in body["auditEntries"]} == {project["id"]}, body["auditEntries"]


async def test_each_download_writes_its_own_audit_entry(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Audited download")
    assert (await _download(signin, project["id"])).status_code == 200
    audit = await signin.public.get("/v1/audit?action=risk_project.evidence_exported", headers=signin.admin)
    entries = audit.json()["data"]["data"]
    assert [e["targetId"] for e in entries] == [project["id"]], entries
    second = (await _download(signin, project["id"])).json()
    # The file never holds the entry its own download writes, so two downloads of an unchanged project match.
    assert "risk_project.evidence_exported" in json.dumps(second["auditEntries"]), second["auditEntries"]
    assert sum(e["action"] == "risk_project.evidence_exported" for e in second["auditEntries"]) == 1


async def test_another_teams_project_is_not_found(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Not theirs")
    email = f"evidence-other@{signin.zone}"
    await signin.person(email, role="admin")
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    other = {"Authorization": f"Bearer {signed.json()['data']['token']}"}
    r = await _download(signin, project["id"], headers=other)
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), r.text


async def test_a_risk_user_without_audit_view_is_refused(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Reader cannot export")
    team = edge.kb.bases[project["kbId"]]["team"]
    reader = await risk_reader(signin, f"evidence-reader@{signin.zone}", team=team)
    assert (await signin.public.get(f"{PROJECTS}/{project['id']}/hub", headers=reader)).status_code == 200
    r = await _download(signin, project["id"], headers=reader)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required"), r.text


async def test_more_entries_than_one_export_holds_is_refused_with_422(
    edge: Edge, signin: SignInRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await _project(signin, "Busy project")
    assert (await _submit(signin, project["id"], LOWEST)).status_code == 201
    monkeypatch.setattr("ops_platform.audit_log.EXPORT_LIMIT", 1)
    r = await _download(signin, project["id"])
    assert (r.status_code, r.json()["error"]["code"]) == (422, "export_too_large"), r.text


async def test_with_the_area_off_the_route_is_not_found(signin: SignInRig) -> None:
    r = await _download(signin, "rp_any")
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), r.text


@pytest.mark.usefixtures("sample_on")
async def test_a_sample_install_refuses_with_409(signin: SignInRig) -> None:
    r = await _download(signin, "rp_sample_any")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text
