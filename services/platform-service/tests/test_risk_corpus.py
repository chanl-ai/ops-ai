"""The AI Risk team corpus and the Ask, by failure mode: a citation that does not name its base; a corpus that is unset,
deleted or unreadable read, cited or failing the answer; a person without knowledge.view answered; an empty or over-long
question accepted; a project whose base was deleted answered from the corpus alone; a corpus create that leaves a base
with no setting, makes a second base on a repeat or a race, reuses a retired id, or lets two teams share one setting;
the corpus setting pointed at an existing base, through the generic policy write or without team.manage; the portfolio's
Ask reading a project base. Knowledge and agents are faked at the HTTP edge; the platform app, its store and its
database are real."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from ops_platform.store.policies import PolicyStore
from ops_platform.store.tables import members, role_assignments

from .conftest import DEMO_PASSWORD, SignInRig, seed_tx
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    FakeAgents,
    FakeKnowledge,
    _body,  # pyright: ignore[reportPrivateUsage]
    _cancel_once_made,  # pyright: ignore[reportPrivateUsage]
    _json,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
    risk_reader,
)

CORPUS = "/v1/risk/corpus"
PORTFOLIO_ASK = "/v1/risk/answers"
NAME = "Policy library"
MARK = "Policies and references AI Risk answers from"
QUESTION = {"question": "How long do we keep customer complaints?"}


def rid(n: int) -> str:
    """A corpus request id: twenty characters of [a-z0-9]."""
    return f"{n:020d}"


@dataclass
class Kb(FakeKnowledge):
    """The knowledge fake with kb-service's readable check on the answer route and a document count."""

    asked: list[list[str]] = field(default_factory=list[list[str]])
    no_view: bool = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path, team = request.url.path, request.headers.get("x-team-id")
        if request.method == "POST" and path.endswith("/answers"):
            self.calls.append((request.method, path))
            return self._answer(json.loads(request.content), team)
        reply = await super().__call__(request)
        if request.method == "GET" and reply.status_code == 200:
            data = json.loads(reply.content)["data"]
            return _json(200, {**data, "stats": {"documents": 3}})
        return reply

    def _answer(self, body: dict[str, Any], team: str | None) -> httpx.Response:
        self.asked.append(list(body["kbIds"]))
        if self.no_view:
            return _json(403, {"code": "forbidden", "message": "Your role cannot read knowledge bases."})
        readable = [k for k in body["kbIds"] if k in self.bases and self.bases[k]["team"] == team]
        if not readable or readable[0] != body["kbIds"][0]:
            return _json(404, {"code": "not_found", "message": f"No knowledge base with id {body['kbIds'][0]}."})
        cites = [
            {
                "n": n, "kbId": k, "documentId": f"doc_{k}", "title": f"Passage of {k}", "section": "1",
                "version": "v1", "snippet": "Keep them for six years.",
            }
            for n, k in enumerate(readable, 1)
        ]  # fmt: skip
        answer = {
            "id": "qry_1", "question": body["question"], "answer": "Six years [1].", "citations": cites,
            "read": readable, "shape": "answer_with_citations", "retrievalMs": 5, "synthesisMs": 7,
        }  # fmt: skip
        return _json(200, answer)


