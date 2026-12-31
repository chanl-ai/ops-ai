"""The `opsai` areas that drive the console's routes, by failure mode: a person named by first name signs in as someone
else or not at all; a kept session from another stack is sent and refused; a chat reply's stream, tool calls or
Connect card are lost on the way to the terminal; a widget action reaches the wrong widget or with the wrong body;
a file meant for a knowledge base is uploaded under another purpose or never added; an invite goes out without
--send; a model test spends money without --confirm; models calls miss models-service; and the same bytes uploaded
for a second purpose are refused under the first upload's key."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI
from ops_ai._cli import chat_script, common
from ops_ai._cli.transcript import transcript
from ops_ai._client import _upload_meta
from ops_ai.cli import main
from ops_ai.errors import NotFound

ROOT = next(p for p in Path(__file__).resolve().parents if (p / common.SEED / "people.json").is_file())


def _client(seen: list[httpx.Request], answer: Any) -> OpsAI:
    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return answer(r)

    return OpsAI(
        api_key="ok_t",
        base_url="https://ops.test",
        team="team_a",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _ok(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"success": True, "data": data})


def _use(monkeypatch: pytest.MonkeyPatch, module: str, ops: OpsAI) -> None:
    monkeypatch.setattr(f"ops_ai._cli.{module}.client", lambda _ns: ops)


def test_as_takes_a_seeded_persons_first_name_and_lists_the_names_when_none_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(ROOT)
    assert common.dev_email("james") == "j.richardson@harborpine.example"
    assert common.dev_email("viewer") == "r.menon@harborpine.example"
    with pytest.raises(ValueError, match="nadia"):
        common.dev_email("nobody")


def test_a_kept_session_from_another_stack_is_not_sent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    monkeypatch.setenv("OPS_PLATFORM_PORT", "8710")
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    kept = {"email": "j.richardson@harborpine.example", "team": "team_ops", "token": "old", "expiresAt": later}
    (tmp_path / "local-j.richardson_harborpine.example.json").write_text(
        json.dumps({**kept, "platform": "http://127.0.0.1:9999"})
    )
    signed: list[str] = []

    def sign_in(_base: str, _services: dict[str, str], email: str, _password: str) -> dict[str, Any]:
        signed.append(email)
        principal = {"email": email, "teamId": "team_ops"}
        return {"token": "new", "refreshToken": "r", "expiresAt": later, "principal": principal}

    monkeypatch.setattr(common, "sign_in", sign_in)
    ns = argparse.Namespace(as_role="james", base_url=None, team=None)
    assert common.dev_sign_in(ns)[2]["token"] == "new"
    assert signed == ["j.richardson@harborpine.example"]
    # The session it kept is this stack's, so the next command signs in no more.
    assert common.dev_sign_in(ns)[2]["token"] == "new"
    assert signed == ["j.richardson@harborpine.example"]


def _sse(*events: dict[str, Any]) -> bytes:
    """A reply as the thread stream sends it: each frame in a chat.<type> envelope with its seq."""
    envs = ({"event": f"chat.{e['type']}", "runId": "run_1", "seq": i, "data": e} for i, e in enumerate(events, 1))
    return b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in envs)


def test_chat_say_streams_the_reply_and_prints_the_connect_card(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    refused = {
        "name": "salesforce_query",
        "status": "failed",
        "input": {"q": "SELECT Id FROM Case"},
        "output": {
            "error": {
                "code": "CONNECTION_NOT_LINKED",
                "message": "Connect Salesforce first",
                "details": {"connection": "Salesforce", "connectUrl": "https://sf.example/authorize?x=1"},
            }
        },
    }
    stream = _sse(
        {"type": "status", "phase": "thinking"},
        {"type": "tool_end", "call": refused},
        {"type": "text", "delta": "Please "},
        {"type": "text", "delta": "connect."},
        {
            "type": "citations",
            "citations": [{"n": 1, "title": "Case handling", "section": "Escalation", "snippet": "x"}],
        },
    )

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(200, content=stream, headers={"content-type": "text/event-stream"})
        if r.url.path.endswith("/v1/executions"):
            return _ok({"data": []})
        return _ok({"id": "th_1"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, answer))
    assert main(["chat", "say", "-m", "Status of case 42?"]) == 0
    out = capsys.readouterr().out
    send = next(r for r in seen if r.url.path.endswith("/runs/stream"))
    assert send.url.path == "/api/agents/v1/threads/th_1/runs/stream"
    assert json.loads(send.content) == {"message": {"content": "Status of case 42?"}}
    assert send.headers["accept"] == "text/event-stream"
    assert "CARD Connect Salesforce" in out and "https://sf.example/authorize?x=1" in out
    assert "agent > Please connect." in out
    assert "  source [1] Case handling, Escalation" in out, out


def test_chat_say_sends_a_picked_skill_part_with_its_inputs_on_the_first_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--skill names a published skill by name or slug and a part after the slash; only the first message carries it."""
    skills = {"data": [{"id": "sk_1", "name": "Salesforce", "slug": "salesforce"}, {"id": "sk_2", "name": "Other"}]}

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(
                200, content=_sse({"type": "text", "delta": "ok"}), headers={"content-type": "text/event-stream"}
            )
        if r.url.path.endswith("/v1/skills"):
            return _ok(skills)
        if r.url.path.endswith("/v1/executions"):
            return _ok({"data": []})
        return _ok({"id": "th_1"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, answer))
    argv = [
        "chat",
        "say",
        "--skill",
        "Salesforce/client-brief",
        "--input",
        "client=Okafor",
        "-m",
        "Brief me",
        "-m",
        "More",
    ]
    assert main(argv) == 0
    sends = [json.loads(r.content)["message"] for r in seen if r.url.path.endswith("/runs/stream")]
    pick = {"skillId": "sk_1", "part": "client-brief", "inputs": {"client": "Okafor"}}
    assert sends == [{"content": "Brief me", "skill": pick}, {"content": "More"}]


def test_chat_approve_decides_the_newest_open_card_as_its_task(monkeypatch: pytest.MonkeyPatch) -> None:
    thread = {
        "id": "th_1",
        "messages": [
            {"id": "m1", "widgets": [{"id": "w_old", "kind": "approval", "state": "approved", "approvalId": "step1"}]},
            {"id": "m2", "widgets": [{"id": "w_new", "kind": "approval", "state": "pending", "approvalId": "step2"}]},
        ],
    }

    def answer(r: httpx.Request) -> httpx.Response:
        return _ok({"threadId": "th_1", "decision": "approved"}) if r.method == "POST" else _ok(thread)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, answer))
    assert main(["chat", "approve", "th_1", "--for-chat", "--json"]) == 0
    decide = [r for r in seen if r.method == "POST"]
    assert decide[-1].url.path == "/api/agents/reviews/th_1/decision"
    assert json.loads(decide[-1].content) == {"decision": "approved", "forChat": True, "approvalId": "step2"}
    assert main(["chat", "reject", "th_1", "w_new", "--reason", "wrong amount", "--json"]) == 0
    assert json.loads([r for r in seen if r.method == "POST"][-1].content) == {
        "decision": "rejected",
        "reason": "wrong amount",
        "approvalId": "step2",
    }
    # The card named is the one decided.
    assert main(["chat", "approve", "th_1", "w_old", "--json"]) == 0
    sent = json.loads([r for r in seen if r.method == "POST"][-1].content)
    assert sent == {"decision": "approved", "approvalId": "step1"}
    # A card that is gone, asked of the client itself (the command line refuses it first), names no step.
    _client(seen, answer).chat.act("th_1", "", "w_gone", {"decision": "approved"})
    sent = json.loads([r for r in seen if r.method == "POST"][-1].content)
    assert sent == {"decision": "approved", "approvalId": "w_gone"}
    # The name a caller gives is kept.
    _client(seen, answer).chat.act("th_1", "", "w_new", {"decision": "approved", "approvalId": "step1"})
    sent = json.loads([r for r in seen if r.method == "POST"][-1].content)
    assert sent == {"decision": "approved", "approvalId": "step1"}


