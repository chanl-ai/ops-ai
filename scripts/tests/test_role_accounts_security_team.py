"""The Security team's role account on a deployed install (deploy/fly/role_accounts.py, roles team 3), by failure mode:
a runner's older secret has no line for the team and the deploy must still pass; the seed makes the account once,
holds only Builder (an Admin there is a Security admin), gives it its own address, never prints it and never makes the
team; the check fails on an account that holds another role or is missing, naming the fix.
The install is a stub at the HTTP edge; the real one is checked by `make roles-check ENV=staging`."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_role_accounts import Install, role_accounts, roles_file

SECURITY = "team_security"


def admin_env(tmp: Path) -> Path:
    path = tmp / "admin.env"
    path.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    return path


def test_a_file_with_no_security_team_line_skips_the_team_in_the_seed_and_the_check_and_invites_nobody_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A runner's STAGING_ROLES_ENV secret predates the team: make stg-deploy runs both and fails on any FAIL line.
    install = Install({"first@x": ("admin-pw", "admin"), **{f"{r}@x": ("pw", r) for r in role_accounts.ROLES}})
    roles_file(tmp_path, monkeypatch, dict.fromkeys(role_accounts.ROLES, "pw"))

    seed_failed = role_accounts.seed(install.origin, admin_env(tmp_path), generate=False)
    seeded = capsys.readouterr().out
    check_failed = role_accounts.check(install.origin, dev=False)
    checked = capsys.readouterr().out

    assert (seed_failed, check_failed) == (0, 0)
    assert "SKIP team 3" in seeded and "SKIP team 3" in checked
    assert [m for m in install.members if m["team"] == SECURITY] == []


def test_generate_invites_one_builder_into_the_security_team_once_and_makes_no_team(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    path = tmp_path / "staging-roles.env"

    assert role_accounts.seed(install.origin, admin_env(tmp_path), generate=True) == 0
    written = path.read_bytes()
    values = role_accounts.read_env(path)
    made = list(install.invited)

    assert values["STG_ROLES_TEAM_3"] == SECURITY
    # Builder only: an Admin in the Security team holds the Security admin cells (egress, any team's secrets).
    assert [m["role"] for m in install.members if m["team"] == SECURITY] == ["builder"]
    # Its own address: one person in two teams would make every cross-team check pass for nothing.
    others = {v for k, v in values.items() if k.endswith("_EMAIL") and not k.startswith("STG_ROLE3_")}
    assert values["STG_ROLE3_BUILDER_EMAIL"] not in others
    # The Security team is the install's own; only "Roles team 2" is made by name.
    assert install.team_posts == ["Roles team 2"]
    out = capsys.readouterr().out
    assert path.stat().st_mode & 0o777 == 0o600
    assert not [v for k, v in values.items() if k.endswith(("_EMAIL", "_PASSWORD")) and v in out]

    assert role_accounts.seed(install.origin, admin_env(tmp_path), generate=True) == 0

    assert install.invited == made and path.read_bytes() == written


class SecurityInstall:
    """A platform-service that signs in `people` (email -> password, role held in team_security) and answers /v1/me."""

    def __init__(self, people: dict[str, tuple[str, str]]) -> None:
        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, data: Any) -> None:
                body = json.dumps({"data": data}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                known = people.get(sent["email"])
                if known and known[0] == sent["password"]:
                    return self.reply(200, {"token": sent["email"]})
                self.reply(401, None)

            def do_GET(self) -> None:
                email = self.headers["Authorization"].removeprefix("Bearer ")
                self.reply(200, {"teams": [{"id": SECURITY, "role": people[email][1]}]})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (
            "STG_ROLE3_BUILDER_EMAIL=sec@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
            "ok role builder (team 3) signs in and holds it",
        ),
        (
            "STG_ROLE3_BUILDER_EMAIL=viewer@x\nSTG_ROLE3_BUILDER_PASSWORD=pw\n",
            "FAIL role builder (team 3): signed in, but holds viewer in team_security, not builder; "
            "fix: make seed-roles ENV=staging",
        ),
        (
            "",
            "FAIL role builder (team 3): no account (or no STG_ROLES_TEAM",
        ),
    ],
    ids=["holds the role", "holds another role", "no account"],
)
def test_the_check_signs_in_as_the_security_team_account_and_fails_with_its_fix(
    lines: str, expected: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = SecurityInstall({"sec@x": ("pw", "builder"), "viewer@x": ("pw", "viewer")})
    (tmp_path / "staging-roles.env").write_text(f"STG_ROLES_TEAM_3={SECURITY}\n{lines}")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))

    role_accounts.check(install.origin, dev=False)

    team_3 = [line for line in capsys.readouterr().out.splitlines() if "(team 3)" in line]
    assert len(team_3) == 1 and team_3[0].startswith(expected), team_3