@dataclass
class Rig:
    kb: Kb
    agents: FakeAgents


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def sample(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.delenv("OPS_RISK_SOURCE", raising=False)


@pytest.fixture
def rig(stored: None, signin: SignInRig) -> Rig:
    kb, agents = Kb(), FakeAgents()
    _wire(signin, kb, agents)
    return Rig(kb, agents)


def ops(signin: SignInRig) -> dict[str, str]:
    """The same admin acting in the workspace's other team."""
    return {**signin.admin, "X-Team-Id": signin.ops_team}


async def _corpus(signin: SignInRig, n: int, headers: dict[str, str] | None = None) -> httpx.Response:
    return await signin.public.post(CORPUS, json={"requestId": rid(n)}, headers=headers or signin.admin)


async def _project(signin: SignInRig, name: str = "Claims triage") -> dict[str, Any]:
    made = await signin.public.post(PROJECTS, json=_body(name), headers=signin.admin)
    assert made.status_code == 201, made.text
    return made.json()["data"]


async def _ask(signin: SignInRig, project: dict[str, Any] | None = None, **more: Any) -> httpx.Response:
    path = f"{PROJECTS}/{project['id']}/answers" if project else PORTFOLIO_ASK
    return await signin.public.post(path, json={**QUESTION, **more}, headers=signin.admin)


async def test_each_citation_names_its_base_and_the_role_it_stands_for(rig: Rig, signin: SignInRig) -> None:
    project = await _project(signin)
    corpus = (await _corpus(signin, 1)).json()["data"]["kbId"]
    answered = await _ask(signin, project)
    assert answered.status_code == 200, answered.text
    data = answered.json()["data"]
    assert [(c["kbId"], c["role"], c["label"]) for c in data["citations"]] == [
        (project["kbId"], "project", "Project documents"),
        (corpus, "corpus", "Policy library"),
    ]
    assert (data["read"], data["notice"], rig.kb.asked) == (
        [project["kbId"], corpus],
        None,
        [[project["kbId"], corpus]],
    )


async def test_a_project_asked_without_a_readable_corpus_answers_from_its_own_base_with_a_notice(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin)
    unset = (await _ask(signin, project)).json()["data"]
    assert [c["role"] for c in unset["citations"]] == ["project"]
    # A person reads the notice, so it names the role in words and no permission code.
    assert "No Policy library yet" in unset["notice"] and "team.manage" not in unset["notice"]
    corpus = (await _corpus(signin, 1)).json()["data"]["kbId"]
    del rig.kb.bases[corpus]
    gone = (await _ask(signin, project)).json()["data"]
    assert [c["role"] for c in gone["citations"]] == ["project"]
    assert gone["read"] == [project["kbId"]] and "could not be read" in gone["notice"]
    rig.kb.no_view = True
    refused = await _ask(signin, project)
    assert (
        refused.status_code == 403
        and "cannot read knowledge bases" in refused.text
        and "knowledge.view" not in refused.text
    ), refused.text
    assert "answer" not in refused.json().get("data", {})


async def test_a_bad_question_is_refused_and_a_deleted_project_base_never_falls_back_to_the_corpus(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin)
    await _corpus(signin, 1)
    for question in ("", "x" * 501):
        bad = await _ask(signin, project, question=question)
        assert (bad.status_code, bad.json()["error"]["code"]) == (400, "validation_failed"), bad.text
    assert rig.kb.asked == []
    del rig.kb.bases[project["kbId"]]
    gone = await _ask(signin, project)
    assert (gone.status_code, gone.json()["error"]["code"]) == (409, "project_base_deleted"), gone.text
    assert len(rig.kb.asked) == 1, "one ask, with the project's base first; never a second with the corpus alone"


async def test_a_corpus_create_cancelled_while_or_after_knowledge_makes_the_base_removes_it(
    rig: Rig, signin: SignInRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cancelled while Knowledge is still answering the create, which made the base.
    rig.kb.mode = "making"
    await _cancel_once_made(rig.kb, f"kb_{rid(1)}", _corpus(signin, 1))
    rig.kb.mode = "up"
    assert ("DELETE", f"/v1/knowledge-bases/kb_{rid(1)}") in rig.kb.calls
    assert rig.kb.bases == {}

    # Cancelled after the base was made, while the team's setting is written.
    async def stuck(self: PolicyStore, *args: Any, **kwargs: Any) -> None:
        await asyncio.Event().wait()

    with monkeypatch.context() as patched:
        patched.setattr(PolicyStore, "set", stuck)
        await _cancel_once_made(rig.kb, f"kb_{rid(2)}", _corpus(signin, 2))
    assert ("DELETE", f"/v1/knowledge-bases/kb_{rid(2)}") in rig.kb.calls
    assert rig.kb.bases == {}
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "none"


async def test_a_corpus_create_that_fails_leaves_no_base(
    rig: Rig, signin: SignInRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.kb.mode = "silent"
    silent = await _corpus(signin, 1)
    assert (silent.status_code, silent.json()["error"]["code"]) == (503, "knowledge_unavailable"), silent.text
    assert [p for m, p in rig.kb.calls if m == "DELETE"] == [f"/v1/knowledge-bases/kb_{rid(1)}"]
    assert rig.kb.bases == {}
    rig.kb.mode = "up"
    rig.kb.calls.clear()

    async def refuses(self: PolicyStore, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the database refused the setting")

    with monkeypatch.context() as patched:
        patched.setattr(PolicyStore, "set", refuses)
        failed = await _corpus(signin, 2)
    # The kit's middleware turns the unhandled error into a 500 answer; the base made a moment before is deleted.
    assert failed.status_code == 500, failed.text
    assert [p for m, p in rig.kb.calls if m == "DELETE"] == [f"/v1/knowledge-bases/kb_{rid(2)}"]
    assert rig.kb.bases == {}
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "none"
    # The card keeps its request id after a 503, but Knowledge never issues the id of a base it deleted again: the retry
    # with that id is told so and makes nothing, and a new request id makes the base.
    retried = await _corpus(signin, 1)
    assert (retried.status_code, retried.json()["error"]["code"]) == (409, "id_retired"), retried.text
    assert rig.kb.bases == {}
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "none"
    fresh = await _corpus(signin, 3)
    assert (fresh.status_code, fresh.json()["data"]["state"]) == (201, "ready"), fresh.text
    assert list(rig.kb.bases) == [f"kb_{rid(3)}"]


async def test_a_repeated_corpus_create_returns_the_corpus_and_a_deleted_one_is_made_again_under_a_new_id(
    rig: Rig, signin: SignInRig
) -> None:
    first = await _corpus(signin, 1)
    repeat = await _corpus(signin, 1)
    other_id = await _corpus(signin, 2)
    assert (first.status_code, repeat.status_code, other_id.status_code) == (201, 200, 200), (first.text, other_id.text)
    # A base just made holds no document; a repeat reads the base, which the fake says holds three.
    ready = {"source": "stored", "kbId": f"kb_{rid(1)}", "state": "ready"}
    assert first.json()["data"] == {**ready, "documents": 0}
    assert repeat.json()["data"] == other_id.json()["data"] == {**ready, "documents": 3}
    assert len(rig.kb.made()) == 1 and list(rig.kb.bases) == [f"kb_{rid(1)}"]
    # The process stopped after the base and before the setting: the same id writes the setting on that base.
    owner = rig.kb.bases[f"kb_{rid(1)}"]["owner"]
    rig.kb.bases[f"kb_{rid(3)}"] = {
        "team": signin.ops_team, "id": f"kb_{rid(3)}", "name": NAME, "description": MARK, "owner": owner,
    }  # fmt: skip
    repaired = await _corpus(signin, 3, ops(signin))
    assert (repaired.status_code, repaired.json()["data"]["kbId"]) == (201, f"kb_{rid(3)}"), repaired.text
    # Deleted in Knowledge: a new id makes a new base and replaces the setting; the old id is retired.
    del rig.kb.bases[f"kb_{rid(1)}"]
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "missing"
    again = await _corpus(signin, 4)
    assert (again.status_code, again.json()["data"]["kbId"]) == (201, f"kb_{rid(4)}"), again.text
    # Each team's setting holds its own base.
    assert (await signin.public.get(CORPUS, headers=ops(signin))).json()["data"]["kbId"] == f"kb_{rid(3)}"
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["kbId"] == f"kb_{rid(4)}"


async def test_a_hand_made_base_named_team_corpus_is_never_adopted(rig: Rig, signin: SignInRig) -> None:
    rig.kb.bases["kb_handmade"] = {
        "team": signin.security_team, "id": "kb_handmade", "name": NAME, "description": "", "owner": "usr_other",
    }  # fmt: skip
    taken = await _corpus(signin, 1)
    assert (taken.status_code, taken.json()["error"]["code"]) == (409, "corpus_name_taken"), taken.text
    assert list(rig.kb.bases) == ["kb_handmade"] and rig.kb.bases["kb_handmade"]["description"] == ""
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "none"


async def test_the_corpus_setting_has_one_writer_and_a_base_found_by_the_id_is_adopted_only_with_the_marker(
    rig: Rig, signin: SignInRig
) -> None:
    rig.kb.bases["kb_vendor_notes"] = {
        "team": signin.security_team, "id": "kb_vendor_notes", "name": "Vendor notes", "description": "", "owner": "u",
    }  # fmt: skip
    direct = await signin.public.put(
        "/v1/policies/riskCorpusKbId", json={"value": "kb_vendor_notes"}, headers=signin.admin
    )
    assert (direct.status_code, direct.json()["error"]["code"]) == (400, "policy_value"), direct.text
    assert "created in Settings, AI Risk" in direct.text
    # A base of the team that sits at the derived id without the corpus marker: the id clashes, not the name, so the
    # card is told to press again (with a new request id), not to rename a base that is not named Policy library.
    rig.kb.bases[f"kb_{rid(7)}"] = {**rig.kb.bases["kb_vendor_notes"], "id": f"kb_{rid(7)}"}
    clash = await _corpus(signin, 7)
    assert (clash.status_code, clash.json()["error"]["code"]) == (409, "id_taken"), clash.text
    assert rig.kb.bases[f"kb_{rid(7)}"]["name"] == "Vendor notes"
    for bad in ("short", "A" * 20, "0" * 21, "0" * 19 + "-"):
        refused = await signin.public.post(CORPUS, json={"requestId": bad}, headers=signin.admin)
        assert (refused.status_code, refused.json()["error"]["code"]) == (400, "validation_failed"), (bad, refused.text)
    assert (await signin.public.get(CORPUS, headers=signin.admin)).json()["data"]["state"] == "none"


async def test_a_person_who_may_use_risk_but_not_manage_the_team_makes_no_corpus(rig: Rig, signin: SignInRig) -> None:
    role = await signin.public.post(
        "/v1/roles",
        json={"name": "Risk reader", "permissions": [{"area": "access", "action": "manage", "scope": "all"}]},
        headers=signin.admin,
    )
    assert role.status_code == 201, role.text
    email = f"risk-reader@{signin.zone}"
    user = await signin.person(email, role="viewer")
    async with seed_tx(signin.engine, signin.tenant) as c:
        team = (await c.execute(sa.select(members.c.team_id).where(members.c.user_id == user))).scalar_one()
        await c.execute(
            role_assignments.insert().values(
                id=f"ras_{rid(9)[:12]}", tenant_id=signin.tenant, subject_kind="person", subject_id=user,
                role_id=role.json()["data"]["id"], team_id=team, granted_by="test", reason="test",
                source="grant", created_at="2026-12-13T00:00:00Z",
            )
        )  # fmt: skip
    signed = await signin.public.post("/v1/auth/sign-in", json={"email": email, "password": DEMO_PASSWORD})
    reader = {"Authorization": f"Bearer {signed.json()['data']['token']}"}
    seen = await signin.public.get(CORPUS, headers=reader)
    assert seen.status_code == 200, seen.text
    refused = await signin.public.post(CORPUS, json={"requestId": rid(1)}, headers=reader)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "admin_required"), refused.text
    assert rig.kb.calls == []


async def test_the_portfolio_asks_the_corpus_alone_and_refuses_when_there_is_none_or_it_cannot_be_read(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin)
    none = await _ask(signin)
    assert (none.status_code, none.json()["error"]["code"]) == (409, "corpus_not_set"), none.text
    corpus = (await _corpus(signin, 1)).json()["data"]["kbId"]
    answered = (await _ask(signin)).json()["data"]
    assert {(c["kbId"], c["role"], c["label"]) for c in answered["citations"]} == {(corpus, "corpus", "Policy library")}
    assert rig.kb.asked == [[corpus]] and project["kbId"] not in json.dumps(answered)
    del rig.kb.bases[corpus]
    gone = await _ask(signin)
    assert (gone.status_code, gone.json()["error"]["code"]) == (409, "corpus_missing"), gone.text
    await _corpus(signin, 2)
    rig.kb.no_view = True
    refused = await _ask(signin)
    assert (
        refused.status_code == 403
        and "cannot read knowledge bases" in refused.text
        and "knowledge.view" not in refused.text
    ), refused.text


async def test_asks_and_the_corpus_create_on_a_sample_install_are_refused_before_knowledge(
    sample: None, signin: SignInRig
) -> None:
    kb = Kb()
    _wire(signin, kb, FakeAgents())
    codes = [
        (await signin.public.post(CORPUS, json={"requestId": rid(1)}, headers=signin.admin)).json()["error"]["code"],
        (await _ask(signin)).json()["error"]["code"],
        (await signin.public.post(f"{PROJECTS}/rp_none/answers", json=QUESTION, headers=signin.admin)).json()["error"][
            "code"
        ],
    ]
    assert codes == ["sample_source"] * 3 and kb.calls == []


async def test_a_sample_install_with_no_knowledge_endpoint_answers_every_risk_write_and_read(
    sample: None, signin: SignInRig
) -> None:
    # No `_wire`: the knowledge client is built on first use from settings, and a sample install has no endpoint to
    # build it from, so a route that builds it before checking the source answers 500.
    answers = [
        await signin.public.get(CORPUS, headers=signin.admin),
        await signin.public.post(CORPUS, json={"requestId": rid(1)}, headers=signin.admin),
        await _ask(signin),
        await signin.public.post(PROJECTS, json=_body("Claims triage"), headers=signin.admin),
    ]
    assert [a.status_code for a in answers] == [200, 409, 409, 409], [a.text for a in answers]
    assert answers[0].json()["data"] == {"source": "sample", "kbId": None, "state": "none", "documents": None}


@pytest.fixture
def two_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_RISK_ASKS_PER_HOUR", "2")


async def _asked(signin: SignInRig) -> list[dict[str, Any]]:
    found = await signin.public.get("/v1/audit?action=risk.ask", headers=signin.admin)
    assert found.status_code == 200, found.text
    return found.json()["data"]["data"]


async def test_each_ask_writes_an_audit_entry_that_names_the_base_but_not_the_question(
    rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin)
    await _corpus(signin, 1)
    assert (await _ask(signin, project)).status_code == 200
    assert (await _ask(signin)).status_code == 200
    entries = await _asked(signin)
    assert sorted((e["targetKind"], e["targetId"]) for e in entries) == sorted(
        [("risk_project", project["id"]), ("risk_library", signin.security_team)]
    ), entries
    assert all(QUESTION["question"] not in json.dumps(e) for e in entries), entries
    assert sorted(e["summary"] for e in entries) == [
        "Asked AI Risk a question about a risk project",
        "Asked AI Risk a question of the policy library",
    ], entries


async def test_a_person_past_the_hourly_ask_limit_is_refused_with_429_and_knowledge_is_not_asked(
    two_asks: None, rig: Rig, signin: SignInRig
) -> None:
    project = await _project(signin)
    assert [(await _ask(signin, project)).status_code for _ in range(2)] == [200, 200]
    sent = len(rig.kb.asked)
    refused = await _ask(signin, project)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "ask_limit"), refused.text
    assert int(refused.headers["retry-after"]) > 0, refused.headers
    assert "2 questions" in refused.json()["error"]["message"], refused.text
    assert len(rig.kb.asked) == sent
    assert len(await _asked(signin)) == 2
    # Another person in the team keeps their own count.
    other = await risk_reader(signin, f"asker@{signin.zone}")
    asked = await signin.public.post(f"{PROJECTS}/{project['id']}/answers", json=QUESTION, headers=other)
    assert asked.status_code != 429, asked.text
