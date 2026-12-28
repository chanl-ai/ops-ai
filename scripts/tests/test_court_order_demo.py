"""The court order demo sets itself up again and says which step broke. Failure modes: the second person the setup saved
is gone, or has another password, and the setup stops; a wrong password is tried until the person is locked out; a
second run makes a second mailbox, bank module or workflow; a mailbox password that does not work is left, or made up;
a broken step is reported green or blamed on another step; and a reply the runs call sent that never reached the
sender's inbox. Also: one person's answer counted twice for another's; a service's odd answer, a half-filled admin file
or a silent install that ends in a traceback; a working mailbox secret or a mailbox connected by hand overwritten; a
setup without a mailbox, or a notice sent from the mailbox to itself, that passes for a working demo.

The setup runs against `Install`, a small HTTP server that keeps the people, secrets, mailboxes and tool modules it is
given, as the platform does. The walk runs on `Notice`, one notice and its runs in memory, shaped by the node names of
scripts/sample-team/workflows and services/agents-service/seed/engine_workflows.json."""

from __future__ import annotations

import importlib
import json
import re
import socket
import stat
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "deploy" / "fly" / "staging"))
import sample_team  # noqa: E402

ADMIN, ADMIN_PASSWORD = "admin@bank.example", "admin-pw"
APPROVER, SAVED_PASSWORD = "approver@bank.example", "saved-pw-1"
MAILBOX, MAIL_PASSWORD = "orders@bank.example", "mailbox-pw-1"
TEAM, SECURITY = "team_demo", "team_security"
SECRET = "LEGAL_ORDERS_MAILBOX_PASSWORD"
MAILBOX_SPEC = {
    "name": "Legal orders",
    "address": MAILBOX,
    "imap": "mail.demo.test:993",
    "replySmtp": "mail.demo.test:465",
    "tls": True,
    "secret": SECRET,
}


