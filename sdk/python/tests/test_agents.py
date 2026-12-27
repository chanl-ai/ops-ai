"""Agent facade: validate names missing fields, apply posts a create body, chat opens a thread then streams."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai.cli import main

BASE = "https://ops.test"


def client(handler: Any) -> OpsAI:
    return OpsAI(
        api_key="ok_test",
        base_url=BASE,
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def sse(data: Any, event: str = "message") -> httpx.Response:
    return httpx.Response(
        200,
        content=f"event: {event}\ndata: {json.dumps(data)}\n\n",
        headers={"content-type": "text/event-stream"},
    )


def test_validate_refuses_an_agent_without_a_role() -> None:
    check = client(lambda _: ok({})).agents.validate({"name": "Guide"})
    assert check["ok"] is False
    assert check["checks"][0]["field"] == "role"


def test_apply_creates_and_chat_opens_a_thread() -> None:
    seen: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r.url.path)
        if r.url.path.endswith("/v1/agents") and r.method == "GET":
            return ok([])
        if r.url.path.endswith("/v1/agents") and r.method == "POST":
            body = json.loads(r.content)
            assert body["name"] == "Guide" and body["role"] == "answer"
            return ok({"id": "ag_1", "name": "Guide", "version": 1}, 201)
        if r.url.path.endswith("/v1/threads"):
            body = json.loads(r.content)
            assert body["graph"] == "agent:ag_1"
            return ok({"threadId": "th_1"}, 201)
        if "/runs/stream" in r.url.path:
            body = json.loads(r.content)
            assert body["input"]["message"]
            return sse({"reply": "Business accounts need two documents."})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": r.url.path}})

    ops = client(handler)
    made = ops.agents.apply({"name": "Guide", "role": "answer", "instructions": "Answer from the prompt."})
    assert made["id"] == "ag_1"
    reply = ops.agents.chat("ag_1", "What documents open a business account?")
    assert "documents" in reply["reply"]
    assert reply["citations"] == []
    assert reply["toolCalls"] == []
    assert any(path.endswith("/v1/threads") for path in seen)


def test_apply_updates_an_existing_agent_by_name_on_its_spec() -> None:
    sent: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(f"{r.method} {r.url.path}")
        if r.url.path.endswith("/v1/agents") and r.method == "GET":
            return ok([{"id": "ag_2", "name": "Policy advisor"}])
        # A list row names no copy, so the agent is read before it is saved.
        if r.url.path.endswith("/v1/agents/ag_2") and r.method == "GET":
            return ok({"id": "ag_2", "name": "Policy advisor", "version": 2, "digest": "d2"})
        if r.url.path.endswith("/ag_2/spec") and r.method == "GET":
            return ok({"version": 2, "digest": "d2", "spec": {"name": "Policy advisor", "role": "old", "model": "m"}})
        if r.url.path.endswith("/ag_2/spec") and r.method == "PUT":
            body = json.loads(r.content)
            # The fields land on the spec as read, keeping what the call did not name.
            assert body["spec"] == {"name": "Policy advisor", "role": "answer", "model": "m", "collections": ["kb_1"]}
            assert (body["baseVersion"], body["baseDigest"]) == (2, "d2")
            return ok({"version": 3, "digest": "d3", "spec": body["spec"]})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": r.url.path}})

    made = client(handler).agents.apply({"name": "Policy advisor", "role": "answer", "collections": ["kb_1"]})
    assert made["version"] == 3 and made["spec"]["collections"] == ["kb_1"]
    assert not any(s.startswith("PATCH") for s in sent), sent


def test_update_heads_a_brief_section_saved_without_a_name_by_its_label_in_the_workspace_list() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/v1/agent-instruction-sections"):
            return ok({"sections": [{"id": "tone", "label": "Voice"}]})
        if r.url.path.endswith("/ag_3/spec") and r.method == "GET":
            return ok({"version": 1, "digest": "d1", "spec": {"name": "Desk", "role": "r"}})
        if r.url.path.endswith("/ag_3/spec") and r.method == "PUT":
            body = json.loads(r.content)
            sections = body["spec"]["brief"]["sections"]
            assert [(s["kind"], s["heading"]) for s in sections] == [
                ("purpose", "Purpose"),
                ("tone", "Voice"),
                ("escalation", "escalation"),
                ("custom", "Freeze wording"),
            ]
            return ok({"version": 2, "digest": "d2", "spec": body["spec"]})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": r.url.path}})

    brief = {
        "purpose": "Freezes accounts.",
        "sections": [
            {"kind": "tone", "text": "Calm."},
            {"kind": "escalation", "text": "Say a person will call."},
            {"kind": "custom", "name": "Freeze wording", "text": "Say freeze."},
        ],
    }
    saved = client(handler).agents.update("ag_3", {"brief": brief}, base={"version": 1, "digest": "d1"})
    assert saved["version"] == 2


def test_collect_chat_keeps_citations_and_tool_calls() -> None:
    events = [
        {"event": "tool_call", "data": {"name": "search_customers", "input": {"query": "ada@example.test"}}},
        {"event": "citation", "data": [{"source": "Account opening", "section": "Documents"}]},
        {"event": "message", "data": {"reply": "Ada Lovelace is a customer [1]."}},
    ]
    collected = __import__("ops_ai._agents", fromlist=["_collect_chat"])._collect_chat(events, "th_2")
    assert collected["reply"].startswith("Ada")
    assert collected["citations"][0]["source"] == "Account opening"
    assert collected["toolCalls"][0]["name"] == "search_customers"


def test_collect_chat_joins_graph_text_deltas_and_nested_citations() -> None:
    events = [
        {"data": {"event": "text", "runId": "run_1", "data": "A sole "}},
        {"data": {"event": "text", "runId": "run_1", "data": "proprietor brings [2]."}},
        {
            "data": {
                "event": "citation",
                "runId": "run_1",
                "data": [{"title": "Documents for a business chequing account", "n": 2}],
            }
        },
    ]
    collected = __import__("ops_ai._agents", fromlist=["_collect_chat"])._collect_chat(events, "th_3")
    assert collected["reply"] == "A sole proprietor brings [2]."
    assert collected["citations"][0]["title"] == "Documents for a business chequing account"


def test_cli_chat_prints_the_reply(monkeypatch: Any, capsys: Any) -> None:
    class Fake:
        agents = type(
            "A",
            (),
            {"chat": staticmethod(lambda _id, message: {"reply": f"Answered: {message}", "threadId": "th_1"})},
        )()

    monkeypatch.setattr("ops_ai._cli.agents.client", lambda ns: Fake())
    assert main(["agents", "chat", "ag_1", "--message", "What documents open a business account?"]) == 0
    assert "documents" in capsys.readouterr().out


@pytest.mark.parametrize(("answer", "exit_code"), [("blocked", 1), ("open", 0), ("missing", 2)])
def test_cli_eval_exits_by_the_runs_gate_so_ci_stops_on_a_blocked_check(
    monkeypatch: Any, capsys: Any, answer: str, exit_code: int
) -> None:
    sent: list[Any] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append(json.loads(r.content or b"{}"))
        if answer == "missing":
            return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "no agent"}})
        step = {"step": "pass_rate", "label": "Pass rate", "mode": "blocking", "detail": "0 of 1 cases pass."}
        gate = {
            "blocked": answer == "blocked",
            "steps": [{**step, "result": "fail" if answer == "blocked" else "pass"}],
        }
        failing = {"label": "Judge", "reason": "Does not name the fee.", "status": "fail"}
        draft = {"status": "fail", "checks": [failing]} if answer == "blocked" else {"status": "pass", "checks": []}
        return ok(
            {
                "results": [{"caseName": "fees", "draft": draft}],
                "summary": {"passed": 0 if answer == "blocked" else 1, "total": 1, "regressions": 0},
                "costUsd": 0.0123,
                "gate": gate,
            }
        )

    monkeypatch.setattr("ops_ai._cli.agents.client", lambda ns: client(handler))
    assert main(["agents", "eval", "ag_1"]) == exit_code
    assert sent[0] == {"trigger": "cli"}
    out = capsys.readouterr()
    if answer == "blocked":
        assert "Does not name the fee." in out.out and "BLOCKED" in out.out and "cost: $0.0123" in out.out


def test_cli_eval_of_an_agent_with_no_cases_says_so_and_still_exits_2(monkeypatch: Any, capsys: Any) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        body = {"success": False, "error": {"code": "empty_cases", "message": "cases must not be empty."}}
        return httpx.Response(422, json=body)

    monkeypatch.setattr("ops_ai._cli.agents.client", lambda ns: client(handler))
    assert main(["agents", "eval", "ag_1"]) == 2
    err = capsys.readouterr().err
    assert "no eval cases yet" in err and "--cases" in err and "must not be empty" not in err


@pytest.mark.parametrize(
    ("args", "patched"),
    [(["--name", "Desk"], True), (["--instructions", "Cite the handbook.", "--set", 'collections=["kb_1"]'], False)],
)
def test_cli_update_renames_by_patch_and_saves_the_rest_on_the_spec(
    monkeypatch: Any, capsys: Any, args: list[str], patched: bool
) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append((f"{r.method} {r.url.path.rsplit('/v1/agents', 1)[-1]}", json.loads(r.content or b"{}")))
        if r.method == "GET" and r.url.path.endswith("/spec"):
            return ok({"version": 1, "digest": "d", "spec": {"name": "A", "role": "r"}})
        if r.method == "GET":
            return ok({"id": "ag_2", "name": "A", "version": 1, "digest": "d"})
        return ok({"id": "ag_2", "version": 2, "digest": "d2", "spec": {}})

    monkeypatch.setattr("ops_ai._cli.agents.client", lambda ns: client(handler))
    assert main(["agents", "update", "ag_2", *args]) == 0
    writes = [(call, body) for call, body in sent if not call.startswith("GET")]
    assert len(writes) == 1
    call, body = writes[0]
    if patched:
        assert call == "PATCH /ag_2" and body == {"name": "Desk", "baseVersion": 1, "baseDigest": "d"}
    else:
        assert call == "PUT /ag_2/spec"
        assert body["spec"] == {"name": "A", "role": "r", "instructions": "Cite the handbook.", "collections": ["kb_1"]}
    assert "saved ag_2 as version 2" in capsys.readouterr().out


def test_cli_update_prints_each_rule_a_refused_spec_breaks(monkeypatch: Any, capsys: Any) -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.method == "PUT":
            problem = {"path": "/model", "message": "No model is named gpt-x."}
            error = {"code": "spec_invalid", "message": "The spec breaks 1 rule.", "details": {"problems": [problem]}}
            return httpx.Response(422, json={"success": False, "error": error})
        if r.url.path.endswith("/spec"):
            return ok({"version": 1, "digest": "d", "spec": {"name": "A"}})
        return ok({"id": "ag_2", "name": "A", "version": 1, "digest": "d"})

    monkeypatch.setattr("ops_ai._cli.agents.client", lambda ns: client(handler))
    assert main(["agents", "update", "ag_2", "--set", "model=gpt-x"]) == 2
    assert "/model: No model is named gpt-x." in capsys.readouterr().err


def test_set_governance_sends_only_what_was_named_and_null_only_when_asked() -> None:
    sent: list[Any] = []

    def handler(r: httpx.Request) -> httpx.Response:
        sent.append((r.method, r.url.path, json.loads(r.content)))
        return ok({"id": "ag_2"})

    agents = client(handler).agents
    agents.set_governance("ag_2", data_class="restricted")
    agents.set_governance("ag_2", owner=None, sponsor="a@example.com")
    assert sent == [
        ("PUT", "/api/agents/v1/agents/ag_2/governance", {"dataClass": "restricted"}),
        ("PUT", "/api/agents/v1/agents/ag_2/governance", {"owner": None, "sponsor": "a@example.com"}),
    ], "changing the class must not clear the owner and sponsor; None clears"
