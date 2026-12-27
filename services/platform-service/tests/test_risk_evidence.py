"""A risk project's evidence file (GET /v1/risk/projects/{id}/evidence), by failure mode: the file missing the
project's own audit entries or holding another project's; a download that leaves no audit entry; another team's
project answered; the area off answered; a risk user without audit view given entries the Audit page hides from them;
a project with more entries than one export holds loaded whole; a sample install handing out fictional evidence.
Knowledge and agents are faked at the HTTP edge; the platform app, its store and its database are real."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_identity import ServiceClient, dev_service_signer
from ops_platform.as_person import PersonCalls
from ops_platform.store.audit import record
from ops_platform.store.roles import mirror_membership
from ops_platform.store.tables import members, role_assignments
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.settings import Settings

from .conftest import DEMO_PASSWORD, SignInRig, seed_tx
from .test_risk_assessment import LOWEST
from .test_risk_projects import (
    PROJECTS,
    Edge,
    FakeAgents,
    FakeKnowledge,
    risk_reader,
    sample_on,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)


@dataclass
class DocumentsKnowledge(FakeKnowledge):
    """FakeKnowledge plus a base's document list, which answers as the person: `refused` holds the sign-ins Knowledge
    refuses 403 (no knowledge view), and `seen` the sign-in each list request carried."""

    documents: dict[str, list[dict[str, Any]]] = field(default_factory=dict[str, list[dict[str, Any]]])
    refused: set[str] = field(default_factory=set[str])
    seen: list[str] = field(default_factory=list[str])

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.rstrip("/").split("/")
        if request.method != "GET" or parts[-1] != "documents":
            return await super().__call__(request)
        self.calls.append((request.method, request.url.path))
        if self.mode == "down":
            raise httpx.ConnectError("refused", request=request)
        auth = request.headers.get("authorization", "")
        self.seen.append(auth)
        if auth in self.refused:
            return _answer(403, {"code": "forbidden", "message": "Your role cannot read this knowledge base."})
        kb_id = parts[-2]
        if kb_id not in self.bases:
            return _answer(404, {"code": "not_found", "message": "No knowledge base."})
        rows = self.documents.get(kb_id, [])
        page = {"page": 1, "pageSize": len(rows) or 1, "total": len(rows), "totalPages": 1}
        return _answer(200, {"data": rows, "pagination": {**page, "hasNext": False, "hasPrev": False}})


def _answer(status: int, data: Any) -> httpx.Response:
    body = {"success": status < 400, **({"data": data} if status < 400 else {"error": data})}
    return httpx.Response(status, content=json.dumps(body).encode(), headers={"content-type": "application/json"})


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Set before `signin` builds the app, which reads its settings once.
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    kb, agents = DocumentsKnowledge(), FakeAgents()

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
    assert f'filename="{project["id"]}-evidence-' in r.headers["content-disposition"], r.headers
    # Wrapped as every other route is, so a client that reads `data` saves the file and not an empty one.
    assert r.json()["success"] is True and set(r.json()) == {"success", "data"}, list(r.json())
    body = r.json()["data"]
    assert body["generatedAt"] and body["requestedBy"], body
    assert body["counts"]["auditEntries"] == len(body["auditEntries"]), body["counts"]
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
    second = (await _download(signin, project["id"])).json()["data"]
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
    # This route takes no dates, so the refusal points at the Audit log, which does.
    assert "Audit log" in r.json()["error"]["message"], r.text
    assert await _downloads(signin) == 0


async def test_with_the_area_off_the_route_is_not_found(signin: SignInRig) -> None:
    r = await _download(signin, "rp_any")
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), r.text


@pytest.mark.usefixtures("sample_on")
async def test_a_sample_install_refuses_with_409(signin: SignInRig) -> None:
    r = await _download(signin, "rp_sample_any")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "sample_source"), r.text


def _docs(edge: Edge) -> DocumentsKnowledge:
    assert isinstance(edge.kb, DocumentsKnowledge)
    return edge.kb


async def _downloads(signin: SignInRig) -> int:
    """How many evidence downloads the audit log holds for the admin's team."""
    r = await signin.public.get("/v1/audit?action=risk_project.evidence_exported", headers=signin.admin)
    assert r.status_code == 200, r.text
    return len(r.json()["data"]["data"])


async def _entry(signin: SignInRig, team: str | None, kind: str, target: str, action: str) -> None:
    async with seed_tx(signin.engine, signin.tenant) as c:
        await record(
            c, tenant_id=signin.tenant, team_id=team, actor="usr_seed", action=action, target_kind=kind,
            target_id=target, request_id=new_id("req"), detail={},
        )  # fmt: skip