def test_chat_script_fails_a_turn_whose_card_was_not_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(200, content=_sse({"type": "text", "delta": "Done."}))
        return _ok({"id": "th_1"}, 201)

    script = tmp_path / "s.json"
    script.write_text(json.dumps({"turns": [{"say": "Status?", "expect": {"card": True}}]}))
    _use(monkeypatch, "chat", _client([], answer))
    assert main(["chat", "script", str(script)]) == 1
    assert "FAIL Connect card shown" in capsys.readouterr().out


def test_chat_script_signs_out_first_and_restores_the_sign_in_between_turns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A script that needs a sign-in waited for a person at a browser; `signedOut` and `connected: restore` remove and
    put back the kept sign-in (make sf-signin-remove / -restore), in order, and the follow-up goes to the thread."""
    steps: list[str] = []
    monkeypatch.setattr(chat_script, "sign_in_step", lambda _ns, action: steps.append(action))
    said: list[str] = []

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            said.append(json.loads(r.content)["message"].get("content", ""))
            return httpx.Response(200, content=_sse({"type": "text", "delta": "Done."}))
        return _ok({"id": "th_1"}, 201)

    script = tmp_path / "s.json"
    turns = [{"say": "List my accounts"}, {"connected": "restore"}]
    script.write_text(json.dumps({"signedOut": True, "turns": turns}))
    _use(monkeypatch, "chat", _client([], answer))
    main(["chat", "script", str(script)])
    assert steps == ["remove", "restore"], steps
    assert said[0] == "List my accounts" and len(said) == 2, said


def test_kb_add_file_uploads_for_knowledge_and_adds_it_to_the_base(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/uploads"):
            return _ok({"fileId": "fil_1"}, 201)
        if r.url.path.endswith("/complete"):
            return _ok({"file": {"id": "fil_1"}})
        return _ok({"sourceId": "src_1", "files": [{"fileId": "fil_1"}]})

    seen: list[httpx.Request] = []
    _use(monkeypatch, "kb", _client(seen, answer))
    page = tmp_path / "fees.md"
    page.write_text("An overdraft fee applies.")
    assert main(["kb", "add-file", "kb_1", str(page), "--json"]) == 0
    ticket = json.loads(next(r for r in seen if r.url.path.endswith("/uploads")).content)
    assert ticket["purpose"] == "knowledge_source" and ticket["name"] == "fees.md"
    assert seen[-1].url.path == "/api/kb/v1/knowledge-bases/kb_1/documents"
    assert json.loads(seen[-1].content) == {"fileIds": ["fil_1"]}


def test_kb_add_file_given_a_folder_names_each_file_by_its_path_inside_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two files of one name in different subfolders are two documents only when each is sent under its path."""
    issued: list[str] = []

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/uploads"):
            issued.append(f"fil_{len(issued) + 1}")
            return _ok({"fileId": issued[-1]}, 201)
        if r.url.path.endswith("/complete"):
            return _ok({"file": {"id": issued[-1]}})
        return _ok({"sourceId": "src_1", "files": [{"fileId": i} for i in issued]})

    seen: list[httpx.Request] = []
    _use(monkeypatch, "kb", _client(seen, answer))
    for branch, text in (("east", "The Hull depot charges 42.00 a pallet."), ("west", "The Leeds clinic waives fees.")):
        (tmp_path / "branches" / branch).mkdir(parents=True)
        (tmp_path / "branches" / branch / "fees.md").write_text(text)
    code = main(["kb", "add-file", "kb_1", str(tmp_path / "branches"), "--json"])
    sent: dict[str, Any] = json.loads(seen[-1].content) if seen else {}
    names: dict[str, str] = sent.get("names") or {}
    kept = sorted(n.removeprefix("branches/") for n in names.values())
    assert (code, sorted(sent.get("fileIds") or []), sorted(names), kept) == (
        0,
        ["fil_1", "fil_2"],
        ["fil_1", "fil_2"],
        ["east/fees.md", "west/fees.md"],
    ), f"the exit code, the files added, the files named, and their names: {sent}"


def test_kb_add_source_sends_the_access_asked_for_and_prints_the_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    message = "Only team access is available: everyone on the team that uses the base reads its documents."

    def answer(r: httpx.Request) -> httpx.Response:
        if json.loads(r.content).get("access", "team") != "team":
            return httpx.Response(
                400, json={"success": False, "error": {"code": "access_unavailable", "message": message}}
            )
        return _ok({"id": "src_1", "access": "team"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "kb", _client(seen, answer))
    add = ["kb", "add-source", "Fee feed", "--kb", "kb_1", "--json"]

    assert main([*add, "--access", "workspace"]) != 0, "another access made a source"
    assert f"access_unavailable: {message}" in capsys.readouterr().err
    assert main([*add, "--access", "team"]) == 0
    assert main(add) == 0
    assert [json.loads(r.content).get("access") for r in seen] == ["workspace", "team", None]


def test_kb_search_plain_view_prints_each_passages_piece_number_and_place(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The service replies with `chunks` (a title and text, no number) beside `passages`; the plain view has to take the
    # number and place from the passages, as the pieces tab shows them, so #1 and #10 are told apart in the terminal.
    passages = [
        {"itemId": "itm_1", "title": "Claims process", "pieceNumber": 1, "location": "Reporting", "score": 0.9},
        {"itemId": "itm_1", "title": "Claims process", "pieceNumber": 10, "location": "Payout", "score": 0.8},
    ]
    texts = ["Report a burst pipe within 14 days.", "A payout follows within 30 days of the report."]
    reply = {
        "answer": "Report within 14 days.",
        "passages": [{**p, "text": t} for p, t in zip(passages, texts, strict=True)],
        "chunks": [{"chunkId": f"chk_{i}", "documentTitle": "Claims process", "text": t} for i, t in enumerate(texts)],
    }
    _use(monkeypatch, "kb", _client([], lambda _r: _ok(reply)))

    assert main(["kb", "search", "kb_1", "payout within days"]) == 0

    lines = capsys.readouterr().out.splitlines()
    for passage, text in zip(passages, texts, strict=True):
        line = next(line for line in lines if text in line)
        assert f" #{passage['pieceNumber']} {passage['location']}: " in line, lines


def test_kb_doc_verify_and_flag_send_the_date_and_the_note_to_the_items_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "kb", _client(seen, lambda _r: _ok({"id": "itm_1"})))

    assert main(["kb", "doc", "verify", "itm_1", "--until", "2027-01-31", "--json"]) == 0
    assert seen[-1].url.path == "/api/kb/v1/items/itm_1/verify"
    assert json.loads(seen[-1].content) == {"verified": True, "until": "2027-01-31"}
    assert main(["kb", "doc", "flag", "itm_1", "--kind", "outdated", "--note", "old fee", "--json"]) == 0
    assert seen[-1].url.path == "/api/kb/v1/items/itm_1/flags"
    assert json.loads(seen[-1].content) == {"kind": "outdated", "note": "old fee"}


def test_kb_doc_retire_restore_and_bulk_retire_call_the_items_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "kb", _client(seen, lambda _r: _ok({"id": "itm_1"})))

    assert main(["kb", "doc", "retire", "itm_1", "--json"]) == 0
    assert main(["kb", "doc", "restore", "itm_1", "--json"]) == 0
    sent = [(r.method, r.url.path) for r in seen]
    assert sent == [("PUT", "/api/kb/v1/items/itm_1/retired"), ("DELETE", "/api/kb/v1/items/itm_1/retired")]
    assert main(["kb", "bulk", "retire", "itm_1", "itm_2", "--json"]) == 0
    assert seen[-1].url.path == "/api/kb/v1/items/bulk"
    assert json.loads(seen[-1].content) == {"ids": ["itm_1", "itm_2"], "action": "retire"}