class Answer(Exception):
    """A refusal as the services write one: a status and an error code."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def page(rows: list[Any]) -> dict[str, Any]:
    return {"data": rows, "pagination": {"page": 1, "pageSize": 50, "total": len(rows), "hasNext": False}}


class Install:
    """platform-, tools- and agents-service on one port, as far as the setup's repairs reach. `writes` lists each
    request that changed something, so a second run is judged by what reached the API."""

    def __init__(self) -> None:
        self.accounts = {ADMIN: ADMIN_PASSWORD}  # each person's real password
        self.members: dict[str, dict[str, Any]] = {}
        self.invites: dict[str, str] = {}
        self.sign_ins: list[str] = []  # the address of each try, right or wrong
        self.locked: set[str] = set()
        self.secrets: dict[str, str] = {}
        self.mailboxes: list[dict[str, Any]] = []
        self.unreachable: str | None = None  # the Test connection step that fails before the sign-in
        self.at_sign_in: str | None = None  # what fails the sign-in when it is not the password
        self.refusal = "[AUTHENTICATIONFAILED] Authentication failed."  # how the mail server refuses a password
        self.modules: list[dict[str, Any]] = []
        self.writes: list[str] = []

    def answer(self, method: str, path: str, query: dict[str, str], body: dict[str, Any], who: str | None) -> Any:
        parts = path.strip("/").split("/")
        if path == "/v1/auth/sign-in":
            return self.sign_in(str(body["email"]).lower(), str(body["password"]))
        if parts[:2] == ["v1", "invites"] and parts[-1] == "accept":
            return self.accept(parts[2], body, who)
        if who is None:
            raise Answer(401, "unauthorized")
        if method != "GET" and not path.endswith(("/test", "/discover")):
            self.writes.append(f"{method} {path}")
        for area in (self.people, self.team_secrets, self.mail, self.tool_modules):
            found = area(method, parts[1:], query, body)
            if found is not None:
                return found
        raise Answer(404, f"no_such_route {method} {path}")

    def sign_in(self, email: str, password: str) -> Any:
        self.sign_ins.append(email)
        if email in self.locked:
            raise Answer(429, "signin_locked")
        if self.accounts.get(email) != password:
            raise Answer(401, "invalid_credentials")
        return {"token": f"tok:{email}", "principal": {"teamId": SECURITY, "teamIds": [SECURITY, TEAM]}}

    def accept(self, token: str, body: dict[str, Any], who: str | None) -> Any:
        email = self.invites[token]
        if email in self.accounts and who != email:
            raise Answer(401, "sign_in_as_invitee")
        self.accounts.setdefault(email, str(body.get("password")))
        self.members[email]["status"] = "active"
        return {"token": f"tok:{email}"}

    def people(self, method: str, parts: list[str], _: dict[str, str], body: dict[str, Any]) -> Any:
        if parts == ["me"]:
            return {"email": ADMIN, "securityTeamId": SECURITY}
        if parts == ["settings", "workspace-teams"]:
            return {"securityTeam": SECURITY}
        if parts == ["settings", "members"]:
            return page(list(self.members.values()))
        if parts != ["settings", "members", "invite"]:
            return None
        made, skipped = [], []
        for email in (str(e).lower() for e in body["emails"]):
            if email in self.members:
                state = "already_member" if self.members[email]["status"] == "active" else "already_invited"
                skipped.append({"id": self.members[email]["id"], "reason": state})
                continue
            member = {"id": f"mem_{len(self.members)}", "email": email, "role": body["role"], "status": "invited"}
            self.members[email], self.invites[f"inv_{email}"] = member, email
            made.append({"id": member["id"], "email": email, "token": f"inv_{email}"})
        return {"updated": [], "skipped": skipped, "invites": made}

    def team_secrets(self, method: str, parts: list[str], query: dict[str, str], body: dict[str, Any]) -> Any:
        if parts[0] != "secrets":
            return None
        if method == "GET":
            return page([{"name": n} for n in self.secrets if query.get("search", "") in n])
        assert (query.get("teamId") or body.get("teamId")) == TEAM, "the secret is the demo team's own"
        if parts[-1] == "rotate":
            self.secrets[parts[1]] = body["value"]
            return {"name": parts[1]}
        if body["name"] in self.secrets:
            raise Answer(409, "conflict")
        self.secrets[body["name"]] = body["value"]
        return {"name": body["name"]}

    def mail(self, method: str, parts: list[str], _: dict[str, str], body: dict[str, Any]) -> Any:
        if parts[0] == "channels" and len(parts) == 2 and method == "PATCH":
            next(b for b in self.mailboxes if b["id"] == parts[1]).update(body)
            return {"id": parts[1]}
        if parts[:2] != ["channels", "mailboxes"]:
            return None
        if len(parts) == 2 and method == "GET":
            return self.mailboxes
        if len(parts) == 2:
            if any(b["address"] == body["address"] for b in self.mailboxes):
                raise Answer(409, "address_taken")
            self.mailboxes.append({"id": f"mbx_{len(self.mailboxes)}", "teamId": TEAM, "paused": False, **body})
            return self.mailboxes[-1]
        box = next(b for b in self.mailboxes if b["id"] == parts[2])
        if parts[-1] == "test" and self.unreachable:
            return {"ok": False, "steps": [{"title": self.unreachable, "state": "failed"}]}
        if parts[-1] == "test":
            signed_in = self.secrets.get(box["passwordSecret"]) == MAIL_PASSWORD and self.at_sign_in is None
            why = None if signed_in else self.refusal if self.at_sign_in is None else self.at_sign_in
            steps = [{"title": "Sign in", "state": "done" if signed_in else "failed"}]
            return {"ok": signed_in, "steps": steps, "error": why}
        box.update(body)
        return box

    def tool_modules(self, method: str, parts: list[str], _: dict[str, str], body: dict[str, Any]) -> Any:
        if parts[0] == "publish-requests":
            for module in self.modules:
                if module["versions"][-1].get("reviewId") == parts[1]:
                    module["status"] = module["versions"][-1]["status"] = "published"
            return {"status": "approved"}
        if parts[0] != "tool-modules":
            return None
        if parts[1:] == ["discover"]:
            return {"id": "disc_1", "system": "Bank", "endpoint": "https://api.bank.test"}
        if parts[1:2] == ["discoveries"]:
            return page([{"name": "search_customers", "method": "GET"}, {"name": "place_hold", "method": "POST"}])
        if len(parts) == 1 and method == "GET":
            return page(self.modules)
        if len(parts) == 1:
            self.modules.append(bank_module(f"mod_{len(self.modules)}", "draft"))
            return self.modules[-1]
        module = next(m for m in self.modules if m["id"] == parts[1])
        if method == "GET":
            return module
        if module["status"] == "in_review":  # as tools-service answers any change, or a second request, meanwhile
            raise Answer(409, "conflict")
        if parts[-1] == "reviews":
            module["status"] = "in_review"
            module["versions"][-1] |= {"status": "in_review", "reviewId": f"rev_{module['id']}"}
        else:
            next(o for o in module["operations"] if o["id"] == parts[3]).update(body)
        return module


def bank_module(module_id: str, status: str) -> dict[str, Any]:
    """The team's copy of the bank system as an earlier run left it: made, and perhaps sent for review."""
    version = {"version": "1.0.0", "status": status} | ({"reviewId": "rev_0"} if status == "in_review" else {})
    operations = [{"id": "op_1", "name": "search_customers"}, {"id": "op_2", "name": "place_hold"}]
    return {
        "id": module_id,
        "name": sample_team.BANK_MODULE,
        "status": status,
        "endpoint": "https://api.bank.test",
        "operations": operations,
        "versions": [version],
    }