async def _holder(signin: SignInRig, email: str, team: str, permissions: list[dict[str, str]]) -> dict[str, str]:
    """Headers of a viewer of `team` who also holds a role of exactly `permissions` there."""
    role = await signin.public.post(
        "/v1/roles", json={"name": f"Only {email}", "permissions": permissions}, headers=signin.admin
    )
    assert role.status_code == 201, role.text
    user = await signin.person(email, role="viewer")
    at = now_iso()
    async with seed_tx(signin.engine, signin.tenant) as c:
        await c.execute(
            members.insert().values(
                id=new_id("mem"), tenant_id=signin.tenant, team_id=team, user_id=user, email=email, role="viewer",
                status="active", created_at=at, updated_at=at,
            )
        )  # fmt: skip
        await mirror_membership(
            c, tenant_id=signin.tenant, team_id=team, user_id=user, member_role="viewer",
            security_team=signin.security_team, granted_by="test", at=at,
        )  # fmt: skip
        await c.execute(
            role_assignments.insert().values(
                id=new_id("ras"), tenant_id=signin.tenant, subject_kind="person", subject_id=user,
                role_id=role.json()["data"]["id"], team_id=team, granted_by="test", reason="test", source="grant",
                created_at=at,
            )
        )  # fmt: skip
        assert (await c.execute(sa.select(members.c.id).where(members.c.user_id == user))).first() is not None
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    assert signed.status_code == 200, signed.text
    return {"Authorization": f"Bearer {signed.json()['data']['token']}", "X-Team-Id": team}


async def test_an_account_admin_gets_only_this_teams_entries_about_this_project(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Scoped entries")
    other = await _project(signin, "Same team, other project")
    team = edge.kb.bases[project["kbId"]]["team"]
    elsewhere = signin.ops_team if signin.ops_team != team else signin.security_team
    pid = project["id"]
    await _entry(signin, team, "member", pid, "member.role")  # another kind that shares the id
    await _entry(signin, None, "risk_project", pid, "risk_project.assessed")  # the account's, no team
    await _entry(signin, elsewhere, "risk_project", pid, "risk_project.assessed")  # another team's
    await _entry(signin, team, "risk_project", other["id"], "risk_project.assessed")  # another project's

    # The rig's admin reads audit in every team, so the Audit page would show the account's entries too.
    r = await _download(signin, pid)

    assert r.status_code == 200, r.text
    entries = r.json()["data"]["auditEntries"]
    assert [(e["action"], e["targetKind"], e["targetId"], e["teamId"]) for e in entries] == [
        ("risk_project.created", "risk_project", pid, team)
    ], entries


async def test_documents_are_listed_as_the_caller_sees_them_in_knowledge(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "With documents")
    kb = _docs(edge)
    kb.documents[project["kbId"]] = [
        {"id": "itm_1", "title": "Model card.pdf", "sourceName": "Documents", "docType": "pdf"},
        {"id": "itm_2", "title": "Validation report.docx", "sourceName": "Documents", "docType": "word"},
    ]
    r = await _download(signin, project["id"])
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert [d["id"] for d in body["documents"]] == ["itm_1", "itm_2"], body["documents"]
    assert body["counts"]["documents"] == 2 and body["documentsNotice"] is None, body
    # Knowledge was asked as the person, so it decides what they may open.
    assert kb.seen and kb.seen[-1] == signin.admin["Authorization"], kb.seen


async def test_a_caller_knowledge_refuses_gets_no_documents_and_a_notice(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Knowledge refuses")
    kb = _docs(edge)
    kb.documents[project["kbId"]] = [{"id": "itm_1", "title": "Secret.pdf", "sourceName": "Documents"}]
    kb.refused.add(signin.admin["Authorization"])
    r = await _download(signin, project["id"])
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["documents"] is None and "Knowledge" in body["documentsNotice"], body
    assert "Secret.pdf" not in r.text


async def test_a_base_deleted_in_knowledge_gives_no_documents_and_says_so(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Base gone")
    del edge.kb.bases[project["kbId"]]
    r = await _download(signin, project["id"])
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["documents"] is None and "deleted in Knowledge" in body["documentsNotice"], body


async def test_knowledge_down_gives_503_with_no_file_and_no_entry(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Knowledge down")
    edge.kb.mode = "down"
    r = await _download(signin, project["id"])
    assert (r.status_code, r.json()["error"]["code"]) == (503, "knowledge_unavailable"), r.text
    assert await _downloads(signin) == 0


async def test_audit_view_without_the_risk_area_is_refused(edge: Edge, signin: SignInRig) -> None:
    project = await _project(signin, "Auditor only")
    team = edge.kb.bases[project["kbId"]]["team"]
    auditor = await _holder(
        signin, f"evidence-auditor@{signin.zone}", team, [{"area": "audit", "action": "view", "scope": "all"}]
    )
    assert (await signin.public.get("/v1/audit", headers=auditor)).status_code == 200
    r = await _download(signin, project["id"], headers=auditor)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "admin_required"), r.text