def test_skills_apply_saves_the_named_skill_as_a_draft_and_an_export_applies_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    step = {"do": "Look up", "use": {"kind": "tool", "id": "lookup"}, "check": {"text": "result.ok", "by": "rule"}}
    stored = {
        "id": "sk_1",
        "name": "Recall",
        "slug": "recall",
        "ownerTeam": "Retail",
        "version": 4,
        "digest": "d4",
        "status": "published",
        "versions": [{"version": 5, "state": "draft"}, {"version": 4, "state": "published"}],
        "content": {"name": "Recall", "useWhen": "", "tools": [{"toolId": "lookup"}], "steps": [step]},
    }

    def answer(r: httpx.Request) -> httpx.Response:
        if r.method == "GET" and r.url.path.endswith("/v1/skills"):
            return _ok({"data": [stored, {"id": "sk_2", "slug": "recall-notes", "version": 9}]})
        return _ok(stored)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "skills", _client(seen, answer))
    assert main(["skills", "export", "sk_1", "--format", "json"]) == 0
    file = tmp_path / "recall.json"
    file.write_text(capsys.readouterr().out)
    exported = json.loads(file.read_text())
    assert exported["toolIds"] == ["lookup"] and exported["steps"] == [step] and "tools" not in exported

    file.write_text(json.dumps({**{k: v for k, v in exported.items() if k != "id"}, "status": "published"}))
    assert main(["skills", "apply", str(file), "--note", "tighter check"]) == 0
    saved = seen[-1]
    assert (saved.method, saved.url.path) == ("PUT", "/api/agents/v1/skills/sk_1/draft"), "the slug names the skill"
    body = json.loads(saved.content)
    sent = {"name": "Recall", "toolIds": ["lookup"], "steps": [step], "note": "tighter check"}
    assert body == {**sent, "baseVersion": 4, "baseDigest": "d4"}, "the save names the copy the file was applied to"
    assert capsys.readouterr().out.split()[-2:] == ["v5", "draft"], "the line names the draft it made, not the skill"


def test_people_invite_sends_nothing_without_send(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "people", _client(seen, lambda _r: _ok({"invited": 1})))
    assert main(["people", "invite", "a@bank.example", "--role", "viewer", "--json"]) == 0
    assert seen == []
    assert main(["people", "invite", "a@bank.example", "--role", "viewer", "--send", "--json"]) == 0
    assert seen[-1].url.path == "/api/platform/v1/settings/members/invite"
    assert json.loads(seen[-1].content) == {"emails": ["a@bank.example"], "role": "viewer"}