@pytest.fixture
def install() -> Iterator[tuple[Install, dict[str, str]]]:
    """The fake install and the address of each of its services."""
    state = Install()

    class Handler(BaseHTTPRequestHandler):
        def reply(self) -> None:
            url = urlsplit(self.path)
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            who = (self.headers.get("Authorization") or "").removeprefix("Bearer tok:") or None
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            try:
                found = state.answer(self.command, url.path, query, json.loads(raw or b"{}"), who)
                status, body = 200, {"success": True, "data": found}
            except Answer as refused:
                error = {"code": refused.code, "message": refused.code}
                status, body = refused.status, {"success": False, "error": error}
            sent = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(sent)))
            self.end_headers()
            self.wfile.write(sent)

        do_GET = do_POST = do_PATCH = reply  # noqa: N815 - the server's own names

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield state, dict.fromkeys(sample_team.SERVICES, f"http://127.0.0.1:{server.server_address[1]}")
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _own_clock_and_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Waiting costs no time: a sleep moves the clock, and each look at it a little, so a wait that never ends ends."""
    now = [1000.0]

    def monotonic() -> float:
        now[0] += 0.01
        return now[0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(time, "monotonic", monotonic)
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(sample_team, "FAILED", [])


def as_admin(urls: dict[str, str], team: str = SECURITY) -> sample_team.Session:
    return sample_team.Session(urls, f"tok:{ADMIN}", ADMIN, team, ADMIN_PASSWORD)


def said(out: str, state: str) -> list[str]:
    """What each line that starts with `state` says after it."""
    return [line[len(state) :].strip() for line in out.splitlines() if line.split(" ", 1)[0] == state]


# ── The second person ────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def people(tmp_path: Path) -> Path:
    """The file an earlier setup saved its second person in."""
    path = tmp_path / "people.env"
    path.write_text(f"APPROVER_EMAIL={APPROVER}\nAPPROVER_PASSWORD={SAVED_PASSWORD}\n")
    path.chmod(0o600)
    return path


def second_person(urls: dict[str, str], people: Path) -> tuple[str, str]:
    return importlib.import_module("mailbox_demo").second_person(as_admin(urls), people)


def test_a_saved_approver_the_database_no_longer_knows_is_invited_again(
    install: tuple[Install, dict[str, str]], people: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    email, password = second_person(urls, people)
    assert (email, password) == (APPROVER, SAVED_PASSWORD)
    assert sample_team.sign_in(urls, email, password).token == f"tok:{APPROVER}"
    assert (state.members[APPROVER]["role"], state.members[APPROVER]["status"]) == ("approver", "active")
    out = capsys.readouterr().out
    assert [line for line in said(out, "MADE") if APPROVER in line], out


@pytest.mark.parametrize("on_the_team", [False, True], ids=["account-only", "already-a-member"])
def test_a_saved_address_with_another_password_gives_way_to_a_new_person_kept_in_the_file(
    install: tuple[Install, dict[str, str]], people: Path, capsys: pytest.CaptureFixture[str], on_the_team: bool
) -> None:
    state, urls = install
    state.accounts[APPROVER] = "changed-since"
    if on_the_team:
        state.members[APPROVER] = {"id": "mem_9", "email": APPROVER, "role": "approver", "status": "active"}
    email, password = second_person(urls, people)
    assert re.fullmatch(r"approver-[0-9a-f]{6}@bank\.example", email), email
    assert sample_team.sign_in(urls, email, password).token == f"tok:{email}"
    kept = sample_team.read_env(people)
    assert (kept["APPROVER_EMAIL"], kept["APPROVER_PASSWORD"]) == (email, password)
    assert stat.S_IMODE(people.stat().st_mode) == 0o600
    shown = capsys.readouterr()
    assert [line for line in said(shown.out, "FIXED") if email in line], shown.out
    assert not [p for p in (password, SAVED_PASSWORD) if p in shown.out + shown.err], "a password was printed"


@pytest.mark.parametrize("locked", [False, True], ids=["wrong-password", "locked"])
def test_a_wrong_saved_password_is_tried_once_and_a_locked_person_stops_the_setup(
    install: tuple[Install, dict[str, str]], people: Path, locked: bool
) -> None:
    """Five tries lock a person out for 15 minutes, so a second one brings the lock nearer and never helps."""
    state, urls = install
    state.accounts[APPROVER] = "changed-since"
    if locked:
        state.locked.add(APPROVER)
        with pytest.raises(SystemExit, match=rf"(?s)(?=.*{re.escape(APPROVER)})(?=.*locked)"):
            second_person(urls, people)
        assert state.invites == {}, "a locked person was replaced"
    else:
        second_person(urls, people)
    assert state.sign_ins.count(APPROVER) == 1, state.sign_ins


# ── A second run ─────────────────────────────────────────────────────────────────────────────────────────────────


def mailbox_at(imap: str, smtp: str) -> dict[str, Any]:
    """The team's mailbox as the installer connects one, on these hosts."""
    (imap_host, imap_port), (smtp_host, smtp_port) = sample_team.hostport(imap), sample_team.hostport(smtp)
    reads = {"imapHost": imap_host, "imapPort": imap_port, "imapTls": True, "passwordSecret": SECRET}
    sends = {"smtpHost": smtp_host, "smtpPort": smtp_port, "smtpStarttls": True, "senderSecret": SECRET}
    box = {"id": "mbx_0", "teamId": TEAM, "name": "Legal orders", "address": MAILBOX, "provider": "imap"}
    return {**box, **reads, **sends, "sender": "smtp", "fromAddress": MAILBOX, "paused": False}


def ensure_mailbox(urls: dict[str, str], env: dict[str, str], **how: Any) -> None:
    sample_team.ensure_mailbox(as_admin(urls), as_admin(urls, TEAM), env, dict(MAILBOX_SPEC), **how)


