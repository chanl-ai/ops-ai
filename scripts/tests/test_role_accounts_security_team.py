"""The Security team's role account on a deployed install (deploy/fly/role_accounts.py, roles team 3), by failure mode:
a routine seed or an older runner secret with no line for the team must neither invite anyone there nor fail the
deploy; the id in the file must be the workspace's own Security team, checked before an invitation and on every check;
a Security member who already holds another role is never changed; the seed holds one Builder, once, at its own
address, and prints neither address nor password; a page sweep enters the team only when the file names it.
The install is a stub at the HTTP edge; the real one is checked by `make roles-check ENV=staging`."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs/usecases/lib"))
import page_staging
from test_role_accounts import TEAM, role_accounts, roles_file

SECURITY = "team_security"
ORDINARY = "team_ordinary"


class Workspace:
    """A platform-service with people (email -> password), members per team and the Security team the workspace names.
    Every change the seed can make is recorded."""

    def __init__(self, security: str = SECURITY) -> None:
        self.security = security
        self.passwords = {"first@x": "admin-pw"}
        self.members: list[dict[str, str]] = []
        self.pending: dict[str, tuple[str, str]] = {}
        self.invited: list[tuple[str, str, str]] = []
        self.role_changes: list[str] = []
        self.deleted: list[str] = []
        ws = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, data: Any) -> None:
                body = json.dumps({"data": data}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def team(self) -> str:
                return self.headers.get("X-Team-Id") or TEAM

            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v1/auth/sign-in":
                    ok = ws.passwords.get(sent["email"]) == sent["password"]
                    return self.reply(200, {"token": sent["email"]}) if ok else self.reply(401, None)
                if self.path == "/v1/settings/teams":
                    return self.reply(201, {"id": "team_made", "name": sent["name"], "status": "active"})
                if self.path == "/v1/settings/members/invite":
                    email = sent["emails"][0]
                    ws.invited.append((email, sent["role"], self.team()))
                    ws.pending[email] = (self.team(), sent["role"])
                    return self.reply(200, {"invites": [{"token": email}]})
                if self.path == "/v1/settings/members/role":
                    ws.role_changes += sent["ids"]
                    return self.reply(200, {})
                if self.path == "/v1/settings/members/delete":
                    ws.deleted += sent["ids"]
                    return self.reply(200, {})
                if self.path.startswith("/v1/invites/"):
                    email = self.path.split("/")[3]
                    team, role = ws.pending.pop(email)
                    ws.passwords[email] = sent["password"]
                    ws.join(email, role, team, sent["password"])
                    return self.reply(200, {})
                self.reply(404, None)

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                if path == "/v1/settings/teams":
                    return self.reply(200, [])
                if path == "/v1/settings/members":
                    rows = [m for m in ws.members if m["team"] == self.team()]
                    return self.reply(200, {"data": rows, "pagination": {"hasNext": False}})
                if path == "/v1/me":
                    email = self.headers["Authorization"].removeprefix("Bearer ")
                    teams = [{"id": m["team"], "role": m["role"]} for m in ws.members if m["email"] == email]
                    return self.reply(200, {"teams": teams, "securityTeamId": ws.security})
                self.reply(404, None)

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def join(self, email: str, role: str, team: str, password: str = "pw") -> None:
        self.passwords[email] = password
        self.members.append({"id": f"{email}@{team}", "email": email, "role": role, "status": "active", "team": team})

    def into(self, team: str) -> list[tuple[str, str, str]]:
        return [i for i in self.invited if i[2] == team]


def world(tmp: Path, monkeypatch: pytest.MonkeyPatch, lines: str = "") -> Workspace:
    """A workspace whose roles team 1 holds each role's account, and a roles file with those lines plus `lines`."""
    ws = Workspace()
    for role in role_accounts.ROLES:
        ws.join(f"{role}@x", role, TEAM)
    roles_file(tmp, monkeypatch, dict.fromkeys(role_accounts.ROLES, "pw"))
    with (tmp / "staging-roles.env").open("a") as f:
        f.write(lines)
    (tmp / "admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    return ws


def test_a_routine_seed_with_no_security_team_line_invites_nobody_there_and_both_steps_skip_the_team(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # make seed-roles always passes --generate, and every staging screen walk runs it first.
    ws = world(tmp_path, monkeypatch)

    seed_failed = role_accounts.seed(ws.origin, tmp_path / "admin.env", generate=True)
    seeded = capsys.readouterr().out
    check_failed = role_accounts.check(ws.origin, dev=False)
    checked = capsys.readouterr().out

    assert (seed_failed, check_failed) == (0, 0)
    assert "SKIP team 3" in seeded and "SKIP team 3" in checked
    assert ws.into(SECURITY) == []


def test_with_the_security_team_id_typed_the_seed_invites_one_builder_into_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = world(tmp_path, monkeypatch, f"STG_ROLES_TEAM_3={SECURITY}\n")
    path = tmp_path / "staging-roles.env"

    assert role_accounts.seed(ws.origin, tmp_path / "admin.env", generate=True) == 0
    written = path.read_bytes()
    values = role_accounts.read_env(path)
    out = capsys.readouterr().out

    # Builder only: an Admin in the Security team holds the Security admin cells (egress, any team's secrets).
    assert [(role, team) for _, role, team in ws.into(SECURITY)] == [("builder", SECURITY)]
    # Its own address: one person in two teams would make every cross-team check pass for nothing.
    others = {v for k, v in values.items() if k.endswith("_EMAIL") and not k.startswith("STG_ROLE3_")}
    assert values["STG_ROLE3_BUILDER_EMAIL"] not in others
    assert path.stat().st_mode & 0o777 == 0o600
    assert not [v for k, v in values.items() if k.endswith(("_EMAIL", "_PASSWORD")) and v in out]

    made = list(ws.invited)
    assert role_accounts.seed(ws.origin, tmp_path / "admin.env", generate=True) == 0

    assert ws.invited == made and path.read_bytes() == written


def test_an_id_that_is_not_the_workspace_security_team_is_refused_before_any_invitation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = world(tmp_path, monkeypatch, f"STG_ROLES_TEAM_3={ORDINARY}\n")

    failed = role_accounts.seed(ws.origin, tmp_path / "admin.env", generate=True)

    out = capsys.readouterr().out
    assert failed > 0
    assert f"FAIL team 3: STG_ROLES_TEAM_3 ({ORDINARY})" in out and "Security team" in out
    assert ws.into(ORDINARY) == []
    assert "STG_ROLE3_BUILDER_EMAIL" not in (tmp_path / "staging-roles.env").read_text()


def test_a_security_member_who_holds_another_role_is_left_as_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The file names a Security admin's address for the Builder account: the seed must not demote that person.
    ws = world(
        tmp_path,
        monkeypatch,
        f"STG_ROLES_TEAM_3={SECURITY}\nSTG_ROLE3_BUILDER_EMAIL=lead@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
    )
    ws.join("lead@x", "admin", SECURITY)

    failed = role_accounts.seed(ws.origin, tmp_path / "admin.env", generate=False)

    out = capsys.readouterr().out
    assert failed == 1
    assert "FAIL role builder (team 3)" in out and "STG_ROLE3_BUILDER_EMAIL" in out and "lead@x" not in out
    assert (ws.role_changes, ws.deleted, ws.into(SECURITY)) == ([], [], [])
    assert [m["role"] for m in ws.members if m["email"] == "lead@x"] == ["admin"]


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (
            f"STG_ROLES_TEAM_3={SECURITY}\nSTG_ROLE3_BUILDER_EMAIL=sec@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
            "ok role builder (team 3) signs in and holds it",
        ),
        (
            f"STG_ROLES_TEAM_3={SECURITY}\nSTG_ROLE3_BUILDER_EMAIL=viewer@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
            f"FAIL role builder (team 3): signed in, but holds viewer in {SECURITY}, not builder; "
            "fix: make seed-roles ENV=staging",
        ),
        (
            f"STG_ROLES_TEAM_3={SECURITY}\n",
            "FAIL role builder (team 3): no account (or no STG_ROLES_TEAM_3) in",
        ),
        (
            f"STG_ROLES_TEAM_3={ORDINARY}\nSTG_ROLE3_BUILDER_EMAIL=other@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
            f"FAIL role builder (team 3): {ORDINARY} is not this workspace's Security team",
        ),
    ],
    ids=["holds the role", "holds another role", "no account", "not the Security team"],
)
def test_the_check_signs_in_as_the_security_team_account_and_fails_with_its_fix(
    lines: str, expected: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = world(tmp_path, monkeypatch, lines)
    ws.join("sec@x", "builder", SECURITY)
    ws.join("viewer@x", "viewer", SECURITY)
    ws.join("other@x", "builder", ORDINARY)

    role_accounts.check(ws.origin, dev=False)

    team_3 = [line for line in capsys.readouterr().out.splitlines() if "(team 3)" in line]
    assert len(team_3) == 1 and team_3[0].startswith(expected), team_3


@pytest.mark.parametrize(
    ("configured", "swept"),
    [({}, [1]), ({"STG_ROLES_TEAM_3": SECURITY}, [1, 3])],
    ids=["no team 3 line", "team 3 line"],
)
def test_the_page_sweep_enters_the_security_team_only_when_the_file_names_it(
    configured: dict[str, str], swept: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[int] = []
    accounts = SimpleNamespace(read_env=lambda _p: configured, roles_file=lambda: "x", TEAMS=role_accounts.TEAMS)
    monkeypatch.setattr(page_staging.h, "BASE_URL", "https://ops-stg.fly.dev")
    monkeypatch.setattr(page_staging.h, "OPS_ENV", "staging")
    monkeypatch.setenv(page_staging.h.STAGING_HOST_VAR, "ops-stg.fly.dev")
    monkeypatch.setattr(page_staging.h, "role_accounts", lambda: accounts)
    monkeypatch.setattr(page_staging.h, "sign_in_again", lambda role, team=1: None)
    monkeypatch.setattr(page_staging, "_sweep_team", lambda prefix, n: order.append(n))

    page_staging.sweep("uc12345678")

    assert order == swept