def test_risk_lines_lists_and_adds_the_acting_teams_business_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "risk", _client(seen, lambda _r: _ok({"data": ["Retail lending", "Wealth advisory"]})))
    assert main(["risk", "lines", "list"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("GET", "/api/platform/v1/risk/business-lines")
    assert "Wealth advisory" in capsys.readouterr().out
    assert main(["risk", "lines", "add", "Wealth advisory", "--json"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("POST", "/api/platform/v1/risk/business-lines")
    assert json.loads(seen[-1].content) == {"name": "Wealth advisory"}


def test_risk_owners_lists_the_teams_people_who_can_own_a_project(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    rows = {"data": [{"id": "usr_1", "label": "Rosa Okafor", "hint": "r.okafor@bank.example"}], "nextCursor": None}
    _use(monkeypatch, "risk", _client(seen, lambda _r: _ok(rows)))
    assert main(["risk", "owners", "--search", "rosa"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("GET", "/api/platform/v1/risk/owner-options")
    assert seen[-1].url.params["search"] == "rosa"
    assert "Rosa Okafor" in capsys.readouterr().out


def test_risk_delete_sends_nothing_without_confirm_and_deletes_with_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "risk", _client(seen, lambda _r: httpx.Response(204)))
    assert main(["risk", "projects", "delete", "rp_card"]) != 0
    assert seen == []
    assert main(["risk", "projects", "delete", "rp_card", "--confirm"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("DELETE", "/api/platform/v1/risk/projects/rp_card")
    assert "rp_card" in capsys.readouterr().out


def test_risk_ask_asks_the_library_or_a_project_and_prints_the_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    answer = {"answer": "Six years [1].", "citations": [], "read": [], "shape": "answer_with_citations"}
    _use(monkeypatch, "risk", _client(seen, lambda _r: _ok(answer)))
    assert main(["risk", "ask", "How long do we keep complaints?"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("POST", "/api/platform/v1/risk/answers")
    assert main(["risk", "ask", "Same?", "--project", "rp_card"]) == 0
    assert seen[-1].url.path == "/api/platform/v1/risk/projects/rp_card/answers"
    assert "Six years [1]." in capsys.readouterr().out


def test_risk_inventory_lists_shows_and_adds_an_ai_system_built_elsewhere(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    entry = {"id": "rp_fraud", "name": "Fraud score model", "kind": "model", "source": "added", "riskLevel": None}
    page = {"data": [entry], "pagination": {"page": 1, "total": 1}, "facets": {}}

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("assessment-form"):
            return _ok(ASSESSMENT_FORM)
        return _ok(page if r.url.path.endswith("inventory") else entry)

    _use(monkeypatch, "risk", _client(seen, answer))
    assert main(["risk", "inventory", "list", "--provider", "Northwind Scoring", "--not-assessed"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("GET", "/api/platform/v1/risk/inventory")
    assert seen[-1].url.params["provider"] == "Northwind Scoring"
    assert seen[-1].url.params["riskLevel"] == "not_rated"
    listed = capsys.readouterr().out
    assert "Fraud score model" in listed and "Not assessed" in listed, listed
    assert main(["risk", "inventory", "show", "rp_fraud"]) == 0
    assert seen[-1].url.path == "/api/platform/v1/risk/inventory/rp_fraud"
    added = ["risk", "inventory", "add", "Fraud score model", "--kind", "model", "--provider", "Northwind Scoring"]
    assert main([*added, "--model", "fraud-v12", "--version", "v12", "--owner", "usr_1"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("POST", "/api/platform/v1/risk/projects")
    body = json.loads(seen[-1].content)
    assert body == {
        "name": "Fraud score model",
        "kind": "model",
        "provider": "Northwind Scoring",
        "model": "fraud-v12",
        "version": "v12",
        "ownerUserId": "usr_1",
        "usesAi": True,
    }, body


def test_risk_level_says_a_project_never_assessed_moved_from_not_assessed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    done = {"projectLevel": "high", "riskLevel": "high", "previousLevel": None}
    _use(
        monkeypatch,
        "risk",
        _client(seen, lambda r: _ok(ASSESSMENT_FORM if r.url.path.endswith("assessment-form") else done)),
    )
    assert main(["risk", "level", "rp_fraud", "high", "--reason", "Pilot in one region"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("PUT", "/api/platform/v1/risk/projects/rp_fraud/risk-level")
    said = capsys.readouterr().out
    assert "Not assessed -> high" in said, said


def _form_question(key: str, label: str, *values: str) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "options": [{"value": v, "label": v, "points": i} for i, v in enumerate(values)],
    }


# The words are the server's, and none is the CLI's own: a screen that prints them has read them from the route.
ASSESSMENT_FORM = {
    "questions": [
        _form_question("decides", "Which regulator reads the output?", "internal", "customers", "person"),
        _form_question("personalData", "Is any of it personal?", "no", "not_sure", "yes"),
        _form_question("actsOnOutput", "Who acts on the output?", "advice", "checked_first", "unchecked"),
        _form_question("vendorModel", "Is the model bought in?", "no", "yes"),
        _form_question("reach", "How far does it reach?", "under_100", "up_to_10000", "over_10000"),
    ],
    "levels": [{"value": "low", "label": "Low", "minPoints": 0, "onCreate": True}],
    "unrated": {"value": "not_rated", "label": "Not assessed"},
}


def test_risk_assess_sends_a_wrong_answer_to_the_server_and_prints_its_refusal_and_questions_come_from_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    message = "answers.decides: choose one of internal, customers, person."
    refused = {"success": False, "error": {"code": "validation_failed", "message": message, "status": 400}}
    _use(
        monkeypatch,
        "risk",
        _client(seen, lambda r: _ok(ASSESSMENT_FORM) if r.method == "GET" else httpx.Response(400, json=refused)),
    )
    wrong = ["--decides", "robots", "--personal-data", "no", "--acts-on-output", "advice", "--vendor-model", "no"]
    try:
        code = main(["risk", "assess", "rp_card", *wrong, "--reach", "under_100"])
    except SystemExit as stop:  # argparse refusing with its own list is the failure, not a way out of the test
        code = stop.code
    # The server is the only judge of an answer: the request goes out as typed, and its refusal is what is printed.
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/api/platform/v1/risk/projects/rp_card/assessments")]
    body = json.loads(seen[-1].content)
    assert body["answers"]["decides"] == "robots" and body["id"].startswith("ra_"), body
    assert code == 2
    assert "choose one of internal, customers, person" in capsys.readouterr().err
    assert main(["risk", "assess", "--questions"]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("GET", "/api/platform/v1/risk/assessment-form")
    shown = capsys.readouterr().out
    assert all(q["label"] in shown for q in ASSESSMENT_FORM["questions"]), shown
    assert all(o["value"] in shown for q in ASSESSMENT_FORM["questions"] for o in q["options"]), shown


def test_risk_inventory_and_owners_lists_show_every_page_and_not_the_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systems = [
        {"id": f"rp_{n}", "name": f"System {n}", "kind": "model", "source": "added", "riskLevel": None} for n in "123"
    ]

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("assessment-form"):
            return _ok(ASSESSMENT_FORM)
        if r.url.path.endswith("/inventory"):
            page = int(r.url.params.get("page", "1"))
            more = {
                "page": page,
                "pageSize": 2,
                "total": 3,
                "totalPages": 2,
                "hasNext": page == 1,
                "hasPrev": page == 2,
            }
            return _ok({"data": systems[:2] if page == 1 else systems[2:], "pagination": more, "facets": {}})
        if r.url.params.get("cursor"):
            return _ok({"data": [{"id": "usr_2", "label": "Sam Idowu"}], "nextCursor": None})
        return _ok({"data": [{"id": "usr_1", "label": "Rosa Okafor"}], "nextCursor": "after_rosa"})

    _use(monkeypatch, "risk", _client([], answer))
    assert main(["risk", "inventory", "list"]) == 0
    assert "System 3" in capsys.readouterr().out
    assert main(["risk", "owners"]) == 0
    assert "Sam Idowu" in capsys.readouterr().out


def test_models_test_spends_nothing_without_confirm(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "people", _client(seen, lambda _r: _ok([])))
    assert main(["models", "test", "Ops Assistant"]) == 2
    assert seen == [] and "--confirm" in capsys.readouterr().err


def test_models_keys_go_to_models_service(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "people", _client(seen, lambda _r: _ok([{"name": "openai"}])))
    assert main(["models", "keys", "--json"]) == 0
    assert seen[-1].url.path == "/api/models/v1/provider-keys"


def test_the_same_bytes_for_another_purpose_are_another_upload() -> None:
    _, first = _upload_meta("notice.pdf", b"%PDF", "application/pdf", "knowledge_source")
    _, again = _upload_meta("notice.pdf", b"%PDF", "application/pdf", "knowledge_source")
    _, other = _upload_meta("notice.pdf", b"%PDF", "application/pdf", "case_attachment")
    assert first == again and first != other


def test_an_upload_sends_the_key_its_caller_names_and_the_sdk_key_without_one() -> None:
    """A caller that deletes its files after each run names a key per run: under the SDK's key, a later run of the same
    bytes is answered with the file the earlier run deleted."""
    seen: list[httpx.Request] = []

    def answer(r: httpx.Request) -> httpx.Response:
        return _ok({"file": {"id": "fil_1"}} if r.url.path.endswith("/complete") else {"fileId": "fil_1"})

    ops = _client(seen, answer)
    ops.upload("a.md", b"x", mime="text/markdown", purpose="knowledge_source", idempotency_key="kb-proof-run1-0")
    ops.upload("a.md", b"x", mime="text/markdown", purpose="knowledge_source")
    keys = [r.headers.get("idempotency-key") for r in seen if not r.url.path.endswith("/complete")]
    assert keys[0] == "kb-proof-run1-0" and str(keys[1]).startswith("sdk-")


def _fake_sign_in(signed: list[str]) -> Any:
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))

    def sign_in(_base: str, _services: dict[str, str], email: str, _password: str) -> dict[str, Any]:
        signed.append(email)
        return {"token": "t", "refreshToken": "r", "expiresAt": later, "principal": {"email": email}}

    return sign_in


def test_a_kept_session_with_no_refresh_token_is_signed_in_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # make api keeps a session with no refresh token; reused, a role change answered permissions_changed with no way to
    # renew until the file was deleted by hand.
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    monkeypatch.setenv("OPS_PLATFORM_PORT", "8710")
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    kept = {"email": "j.richardson@harborpine.example", "team": "team_ops", "token": "old", "expiresAt": later}
    (tmp_path / "local-j.richardson_harborpine.example.json").write_text(
        json.dumps({**kept, "platform": "http://127.0.0.1:8710"})
    )

    def sign_in(_base: str, _services: dict[str, str], email: str, _password: str) -> dict[str, Any]:
        return {"token": "new", "refreshToken": "r", "expiresAt": later, "principal": {"email": email}}

    monkeypatch.setattr(common, "sign_in", sign_in)
    session = common.dev_sign_in(argparse.Namespace(as_role="james", base_url=None, team=None))[2]
    assert (session["token"], session["refreshToken"]) == ("new", "r")


def test_a_sign_in_nobody_answers_names_the_address_and_how_to_reach_the_stack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Run outside make, the CLI signed in at the fallback address and printed only "not_found: Not Found".
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    for v in common.SERVICE_PORTS.values():
        monkeypatch.delenv(v, raising=False)
    monkeypatch.delenv("OPS_BASE_URL", raising=False)

    def sign_in(*_: Any) -> dict[str, Any]:
        raise NotFound(404, "not_found", "Not Found")

    monkeypatch.setattr(common, "sign_in", sign_in)
    with pytest.raises(ValueError, match=r"http://127\.0\.0\.1:8710.*make"):
        common.dev_sign_in(argparse.Namespace(as_role="james", base_url=None, team=None))


@pytest.mark.parametrize(("offset", "platform", "agents"), [(None, 8710, 8700), ("400", 9110, 9100)])
def test_with_no_port_variables_the_cli_finds_the_stack_at_the_makefile_ports_and_offset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offset: str | None, platform: int, agents: int
) -> None:
    # Outside make nothing named the ports, so the sign-in went to an empty service map and said no stack answered
    # while the platform service was healthy at its default port.
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    for v in common.SERVICE_PORTS.values():
        monkeypatch.delenv(v, raising=False)
    monkeypatch.delenv("OPS_BASE_URL", raising=False)
    if offset:
        monkeypatch.setenv("OPS_PORT_OFFSET", offset)
    else:
        monkeypatch.delenv("OPS_PORT_OFFSET", raising=False)
    maps: list[dict[str, str]] = []
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))

    def sign_in(_base: str, services: dict[str, str], email: str, _password: str) -> dict[str, Any]:
        maps.append(services)
        return {"token": "t", "refreshToken": "r", "expiresAt": later, "principal": {"email": email}}

    monkeypatch.setattr(common, "sign_in", sign_in)
    common.dev_sign_in(argparse.Namespace(as_role="james", base_url=None, team=None))
    assert maps[0]["platform"] == f"http://127.0.0.1:{platform}"
    assert maps[0]["agents"] == f"http://127.0.0.1:{agents}"


def test_a_named_port_beats_the_default_and_a_base_url_keeps_the_stack_unguessed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    for v in common.SERVICE_PORTS.values():
        monkeypatch.delenv(v, raising=False)
    monkeypatch.delenv("OPS_PORT_OFFSET", raising=False)
    monkeypatch.setenv("OPS_AGENTS_PORT", "8750")
    assert common.local_services(None)["agents"] == "http://127.0.0.1:8750"
    assert common.local_services(None)["platform"] == "http://127.0.0.1:8710"
    # A base URL (the console's address) already reaches every service, so no ports are guessed beside it.
    assert common.local_services("http://localhost:3016") == {"agents": "http://127.0.0.1:8750"}


def test_ops_login_as_signs_in_afresh_so_the_profile_can_renew(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("OPS_API_TOKENS", str(tmp_path))
    monkeypatch.setenv("OPS_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("OPS_PLATFORM_PORT", "8710")
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    # `make api` keeps a session with no refresh token.
    kept = {"email": "p.shah@harborpine.example", "token": "k", "expiresAt": later, "platform": "http://127.0.0.1:8710"}
    (tmp_path / "local-admin.json").write_text(json.dumps(kept))
    signed: list[str] = []
    monkeypatch.setattr(common, "sign_in", _fake_sign_in(signed))
    assert main(["login", "--as", "admin", "--quiet"]) == 0
    assert signed == ["p.shah@harborpine.example"]
    assert json.loads((tmp_path / "config.json").read_text())["profiles"]["default"]["refreshToken"] == "r"


def test_as_an_email_outside_the_repo_signs_in_without_a_kept_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPS_API_TOKENS", raising=False)
    signed: list[str] = []
    monkeypatch.setattr(common, "sign_in", _fake_sign_in(signed))
    ns = argparse.Namespace(as_role="dev@bank.example", base_url="http://127.0.0.1:8710", team=None)
    assert common.dev_sign_in(ns)[2]["token"] == "t"
    assert signed == ["dev@bank.example"]


def test_models_test_runs_on_a_test_thread_that_remembers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith(("/v1/agents", "/v1/chat-targets/options")):
            return _ok({"data": [{"id": "ag_1", "name": "Ops Assistant"}]})
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(200, content=_sse({"type": "text", "delta": "4"}))
        return _ok({"id": "th_t"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "people", _client(seen, answer))
    assert main(["models", "test", "Ops Assistant", "--confirm", "--quiet"]) == 0
    made = next(r for r in seen if r.method == "POST" and r.url.path.endswith("/v1/threads"))
    # A test thread is the agent page's Test panel: kept out of the person's memory and their chat list.
    assert json.loads(made.content) == {"chat": {"kbIds": [], "agentId": "ag_1", "test": True}}


def test_test_data_clean_never_touches_unmarked_or_another_persons_items(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    chats = [{"id": "th_real", "title": "Quarterly numbers"}, {"id": "th_t", "title": "[test] Status?"}]
    tests = [{"id": "th_tt", "title": "[test] What is 2 + 2?"}, {"id": "th_panel", "title": "Try the new prompt"}]
    files = [
        {"id": "fil_m", "name": "[test] note.txt", "uploadedBy": "j.richardson@harborpine.example"},
        {"id": "fil_o", "name": "[test] note.txt", "uploadedBy": "p.shah@harborpine.example"},
        {"id": "fil_u", "name": "contract [test].pdf", "uploadedBy": "j.richardson@harborpine.example"},
    ]

    def answer(r: httpx.Request) -> httpx.Response:
        if r.method == "DELETE":
            return httpx.Response(204)
        if r.url.path.endswith("/v1/threads"):
            return _ok({"items": tests if r.url.params.get("test") == "true" else chats})
        return _ok({"data": files})

    seen: list[httpx.Request] = []
    monkeypatch.setattr("ops_ai._cli.testdata.person_client", lambda _ns, _who: _client(seen, answer))
    assert main(["test-data", "clean", "--people", "james", "--json"]) == 0
    assert not [r for r in seen if r.method == "DELETE"]
    assert main(["test-data", "clean", "--people", "james", "--confirm", "--json"]) == 0
    removed = sorted(r.url.path.rsplit("/", 1)[-1] for r in seen if r.method == "DELETE")
    assert removed == ["fil_m", "th_t", "th_tt"]


def test_a_chat_started_as_a_seed_person_carries_the_test_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(200, content=_sse({"type": "text", "delta": "ok"}))
        if r.url.path.endswith("/v1/executions"):
            return _ok({"data": []})
        return _ok({"id": "th_1"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, answer))
    assert main(["chat", "say", "-m", "Status of case 42?", "--as", "james", "--quiet"]) == 0
    made = next(r for r in seen if r.url.path.endswith("/v1/threads"))
    assert json.loads(made.content)["chat"]["title"] == "[test] Status of case 42?"


def _thread(*turns: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    for say, reply in turns:
        messages += [{"role": "user", "content": say}, {"role": "assistant", "model": "default", **reply}]
    return {"id": "th_1", "title": "[test] Cases", "agentName": "Ops Assistant", "messages": messages}


def _transcript(thread: dict[str, Any], log: list[dict[str, Any]] | None = None, *, every: bool = False) -> str:
    return transcript(thread, person="James Richardson", team="Operations", log=log or [], all_turns=every)


def test_a_refused_call_is_marked_refused_with_the_app_to_connect() -> None:
    refused = {
        "name": "salesforce_query",
        "label": "Run a SOQL query",
        "status": "failed",
        "input": {"q": "SELECT Id FROM Case"},
        "output": {"error": {"code": "CONNECTION_NOT_LINKED", "details": {"connection": "Salesforce"}}},
    }
    denied = {"name": "send_email", "label": "Send an email", "status": "failed", "input": {"to": "a@b.example"}}
    log = [{"target": "send_email", "decision": "deny", "reason": "egress host not allowed", "at": "1"}]
    text = _transcript(_thread(("Status?", {"content": "Connect first.", "toolCalls": [refused, denied]})), log)
    assert "Run a SOQL query (q SELECT Id FROM Case) → refused: connect Salesforce first" in text
    assert "Send an email (to a@b.example) → refused: egress host not allowed" in text
    assert "{" not in text


def test_a_card_and_a_table_are_one_line_each_with_their_row_count() -> None:
    parts = [
        {"type": "widget", "shape": "rows", "hint": {"title": "Cases"}, "data": [{"id": "c1"}, {"id": "c2"}]},
        {"type": "card", "title": "Customer", "children": [{"type": "text", "text": "x"}]},
    ]
    text = _transcript(_thread(("Show cases", {"content": "Here.", "parts": parts})))
    assert "- table: Cases (2 rows)" in text
    assert "- card: Customer" in text
    assert "c1" not in text


def test_multi_turn_shows_the_last_turn_unless_all_turns_and_wraps_on_words(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    long = "word " * 60 + "https://bank.example/" + "a" * 110
    thread = _thread(
        ("First question", {"content": "First answer", "usage": {"calls": 1, "seconds": 2.0}}),
        ("Second question", {"content": long, "usage": {"calls": 2, "seconds": 3.5}}),
    )

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/v1/me"):
            return _ok({"user": {"name": "James Richardson"}, "teams": [{"id": "team_a", "name": "Operations"}]})
        if r.url.path.endswith("/v1/executions"):
            return _ok({"data": []})
        return _ok(thread)

    _use(monkeypatch, "chat", _client([], answer))
    assert main(["chat", "transcript", "--thread", "th_1"]) == 0
    last = capsys.readouterr().out
    assert "Second question" in last and "First question" not in last
    assert "James Richardson (Operations) with Ops Assistant on `default` · turn 2: 2 model calls, 0 tool calls" in last
    body = last.splitlines()[2:]
    assert all(len(line) <= 100 or " " not in line for line in body)
    assert "https://bank.example/" + "a" * 110 in last
    assert main(["chat", "transcript", "--thread", "th_1", "--all-turns"]) == 0
    every = capsys.readouterr().out
    assert every.index("First question") < every.index("Second question")
    assert "turn 1: 1 model call, 0 tool calls, 2.0 s; turn 2" in every


def test_apps_on_turns_the_app_on_as_the_window_does_and_prints_the_sign_in_link(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    card = {"id": "plugin:opsai.salesforce", "name": "Salesforce", "toolsAdded": 9, "connectionId": "ca_1"}
    card["moduleIds"] = ["mod_plugin_salesforce"]

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/team"):
            return _ok(card)
        if r.url.path.endswith("/team-assistant/app-tools"):
            return _ok(
                {"agentId": "ag_ops", "agentName": "Ops Assistant", "tools": ["salesforce_query"], "state": "given"}
            )
        if r.url.path.endswith("/sign-in"):
            return _ok({"authorizeUrl": "https://sf.example/authorize?x=1", "redirectUri": "https://c/return"})
        return _ok({"card": card, "accounts": []})

    seen: list[httpx.Request] = []
    _use(monkeypatch, "apps", _client(seen, answer))
    place = "https://acme.my.salesforce.com/services/oauth2"
    assert main(["apps", "on", "plugin:opsai.salesforce", "--place", place]) == 0
    out = capsys.readouterr().out
    turned = next(r for r in seen if r.url.path.endswith("/team"))
    assert json.loads(turned.content) == {"enabled": True, "signIn": "person", "settings": {"login_url": place}}
    gave = next(r for r in seen if r.url.path.endswith("/team-assistant/app-tools"))
    assert json.loads(gave.content) == {"moduleIds": ["mod_plugin_salesforce"]}
    signed = next(r for r in seen if r.url.path.endswith("/sign-in"))
    assert json.loads(signed.content) == {"account": "team"}
    assert "9 read tools added" in out and "Ops Assistant can use them now" in out and "sf.example/authorize" in out


def _seen(text: str, tools: list[str] | None = None) -> dict[str, Any]:
    return {"text": text, "tools": [{"name": t} for t in tools or []], "cards": [], "error": None}


def _failed(want: dict[str, Any], text: str, message: dict[str, Any] | None = None) -> list[str]:
    return [name for name, ok, _ in chat_script.reply_checks(want, _seen(text), message or {}) if not ok]


def test_the_assistant_expectations_each_catch_their_failure() -> None:
    # One reply per failure the assistant's scripts guard against, and a clean reply that passes them all.
    assert _failed({"noQuestion": True}, "I found two cases. Want me to show the team's tasks?") == [
        "asks nothing back"
    ]
    assert _failed({"noErrorCode": True}, "Error: CONNECTION_NOT_LINKED, connect first.") == ["no error code"]
    assert _failed({"endsClean": True}, "Two cases are open.\n\nok") == ["ends clean"]
    assert _failed({"endsClean": True}, "It stays open until the review is done.") == []
    assert _failed({"endsClean": True}, "It is escalated, from \u201cControl testing.\u201d") == []
    assert _failed({"cites": True}, "Overdue reviews are escalated.", {"citations": []}) == ["cites the knowledge"]
    assert _failed({"table": True}, "Three are waiting.", {"parts": []}) == ["draws a table"]
    assert _failed({"maxSteps": 2}, "Done.", {"usage": {"calls": 5}}) == ["at most 2 steps"]
    assert _failed({"noInternalIds": True}, "The review is at 2 pm (case_0eef29f68716).") == ["no internal id or name"]
    assert _failed({"noInternalIds": True}, "One item is open (my_human_tasks).") == ["no internal id or name"]
    assert _failed({"noControls": True}, 'Press the card\'s "Open briefing" button.') == ["names no control"]
    twice = _seen("The case is below.", [])
    twice["tools"] = [{"name": "get_case", "input": {"caseId": "c1"}}] * 2
    assert [n for n, ok, _ in chat_script.reply_checks({"noRepeatCalls": True}, twice, {}) if not ok] == [
        "no call sent twice"
    ]
    twice["tools"][1] = {"name": "get_case", "input": {"caseId": "c1"}, "output": {"repeatOf": "x"}}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"noRepeatCalls": True}, twice, {}))
    asked = _seen("Policy says ten days.", ["my_human_tasks", "search_knowledge"])
    failed = [n for n, ok, _ in chat_script.reply_checks({"notTools": ["my_human_tasks"]}, asked, {}) if not ok]
    assert failed == ["does not call my_human_tasks"]
    case = {"output": {"cards": [{"type": "case", "id": "c1"}]}}
    assert _failed({"cardsOnce": True}, "Done.", {"toolCalls": [case, case]}) == ["each card drawn once"]
    clean = {"citations": [{"n": 1}], "parts": [{"shape": "rows"}], "usage": {"calls": 2}}
    want = {"noQuestion": True, "noErrorCode": True, "endsClean": True, "cites": True, "table": True, "maxSteps": 2}
    assert _failed(want, "Customer CUS-1002 waits on its tax return [1].", clean) == []
    # Knowledge the assistant read with search_knowledge is cited by the document it came from.
    searched = _seen("Per Control testing, reviews escalate.", [])
    searched["tools"] = [{"name": "search_knowledge", "output": {"passages": [{"title": "Control testing"}]}}]
    assert all(ok for _, ok, _ in chat_script.reply_checks({"cites": True}, searched, {}))
    searched["tools"][0]["output"]["passages"][0]["knowledgeBase"] = "Risk policies"
    searched["text"] = "Per the Risk policies, reviews escalate."
    assert all(ok for _, ok, _ in chat_script.reply_checks({"cites": True}, searched, {}))
    searched["text"] = "Reviews escalate."
    assert not any(ok for _, ok, _ in chat_script.reply_checks({"cites": True}, searched, {}))


def test_chat_script_reads_the_stored_reply_for_its_steps(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # maxSteps is read from the reply the chat stored, not the stream, which carries no model call count.
    stored = {"id": "th_1", "messages": [{"role": "assistant", "content": "Two cases.", "usage": {"calls": 4}}]}

    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/runs/stream"):
            return httpx.Response(200, content=_sse({"type": "text", "delta": "Two cases."}))
        if r.method == "GET" and r.url.path.endswith("/threads/th_1"):
            return _ok(stored)
        return _ok({"id": "th_1"}, 201)

    script = tmp_path / "s.json"
    script.write_text(json.dumps({"turns": [{"say": "Cases?", "expect": {"maxSteps": 3}}]}))
    _use(monkeypatch, "chat", _client([], answer))
    assert main(["chat", "script", str(script)]) == 1
    assert "FAIL at most 3 steps: 4 model calls" in capsys.readouterr().out


def test_evals_run_each_script_as_its_people_and_keep_the_real_subset_within_its_cap(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    ran: list[tuple[str, str]] = []

    def run(ns: argparse.Namespace, _ops: Any, path: Path) -> chat_script.Outcome:
        ran.append((path.stem, ns.as_role))
        return chat_script.Outcome(True, 3, "th_x")

    monkeypatch.setattr(chat_script, "run_script", run)
    monkeypatch.setattr(chat_script, "client", lambda _ns: None)
    turns = [{"say": "x", "expect": {"maxSteps": 3}}]
    (tmp_path / "a.yaml").write_text(json.dumps({"as": ["wealth", "risk"], "real": ["wealth"], "turns": turns}))
    (tmp_path / "b.yaml").write_text(json.dumps({"as": ["lending"], "real": ["lending", "risk"], "turns": turns}))
    assert main(["chat", "evals", str(tmp_path)]) == 0
    assert ran == [("a", "wealth"), ("a", "risk"), ("b", "lending")]
    ran.clear()
    # Three real runs of three calls each would pass a cap of 8: the third is skipped, and the run fails.
    assert main(["chat", "evals", str(tmp_path), "--real", "--max-calls", "8"]) == 1
    assert ran == [("a", "wealth"), ("b", "lending")]
    assert "SKIP" in capsys.readouterr().out


def test_the_log_flow_checks_see_quick_replies_and_a_pending_approval() -> None:
    # An interview reply with no chips, or a save that never waited for its review, passed every other check.
    plain = _seen("Update Education savings, or open a new one?")
    assert [n for n, ok, _ in chat_script.reply_checks({"followUps": True}, plain, {}) if not ok] == [
        "offers quick replies"
    ]
    asked = {"followUps": ["Update Education savings", "Open a new one"]}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"followUps": 2}, plain, asked))
    saved = {"widgets": [{"id": "w1", "state": "approved"}]}
    assert [n for n, ok, _ in chat_script.reply_checks({"approval": True}, plain, saved) if not ok] == [
        "waits on an approval"
    ]
    waiting = {"widgets": [{"id": "w1", "state": "pending"}]}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"approval": True}, plain, waiting))


def test_the_widget_check_names_the_card_kind_the_reply_drew() -> None:
    # A prep answered in prose passed every text check while the brief card never appeared.
    plain = _seen("Grace Okafor is the trustee.")
    drew = {"parts": [{"type": "text"}, {"type": "widget", "kind": "brief"}]}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"widget": "brief"}, plain, drew))
    assert [n for n, ok, _ in chat_script.reply_checks({"widget": ["brief", "form"]}, plain, drew) if not ok] == [
        "draws a form card"
    ]


def test_the_memory_and_card_checks_read_the_stored_reply() -> None:
    # A form drawn on the questions-first log flow, or a standing rule kept only as a suggestion, passed unnoticed.
    plain = _seen("Which stage did you agree?")
    drew = {"parts": [{"type": "widget", "kind": "form"}], "remembered": [{"status": "suggested"}]}
    failed = [
        n
        for n, ok, _ in chat_script.reply_checks({"notWidgets": ["form"], "remembers": "active"}, plain, drew)
        if not ok
    ]
    assert failed == ["draws no form card", "keeps a memory as active"], failed
    kept = {"parts": [], "remembered": [{"status": "active"}]}
    assert all(
        ok for _, ok, _ in chat_script.reply_checks({"notWidgets": ["form"], "remembers": "active"}, plain, kept)
    )


def test_the_plan_check_reads_the_checklist_the_reply_drew() -> None:
    # A multi-step answer with no checklist, or one left open, passed every text check.
    plain = _seen("Two files need you.")
    done = {"parts": [{"id": "wp_plan", "hint": {"title": "Did 3 steps"}, "data": [{"state": "done"}] * 3}]}
    open_ = {"parts": [{"id": "wp_plan", "hint": {"title": "Check"}, "data": [{"state": "done"}, {"state": "failed"}]}]}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"plan": "done"}, plain, done))
    assert not all(ok for _, ok, _ in chat_script.reply_checks({"plan": "done"}, plain, open_))
    assert all(ok for _, ok, _ in chat_script.reply_checks({"plan": "blocked"}, plain, open_))
    assert not all(ok for _, ok, _ in chat_script.reply_checks({"plan": "done"}, plain, {"parts": []}))


def test_the_model_and_offer_checks_read_the_stored_reply() -> None:
    plain = _seen("Overdue reviews go to the risk committee.")
    deeper = {"settings": {"model": "thinking"}, "followUps": []}
    assert all(ok for _, ok, _ in chat_script.reply_checks({"ranOn": "thinking"}, plain, deeper))
    first = {"settings": {"model": "assistant"}, "followUps": ["Think harder"]}
    assert [
        n
        for n, ok, _ in chat_script.reply_checks({"ranOn": "thinking", "offers": "Think harder"}, plain, first)
        if not ok
    ] == ["ran on thinking"]


CONNECTORS = [
    {
        "appId": "plugin:opsai.salesforce",
        "name": "Salesforce",
        "appState": "connected",
        "appGroup": "on",
        "on": True,
        "tools": ["salesforce_query"],
    },
    {
        "appId": "plugin:opsai.github",
        "name": "GitHub",
        "appState": "connected",
        "appGroup": "on",
        "on": True,
        "tools": ["github_list_issues"],
    },
    {
        "appId": "plugin:core",
        "name": "Core banking",
        "appState": "off",
        "appGroup": "needs_admin",
        "on": False,
        "tools": [],
    },
]


def test_chat_with_connector_leaves_every_other_connector_out_and_refuses_one_it_lacks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/connectors") and r.method == "GET":
            return _ok({"threadId": "th_1", "connectors": CONNECTORS})
        if r.url.path.endswith("/connectors"):
            off = json.loads(r.content)["off"]
            return _ok({"threadId": "th_1", "connectors": [{**c, "on": c["appId"] not in off} for c in CONNECTORS]})
        return _ok({"id": "th_1"}, 201)

    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, answer))
    assert main(["chat", "start", "--connector", "github"]) == 0
    put = next(r for r in seen if r.method == "PUT")
    assert put.url.path == "/api/agents/v1/threads/th_1/connectors"
    # Only the apps the chat holds are turned off; an app the team has off grants nothing to leave out.
    assert json.loads(put.content) == {"off": ["plugin:opsai.salesforce"]}
    assert "GitHub on" in capsys.readouterr().out
    # `--connectors` with a comma list is the same choice.
    assert main(["chat", "start", "--connectors", "github,salesforce"]) == 0
    assert json.loads([r for r in seen if r.method == "PUT"][-1].content) == {"off": []}
    capsys.readouterr()
    assert main(["chat", "start", "--connector", "Core banking"]) == 1
    assert "no connector named core banking" in capsys.readouterr().err


def test_connectors_list_is_one_row_per_app(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        {
            "name": "GitHub",
            "appState": "connected",
            "account": "harbor-ops",
            "accountCount": 2,
            "canDo": "Reads: issues",
        }
    ]
    seen: list[httpx.Request] = []
    _use(monkeypatch, "connectors", _client(seen, lambda r: _ok(rows)))
    assert main(["connectors", "list"]) == 0
    assert seen[-1].url.path == "/api/tools/v1/me/connections"
    assert capsys.readouterr().out.strip() == "GitHub  connected  harbor-ops  2  Reads: issues"


def test_the_which_account_card_names_each_account() -> None:
    from ops_ai._chat import connect_card  # noqa: PLC0415

    call = {
        "status": "failed",
        "output": {
            "error": {
                "code": "ACCOUNT_CHOICE_NEEDED",
                "message": "choose",
                "details": {"app": "GitHub", "accounts": [{"account": "harbor-ops"}, {"account": "harbor-sandbox"}]},
            }
        },
    }
    card = connect_card(call)
    assert card is not None and card["reason"] == "account_choice" and len(card["accounts"]) == 2, card


def test_a_script_that_expects_the_off_for_team_card_fails_on_a_connect_card() -> None:
    want = {"card": "app_off"}
    connect = {**_seen("Connect it above."), "cards": [{"connection": "Salesforce", "reason": "not_connected"}]}
    off = {**_seen("Ask an admin above."), "cards": [{"app": "Salesforce", "reason": "app_off"}]}
    assert [n for n, ok, _ in chat_script.reply_checks(want, connect, {}) if not ok] == ["app_off card shown"]
    assert [n for n, ok, _ in chat_script.reply_checks(want, off, {}) if not ok] == []


def test_a_script_whose_person_lacks_two_accounts_skips_without_a_chat(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows = [{"appId": "plugin:opsai.github", "name": "GitHub", "accountCount": 1}]
    seen: list[httpx.Request] = []
    _use(monkeypatch, "chat", _client(seen, lambda r: _ok(rows)))
    script = tmp_path / "s.json"
    needs = {"app": "GitHub", "accounts": 2}
    script.write_text(json.dumps({"needs": needs, "turns": [{"say": "Issues?", "expect": {"card": "account_choice"}}]}))
    assert main(["chat", "script", str(script)]) == 0
    assert "SKIP s.json: needs two different GitHub logins" in capsys.readouterr().out
    assert not any(r.url.path.endswith("/chat/threads") for r in seen), "no chat is started"


def test_models_catalog_and_knobs_call_the_routes_the_console_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    _use(monkeypatch, "people", _client(seen, lambda _r: _ok([{"id": "gpt-x"}])))
    assert main(["models", "catalog", "prov_1", "--json"]) == 0
    assert seen[-1].url.path == "/api/models/v1/models/providers/prov_1/catalog"
    assert main(["models", "provider-types", "--json"]) == 0
    assert seen[-1].url.path == "/api/models/v1/models/provider-types"
    assert main(["models", "knobs", "chat-fast", "--json"]) == 0
    assert seen[-1].url.path == "/api/agents/v1/model-aliases/chat-fast/knobs"


def test_key_check_carries_the_region_a_bedrock_connection_needs() -> None:
    seen: list[httpx.Request] = []
    ops = _client(seen, lambda _r: _ok({"ok": True}))
    ops.models.check_key("aws", "bedrock", region="eu-west-1")
    ops.models.key_models("aws", "bedrock", region="eu-west-1")
    assert json.loads(seen[0].content)["region"] == "eu-west-1"
    assert seen[1].url.params["region"] == "eu-west-1"


def test_split_starts_shows_and_moves_pages_on_the_split_routes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[httpx.Request] = []
    segment = {"id": "seg_1", "typeId": None, "pages": [3], "confidence": "low", "quote": None}
    split = {
        "id": "spl_1", "fileId": "fil_1", "status": "done", "revision": 2, "pageCount": 3, "askedBy": "j@x",
        "askedAt": "2026-12-11T00:00:00Z", "finishedAt": None, "error": None,
        "segments": [{**segment, "readState": "review", "extractionId": None}],
    }  # fmt: skip
    _use(monkeypatch, "records", _client(seen, lambda r: _ok(split, 202 if r.method == "POST" else 200)))
    moved = '[{"typeId":"bank_statement","pages":[1,2,3]}]'
    assert main(["documents", "split", "fil_1", "--types", "bank_statement"]) == 0
    assert main(["documents", "split", "show", "spl_1"]) == 0
    assert main(["documents", "split", "move", "spl_1", "--revision", "2", "--segments", moved]) == 0
    calls = [(r.method, r.url.path, json.loads(r.content) if r.content else None) for r in seen]
    route = "/api/documents/v1/documents/splits"
    assert calls == [
        ("POST", route, {"fileId": "fil_1", "typeIds": ["bank_statement"]}),
        ("GET", f"{route}/spl_1", None),
        ("PUT", f"{route}/spl_1/segments", {"revision": 2, "segments": json.loads(moved)}),
    ]
    assert "uncategorized  pages 3  low  review" in capsys.readouterr().out


def test_differences_name_each_document_and_page_and_never_a_masked_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def value(page: int | None, said: str | None) -> dict[str, Any]:
        return {"segmentId": "seg_1", "typeId": "pay_stub", "page": page, "value": said}

    found = {
        "splitId": "spl_1", "revision": 1, "current": False, "documentsRead": 2,
        "differences": [
            {"field": "employer", "label": "Employer", "masked": False, "values": [value(2, "Acme"), value(5, "Apex")]},
            {"field": "ssn", "label": "SSN", "masked": True, "values": [value(1, None), value(None, None)]},
        ],
    }  # fmt: skip
    seen: list[httpx.Request] = []
    _use(monkeypatch, "records", _client(seen, lambda _r: _ok(found)))
    assert main(["documents", "differences", "spl_1"]) == 0
    assert seen[0].url.path == "/api/documents/v1/documents/splits/spl_1/differences"
    assert capsys.readouterr().out.splitlines() == [
        "Employer (employer)", "  pay_stub  page 2  Acme", "  pay_stub  page 5  Apex",
        "SSN (ssn)", "  pay_stub  page 1  hidden", "  pay_stub  page -  hidden",
        "The file has a newer version than this split.",
    ]  # fmt: skip


def test_audit_export_saves_the_file_the_server_sends(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # One entry of JSON lines is itself valid JSON; the file is still written as sent, not as a parsed object.
    seen: list[httpx.Request] = []
    line = '{"at": "2026-12-14T09:42:00Z", "action": "risk_project.created"}\n'
    sent = httpx.Response(200, text=line, headers={"Content-Type": "application/x-ndjson"})
    _use(monkeypatch, "audit", _client(seen, lambda _r: sent))
    out = tmp_path / "audit.jsonl"
    assert main(["audit", "export", "--format", "jsonl", "--view", "changes", "--out", str(out)]) == 0
    assert (seen[-1].method, seen[-1].url.path) == ("GET", "/api/platform/v1/audit/export")
    assert (seen[-1].url.params["format"], seen[-1].url.params["view"]) == ("jsonl", "changes")
    assert out.read_text() == line