def test_a_mailbox_on_a_moved_mail_server_is_corrected_once_and_never_connected_twice(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    state.secrets[SECRET] = MAIL_PASSWORD
    state.mailboxes = [mailbox_at("mail.old.test:993", "mail.old.test:587")]
    ensure_mailbox(urls, {})
    assert state.mailboxes == [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    out = capsys.readouterr().out
    assert [line for line in said(out, "FIXED") if MAILBOX in line], out
    state.writes.clear()
    ensure_mailbox(urls, {})
    out = capsys.readouterr().out
    assert state.writes == [] and {line.split(" ", 1)[0] for line in out.splitlines()} == {"FOUND"}, out


@pytest.mark.parametrize("left", ["draft", "in_review"])
def test_a_half_made_bank_module_is_finished_and_not_made_a_second_time(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str], left: str
) -> None:
    """An earlier run stopped after it made the module, or after it asked for the review."""
    state, urls = install
    state.modules = [bank_module("mod_0", left)]
    sample_team.ensure_bank_module(as_admin(urls, TEAM), as_admin(urls))
    out = capsys.readouterr().out
    assert [(m["id"], m["status"]) for m in state.modules] == [("mod_0", "published")], out
    assert said(out, "FAIL") == [], out


def test_workflow_and_document_type_ids_come_from_the_teams_name() -> None:
    """A database that was emptied gives the team made again another id. Its records keep theirs, so links and the
    saved ids of a demo stay true, and a later run finds what the first one made."""
    spec = sample_team.team_spec("Court Order Desk")
    assert [k["id"] for k in spec["documentTypes"]] == ["court_order_desk_legal_notice"]
    ids = {w["key"]: w["id"] for w in spec["workflows"]}
    assert ids["levy_mail"] == "court_order_desk_levy_mail_intake"
    assert ids["levy_reply_document"] == "court_order_desk_levy_reply_document"
    assert all(i.startswith("court_order_desk_") for i in ids.values()), ids
    [mail] = [w for w in spec["workflows"] if w["key"] == "levy_mail"]
    assert mail["workflows"] == {"mail_document": ids["levy_reply_document"]}
    assert all(s["name"].startswith("Court Order Desk: ") for s in spec["skills"])


# ── The mailbox password ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_stored_mailbox_password_that_no_longer_signs_in_is_replaced_by_the_one_given(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    state.secrets[SECRET] = "old-mailbox-pw"
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": MAIL_PASSWORD})
    shown = capsys.readouterr()
    assert state.secrets == {SECRET: MAIL_PASSWORD}, shown.out
    assert said(shown.out, "FIXED") and said(shown.out, "FAIL") == [], shown.out
    assert MAIL_PASSWORD not in shown.out + shown.err


def test_a_mailbox_password_nobody_gave_is_asked_for_by_name_and_never_made_up(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    ensure_mailbox(urls, {}, password_required=True)
    out = capsys.readouterr().out
    assert [line for line in said(out, "FAIL") if "OPS_DEMO_MAILBOX_PASSWORD" in line], out
    assert state.secrets == {}


def test_a_working_mailbox_password_is_kept_when_the_mail_server_is_only_out_of_reach(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a failed sign-in says the stored password is wrong; the one given may be the mistaken one."""
    state, urls = install
    state.secrets[SECRET] = MAIL_PASSWORD
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    state.unreachable = "Use the password secret and the allowed host"
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": "another-pw"})
    out = capsys.readouterr().out
    assert [line for line in said(out, "FAIL") if MAILBOX in line], out
    assert state.secrets == {SECRET: MAIL_PASSWORD}, out


@pytest.mark.parametrize(
    "why",
    [
        "tools-service refused test on legal@demo.test: 504 tools-service answered 504: upstream request timeout",
        "command: LOGIN => The server took too long",
        "socket error: EOF",
        "tools-service refused test on legal@demo.test: 503 tools-service is not available",
        "[UNAVAILABLE] Temporary authentication failure",
        "[LIMIT] Login failed: too many connections",
        "",
    ],
    ids=["gateway-time-out", "time-out", "dropped", "service-down", "sign-in-server-down", "too-many", "no-reason"],
)
def test_a_working_mailbox_password_is_kept_when_the_sign_in_fails_for_another_reason(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str], why: str
) -> None:
    state, urls = install
    state.secrets[SECRET] = MAIL_PASSWORD
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    state.at_sign_in = why
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": "another-pw"})
    out = capsys.readouterr().out
    assert state.secrets == {SECRET: MAIL_PASSWORD}, out
    assert [line for line in said(out, "FAIL") if MAILBOX in line and why in line], out


@pytest.mark.parametrize(
    "refusal",
    [
        "[AUTHENTICATIONFAILED] Invalid credentials (Failure)",
        "LOGIN failed.",
        "LOGIN failed. Invalid login/password for user id legal",
        "Login failed: authentication failure",
    ],
)
def test_a_password_the_mail_server_refuses_in_its_own_words_is_replaced(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str], refusal: str
) -> None:
    state, urls = install
    state.secrets[SECRET] = "old-mailbox-pw"
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    state.refusal = refusal
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": MAIL_PASSWORD})
    assert state.secrets == {SECRET: MAIL_PASSWORD}, capsys.readouterr().out


@pytest.mark.parametrize(("stored", "works"), [(MAIL_PASSWORD, True), ("wrong-pw", False)], ids=["works", "refused"])
def test_a_connected_mailbox_is_tested_and_left_as_it_is_without_the_levy_story(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str], stored: str, works: bool
) -> None:
    """Another server and paused: `--no-levy` changes none of it, and says so when the mailbox cannot be opened."""
    state, urls = install
    state.secrets[SECRET] = stored
    connected = mailbox_at("mail.old.test:993", "mail.old.test:587") | {"paused": True}
    state.mailboxes = [dict(connected)]
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": MAIL_PASSWORD}, keep=True)
    out = capsys.readouterr().out
    assert state.writes == [] and state.mailboxes == [connected] and state.secrets == {SECRET: stored}, out
    failed = [line for line in said(out, "FAIL") if MAILBOX in line and "Channels > Email" in line]
    assert (len(failed), len(sample_team.FAILED)) == ((0, 0) if works else (1, 1)), out
    assert [line for line in said(out, "FOUND") if MAILBOX in line and "left as it is" in line] or not works, out


def test_a_moved_and_resumed_mailbox_is_named_with_what_it_was(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    state.secrets[SECRET] = MAIL_PASSWORD
    state.mailboxes = [mailbox_at("mail.old.test:993", "mail.demo.test:587") | {"paused": True}]
    ensure_mailbox(urls, {})
    fixed = " ".join(said(capsys.readouterr().out, "FIXED"))
    assert "imapHost mail.old.test to mail.demo.test" in fixed, fixed
    assert "smtpPort 587 to 465" in fixed, fixed
    assert "was paused" in fixed, fixed


@pytest.mark.parametrize(
    "by_hand",
    [{"passwordSecret": "OWN_MAILBOX_PASSWORD", "senderSecret": "OWN_MAILBOX_PASSWORD"}, {"sender": "graph"}],
    ids=["another-secret", "another-sender"],
)
def test_a_mailbox_connected_by_hand_on_the_same_servers_is_left_as_it_is(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str], by_hand: dict[str, str]
) -> None:
    state, urls = install
    state.secrets = {SECRET: MAIL_PASSWORD, "OWN_MAILBOX_PASSWORD": MAIL_PASSWORD}
    connected = mailbox_at("mail.demo.test:993", "mail.demo.test:465") | by_hand
    state.mailboxes = [dict(connected)]
    ensure_mailbox(urls, {})
    out = capsys.readouterr().out
    assert [w for w in state.writes if w.startswith("PATCH")] == [], out
    assert state.mailboxes == [connected]
    assert [line for line in said(out, "FOUND") if line.startswith(f"mailbox {MAILBOX}:")], out


# ── A mailbox nobody reads ───────────────────────────────────────────────────────────────────────────────────────

# A listener the mailbox refused reads it again only once the mailbox's record changes.
MAILBOX_PATCH = "PATCH /v1/channels/mailboxes/mbx_0"


def test_a_mailbox_whose_refused_password_was_replaced_is_changed_once_so_it_is_read_again(
    install: tuple[Install, dict[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    state, urls = install
    state.secrets[SECRET] = "old-mailbox-pw"
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465")]
    ensure_mailbox(urls, {"OPS_DEMO_MAILBOX_PASSWORD": MAIL_PASSWORD})
    out = capsys.readouterr().out
    rotated = state.writes.index(f"POST /v1/secrets/{SECRET}/rotate")
    assert [w for w in state.writes[rotated:] if w.startswith("PATCH")] == [MAILBOX_PATCH], state.writes
    assert said(out, "FIXED") and said(out, "FAIL") == [], out


@pytest.mark.parametrize(
    ("read_ago_s", "watched", "changed"),
    [(600, True, True), (20, True, False), (None, False, False)],
    ids=["not-read-for-10-minutes", "read-just-now", "watched-by-no-workflow"],
)
def test_a_working_mailbox_is_changed_only_when_its_live_workflow_stopped_getting_mail(
    install: tuple[Install, dict[str, str]],
    capsys: pytest.CaptureFixture[str],
    read_ago_s: int | None,
    watched: bool,
    changed: bool,
) -> None:
    state, urls = install
    state.secrets[SECRET] = MAIL_PASSWORD
    read_at = None
    if read_ago_s is not None:
        read_at = (datetime.now(UTC) - timedelta(seconds=read_ago_s)).isoformat().replace("+00:00", "Z")
    view = {"lastReadAt": read_at, "workflows": [{"id": "w", "name": "Intake", "version": 1}] if watched else []}
    state.mailboxes = [mailbox_at("mail.demo.test:993", "mail.demo.test:465") | view]
    ensure_mailbox(urls, {})
    out = capsys.readouterr().out
    assert [w for w in state.writes if w.startswith("PATCH")] == ([MAILBOX_PATCH] if changed else []), out
    assert bool([line for line in said(out, "FIXED") if MAILBOX in line]) is changed, out


# ── The command ──────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "admin_file",
    [f"OPS_BOOTSTRAP_ADMIN_EMAIL={ADMIN}\n", ""],
    ids=["the-install-does-not-answer", "no-admin-email"],
)
def test_the_command_ends_with_a_failed_admin_step_and_status_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], admin_file: str
) -> None:
    demo = importlib.import_module("mailbox_demo")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = str(s.getsockname()[1])
    admin_env = tmp_path / "admin.env"
    admin_env.write_text(f"{admin_file}OPS_BOOTSTRAP_ADMIN_PASSWORD={ADMIN_PASSWORD}\n")
    # A local origin that does not answer falls back to each service's own port, where a developer's stack may be.
    monkeypatch.setenv("OPS_PLATFORM_PORT", closed)
    monkeypatch.setenv("OPS_RUN_DIR", str(tmp_path))
    where = ["--origin", f"http://127.0.0.1:{closed}", "--bank", "https://api.bank.test"]
    files = ["--admin-env", str(admin_env), "--people", str(tmp_path / "people.env")]
    monkeypatch.setattr(sys, "argv", ["mailbox_demo.py", "setup", *where, *files])
    status = demo.main()
    out = capsys.readouterr().out
    assert [line.split(":")[0] for line in said(out, "FAIL")] == ["admin"], out
    assert status == 1


@pytest.mark.parametrize(
    ("env", "command", "mode", "mailbox", "missing"),
    [
        ("staging", "setup", None, None, True),
        ("local", "run", "mail", None, True),
        ("staging", "run", "upload", None, False),
        ("local", "setup", None, None, False),
        ("staging", "setup", None, MAILBOX, False),
        ("staging", "run", "mail", MAILBOX, False),
    ],
)
def test_a_demo_that_needs_a_mailbox_is_not_green_without_one(
    env: str, command: str, mode: str | None, mailbox: str | None, missing: bool
) -> None:
    assert importlib.import_module("mailbox_demo").missing_mailbox(env, command, mode, mailbox) is missing


def test_a_notice_is_not_sent_from_the_mailbox_it_is_sent_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The mailbox's own copies of the answers would pass for answers that arrived."""
    demo = importlib.import_module("mailbox_demo")
    servers = {"OPS_DEMO_IMAP": "mail.demo.test:993", "OPS_DEMO_REPLY_SMTP": "mail.demo.test:465"}
    sender = {"OPS_DEMO_SENDER": MAILBOX.title(), "OPS_DEMO_SENDER_PASSWORD": MAIL_PASSWORD}
    place = demo.Place(
        env="staging",
        origin="https://demo.test",
        admin_env=tmp_path / "admin.env",
        people=tmp_path / "people.env",
        bank="https://api.bank.test",
        bank_keys={},
        mail={"OPS_DEMO_MAILBOX": MAILBOX, **servers, **sender},
        ranges=[],
    )
    with pytest.raises(demo.Halted):
        demo.sending_box(place)
    out = capsys.readouterr().out
    assert [line for line in said(out, "FAIL") if "OPS_DEMO_SENDER" in line], out


# ── The walk ─────────────────────────────────────────────────────────────────────────────────────────────────────

STEPS = (
    "notice sent",
    "intake started",
    "document read",
    "bank lookup",
    "case per debtor",
    "human task",
    "bank hold",
    "hold at the bank",
    "reply",
)
SENDER, SUBJECT = "clerk@court.example", "Notice of garnishment 7f3a"
HELD, UNKNOWN, ACCOUNT = "Marcus Bell", "Priya Natarajan", "CHQ-2219"
THANKS = "We received your notice and are working on it."


def ran(node: str, output: Any, error: str | None = None) -> dict[str, Any]:
    return {"nodeId": node, "status": "failed" if error else "succeeded", "output": output, "error": error}


class Notice:
    """One notice naming a customer and a stranger to the bank, as the walk sees it (court_order_walk's `Story`). Its
    runs move when a person decides, as the engine's do. `broken` names the one step that does not work."""

    sender = SENDER
    mailbox = MAILBOX
    wait_s = 30.0

    def __init__(self, mode: str, mail: Any, broken: str | None = None) -> None:
        self.mode, self.broken, self.mail_type = mode, broken, mail
        self.mails: list[Any] = [mail(MAILBOX, f"Re: {SUBJECT}", THANKS)] if mode == "mail" else []
        # A hold an earlier notice left on the account: never proof of this one's.
        self.holds: list[dict[str, Any]] = [{"id": "HLD-old", "amount": 25.0, "reason": "GARN-1"}]
        self.runs: dict[str, dict[str, Any]] = {}
        self._start()

    def _run(self, run_id: str, steps: list[dict[str, Any]], **more: Any) -> None:
        self.runs[run_id] = {
            "id": run_id,
            "workflowId": f"wf_{run_id}",
            "status": "succeeded",
            "outcome": None,
            "waiting": None,
            "input": {"from": SENDER, "subject": SUBJECT, "mailbox": MAILBOX if self.mode == "mail" else ""},
            "steps": steps,
        } | more

    def _start(self) -> None:
        records = [
            {"values": {"name": name, "case_no": "GARN-7", "amount": 1200.0, "ssn_last4": "4471"}}
            for name in (HELD, UNKNOWN)
        ]
        self._run(
            "intake", [ran("each", {"runs": [{"runId": "doc", "label": "notice.pdf"}]})], outcome="documents_read"
        )
        if self.broken == "document read":
            self._run("doc", [ran("read", None, "the file could not be read")], outcome="needs_manual_read")
            return
        started = {"runs": [{"runId": rid, "label": n} for rid, n in (("p1", HELD), ("p2", UNKNOWN))]}
        steps = [ran("read", {"records": records})]
        if self.mode == "mail":
            steps += [ran("ack", {"status": "sent"}), ran("each", started)]
            self._run("doc", steps, outcome="answering")
        else:
            self._run("doc", [*steps, ran("open", started)], outcome="cases_opened")
        for run_id, record in zip(("p1", "p2"), records, strict=True):
            self._person(run_id, record["values"])

    def _person(self, run_id: str, record: dict[str, Any]) -> None:
        about = {"input": {"record": record, "from": SENDER, "mailbox": MAILBOX}}
        if self.broken == "bank lookup":
            down = [ran("search", None, "api.bank.test could not be reached")]
            self._run(run_id, down, status="failed", outcome="lookup_failed", **about)
            return
        mail, case = self.mode == "mail", {"caseId": f"case_{run_id}"}
        if run_id == "p2":
            steps = [
                ran("search", []),
                ran("match", {"match": None}),
                ran("case_none" if mail else "case_unmatched", case),
            ]
            self._run(run_id, steps, status="waiting_review", waiting={"node": "ask_none" if mail else "find"}, **about)
            return
        customer, account = {"id": "CUS-1001", "name": HELD}, {"id": ACCOUNT, "balance": 2140.55, "holds": []}
        steps = [ran("search", [customer]), ran("match", {"match": customer}), ran("case", case)]
        steps.append(ran("accounts", [account]))
        if mail:
            steps += [ran("calc", {"accountId": ACCOUNT, "holdAmount": 1200.0}), ran("checked", {"ok": True})]
        self._run(run_id, steps, status="waiting_review", waiting={"node": "review"}, **about)

    # What the walk calls.

    def send(self) -> str:
        if self.broken == "notice sent":
            raise ConnectionRefusedError("the mail server refused the connection")
        return f"'{SUBJECT}' from {SENDER}"

    def intake(self) -> dict[str, Any] | None:
        return None if self.broken == "intake started" else self.runs["intake"]

    def document(self) -> dict[str, Any] | None:
        return None if self.broken == "intake started" else self.runs["doc"]

    def run(self, run_id: str) -> dict[str, Any]:
        return json.loads(json.dumps(self.runs[run_id]))

    def case(self, case_id: str) -> dict[str, Any] | None:
        if self.broken == "case per debtor" and case_id == "case_p2":
            return None
        ended = self.runs[case_id.removeprefix("case_")]["status"] == "succeeded"
        customer = "CUS-1001" if case_id == "case_p1" else None
        return {"id": case_id, "subject": SUBJECT, "customerId": customer, "status": "resolved" if ended else "open"}

    def decide(self, run_id: str, body: dict[str, Any]) -> None:
        if self.broken == "human task":
            asked = httpx.Request("POST", f"http://agents.invalid/reviews/{run_id}/decision")
            raise sample_team.Refused(httpx.Response(403, json={"error": {"code": "forbidden"}}, request=asked))
        run = self.runs[run_id]
        node = (run["waiting"] or {}).get("node")
        if node == "review" and body["decision"] == "hold":
            if self.broken == "bank hold":  # the bank refuses it, and the run asks the person again
                run["steps"].append(ran("hold", {"detail": "exceeds the available balance"}, "refused"))
                return
            hold = {"id": "HLD-new", "amount": 1200.0, "reason": "GARN-7"}
            run["steps"].append(ran("hold", hold))
            if self.broken != "hold at the bank":
                self.holds.append(hold)
            if self.mode == "mail":
                run["waiting"] = {"node": "ask_held"}
            else:
                self._end(run, "held")
        elif node == "ask_held" and body["decision"] == "approved":
            self._reply(run, "reply_held", "The hold has been applied.", "held")
        elif node == "ask_none" and body["decision"] == "approved":
            text = f"Harbor & Pine Bank holds no account for {UNKNOWN}, named in GARN-7, so no funds are held."
            self._reply(run, "reply_none", text, "no_account")
        elif node == "find" and body["decision"] == "not_ours":
            self._end(run, "not_ours")
        else:
            raise AssertionError(f"{run_id} at {node} was decided {body}")

    def _reply(self, run: dict[str, Any], node: str, text: str, outcome: str) -> None:
        run["steps"].append(ran(node, {"status": "sent"}))
        self.mails.append(self.mail_type(MAILBOX, f"Re: {SUBJECT}", text))
        self._end(run, outcome)

    def _end(self, run: dict[str, Any], outcome: str) -> None:
        run.update(status="succeeded", outcome=outcome, waiting=None)

    def bank_account(self, account_id: str) -> dict[str, Any] | None:
        if self.broken == "bank lookup":
            return None
        return {"id": account_id, "balance": 2140.55, "holds": list(self.holds) if account_id == ACCOUNT else []}

    def inbox(self) -> list[Any]:
        return list(self.mails)


def walked(story: Notice, walk: ModuleType, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[tuple[str, ...]]]:
    """The walk's return value and its step lines as (state, step, evidence)."""
    failures = walk.walk(story)
    found = [re.match(r"(PASS|FAIL|SKIP)\s+([^:]+): (.+)", line) for line in capsys.readouterr().out.splitlines()]
    return failures, [m.groups() for m in found if m]


@pytest.mark.parametrize(
    ("mode", "broken"),
    [("mail", None), ("upload", None), *(("mail", step) for step in STEPS[:-1])],
    ids=lambda v: str(v).replace(" ", "-"),
)
def test_the_walk_fails_at_the_broken_step_and_nowhere_else(
    mode: str, broken: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    walk = importlib.import_module("court_order_walk")
    failures, lines = walked(Notice(mode, walk.Mail, broken), walk, capsys)
    at = STEPS.index(broken) if broken else len(STEPS)
    expected = ["PASS" if n < at else "FAIL" if n == at else "SKIP" for n in range(len(STEPS))]
    if mode == "upload":  # nothing arrived by email and there is nobody to answer
        expected[STEPS.index("intake started")] = expected[STEPS.index("reply")] = "SKIP"
    assert [(state, step) for state, step, _ in lines] == list(zip(expected, STEPS, strict=True))
    assert {why for _, _, why in lines[at + 1 :]} <= {"not reached"}, lines
    assert failures == (1 if broken else 0)


@pytest.mark.parametrize("arrived", ["none", "one-missing", "a-bounce-instead"])
def test_a_reply_the_runs_call_sent_but_the_senders_inbox_lacks_fails_the_walk(
    arrived: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The thank-you and one answer per person are three messages; every run here says each was sent."""
    walk = importlib.import_module("court_order_walk")

    class Undelivered(Notice):
        def inbox(self) -> list[Any]:
            if arrived == "none":
                return []
            bounce = walk.Mail("postmaster@court.example", f"Undelivered: Re: {SUBJECT}", "It was not delivered.")
            return [*self.mails[:2], *([bounce] if arrived == "a-bounce-instead" else [])]

    failures, lines = walked(Undelivered("mail", walk.Mail), walk, capsys)
    assert [state for state, _, _ in lines] == ["PASS"] * 8 + ["FAIL"], lines
    _, step, why = lines[-1]
    assert step == "reply" and SENDER in why, lines[-1]
    assert f"{0 if arrived == 'none' else 2} of 3" in why, why
    assert failures == 1


@pytest.mark.parametrize("missing", [HELD, UNKNOWN], ids=["the-held-person", "the-unknown-person"])
def test_one_persons_answer_arriving_twice_does_not_stand_for_the_other_persons(
    missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The inbox holds as many messages as there should be, so counting them proves nothing."""
    walk = importlib.import_module("court_order_walk")

    class Doubled(Notice):
        def inbox(self) -> list[Any]:
            thanks, *answers = self.mails
            twice = [m for m in answers if (UNKNOWN in m.text) == (missing == HELD)]
            return [thanks, *twice, *twice]

    failures, lines = walked(Doubled("mail", walk.Mail), walk, capsys)
    assert [state for state, _, _ in lines] == ["PASS"] * 8 + ["FAIL"], lines
    _, step, why = lines[-1]
    assert step == "reply" and [name for name in (HELD, UNKNOWN) if name in why] == [missing], lines[-1]
    assert failures == 1


@pytest.mark.parametrize(("odd", "at"), [("not-json", "hold at the bank"), ("a-field-short", "bank lookup")])
def test_an_answer_the_walk_cannot_read_fails_the_step_that_asked(
    odd: str, at: str, capsys: pytest.CaptureFixture[str]
) -> None:
    walk = importlib.import_module("court_order_walk")

    class Odd(Notice):
        def bank_account(self, account_id: str) -> dict[str, Any] | None:
            if odd == "not-json":
                return httpx.Response(200, text="<html>Starting</html>").json()
            return super().bank_account(account_id)

        def run(self, run_id: str) -> dict[str, Any]:
            return {"id": run_id} if odd == "a-field-short" and run_id == "p1" else super().run(run_id)

    failures, lines = walked(Odd("mail", walk.Mail), walk, capsys)
    n = STEPS.index(at)
    expected = ["PASS"] * n + ["FAIL"] + ["SKIP"] * (len(STEPS) - n - 1)
    assert [(state, step) for state, step, _ in lines] == list(zip(expected, STEPS, strict=True))
    assert failures == 1


def test_a_bank_that_answers_no_json_does_not_stop_the_run_before_the_walk(
    capsys: pytest.CaptureFixture[str],
) -> None:
    walk = importlib.import_module("court_order_walk")
    page_of_html = httpx.MockTransport(lambda _: httpx.Response(200, text="<html>Starting</html>"))
    with httpx.Client(base_url="https://api.bank.test", transport=page_of_html) as bank:
        walk.release_holds(bank)
    assert "bank stand-in" in capsys.readouterr().out
