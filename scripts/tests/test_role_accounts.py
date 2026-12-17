"""Role accounts on a deployed install (deploy/fly/role_accounts.py, scripts/api_as.py), by failure mode: an account
that cannot sign in passes the deploy; a role with no account is skipped quietly; an account holding another role
counts as that role; `make api ENV=staging AS=<role>` has no account to use or refuses without naming the fix; the
seed invites a person who is already a member, skips one who is not, invents an account on a runner, or prints an
address into a public deploy log.
The install is a stub at the HTTP edge; the real one is checked by `make roles-check ENV=staging`."""

from __future__ import annotations

import importlib.util
import json
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEAM = "team_demo"


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


role_accounts = load("role_accounts", ROOT / "deploy" / "fly" / "role_accounts.py")


class Install:
    """A platform-service that knows `people` (email -> password, role held in TEAM) and records each sign-in."""

    def __init__(self, people: dict[str, tuple[str, str]]) -> None:
        self.people = people
        self.sign_ins: list[str] = []
        self.members: list[dict[str, str]] = []
        self.invited: list[tuple[str, str]] = []
        self.accepted: list[tuple[str, str]] = []
        # The second roles team: made by name, its members kept apart from TEAM's (rows with no "team" are TEAM's).
        self.teams: list[dict[str, str]] = []
        self.team_posts: list[str] = []
        self.pending: dict[str, tuple[str, str]] = {}
        install = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, data: Any) -> None:
                body = json.dumps({"data": data}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def forbidden(self) -> bool:
                """403 team_forbidden (identity/resolve.py) when X-Team-Id names a team the token was issued before."""
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                issued = int(token.split("#")[1]) if "#" in token else len(install.teams)
                later = [t["id"] for t in install.teams[issued:]]
                if self.headers.get("X-Team-Id") in later:
                    self.reply(403, {"code": "team_forbidden"})
                    return True
                return False

            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.startswith("/v1/settings/members") and self.forbidden():
                    return None
                if self.path == "/v1/settings/teams":
                    install.team_posts.append(sent["name"])
                    install.teams.append(
                        {"id": f"team_{len(install.teams) + 2}", "name": sent["name"], "status": "active"}
                    )
                    return self.reply(201, install.teams[-1])
                if self.path == "/v1/settings/members/invite":
                    install.invited.append((sent["emails"][0], sent["role"]))
                    install.pending[sent["emails"][0]] = (self.headers.get("X-Team-Id") or TEAM, sent["role"])
                    return self.reply(200, {"invites": [{"token": sent["emails"][0]}]})
                if self.path.startswith("/v1/invites/"):
                    email = self.path.split("/")[3]
                    install.accepted.append((email, sent["password"]))
                    team, role = install.pending.pop(email)
                    install.members.append(
                        {"id": email, "email": email, "role": role, "status": "active", "team": team}
                    )
                    return self.reply(200, {})
                install.sign_ins.append(sent["email"])
                known = install.people.get(sent["email"])
                if known and known[0] == sent["password"]:
                    # The real token names its teams when it is issued: a team made later is not in it.
                    self.reply(200, {"token": f"{sent['email']}#{len(install.teams)}"})
                else:
                    self.reply(401, None)

            def do_GET(self) -> None:
                if self.path.startswith("/v1/settings/teams"):
                    return self.reply(200, {"data": install.teams})
                if self.path.startswith("/v1/settings/members"):
                    if self.forbidden():
                        return None
                    # Two rows a page, so a member on a later page is found only by a caller that reads every page.
                    page = int(self.path.split("page=")[1].split("&")[0])
                    team = self.headers.get("X-Team-Id") or TEAM
                    mine = [m for m in install.members if m.get("team", TEAM) == team]
                    rows = mine[(page - 1) * 2 : page * 2]
                    return self.reply(200, {"data": rows, "pagination": {"hasNext": page * 2 < len(mine)}})
                email = self.headers["Authorization"].removeprefix("Bearer ").split("#")[0]
                self.reply(200, {"teams": [{"id": TEAM, "role": install.people[email][1]}]})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


def roles_file(tmp: Path, monkeypatch: pytest.MonkeyPatch, roles: dict[str, str]) -> None:
    """staging-roles.env with `<role>@x` / the given password for each role."""
    lines = [f"STG_ROLES_TEAM={TEAM}"]
    for role, password in roles.items():
        lines += [f"STG_ROLE_{role.upper()}_EMAIL={role}@x", f"STG_ROLE_{role.upper()}_PASSWORD={password}"]
    (tmp / "staging-roles.env").write_text("\n".join(lines) + "\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp))


def test_refused_missing_and_wrong_role_accounts_each_fail_with_their_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # admin is fine; builder's password differs on the install; approver holds viewer; chat_user has no entry.
    install = Install(
        {
            "admin@x": ("pw", "admin"),
            "builder@x": ("other", "builder"),
            "approver@x": ("pw", "viewer"),
            "viewer@x": ("pw", "viewer"),
        }
    )
    roles_file(tmp_path, monkeypatch, dict.fromkeys(("admin", "builder", "approver", "viewer"), "pw"))

    failed = role_accounts.check(install.origin, dev=False)

    out = capsys.readouterr().out.splitlines()
    assert failed == 3
    assert out[0].startswith("ok role admin") and out[3].startswith("ok role viewer")
    assert out[1].startswith("FAIL role builder: sign-in answered 401") and "reset it in the console" in out[1]
    assert out[2].startswith("FAIL role approver: signed in, but holds viewer")
    assert out[4].startswith("FAIL role chat_user: no account") and "make seed-roles ENV=staging" in out[4]
    # One sign-in per account that has an entry and none for the role without one: wrong passwords lock an address.
    assert install.sign_ins == ["admin@x", "builder@x", "approver@x", "viewer@x"]


def test_api_as_on_staging_uses_the_role_account_and_names_the_fix_for_a_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import api_as  # noqa: PLC0415

    roles_file(tmp_path, monkeypatch, {"builder": "pw", "admin": "pw2"})

    assert api_as.credentials("staging", "builder") == ("builder@x", "pw")
    assert api_as.credentials("staging", "team-admin") == ("admin@x", "pw2")
    with pytest.raises(api_as.Refused) as refused:
        api_as.credentials("staging", "chat_user")
    assert "make seed-roles ENV=staging" in refused.value.message


def test_seed_invites_only_the_missing_account_and_never_invents_or_prints_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Install({"first@x": ("admin-pw", "admin")})
    # admin, builder and approver are active members, approver on the second page; viewer is not a member; chat_user
    # has no lines in the file.
    install.members = [
        {"id": f"m{n}", "email": f"{role}@x", "role": role, "status": "active"}
        for n, role in enumerate(("admin", "builder", "approver"))
    ]
    roles_file(tmp_path, monkeypatch, dict.fromkeys(("admin", "builder", "approver", "viewer"), "file-pw"))
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    failed = role_accounts.seed(install.origin, admin_env, generate=False)

    out = capsys.readouterr().out
    assert install.invited == [("viewer@x", "viewer")]
    assert install.accepted == [("viewer@x", "file-pw")]
    assert failed == 1 and "FAIL role chat_user: no account" in out
    assert "FOUND role approver" in out and "MADE role viewer" in out
    assert "@x" not in out
    # A runner's file (the STAGING_ROLES_ENV secret) may predate the second team: it is skipped, never invented.
    assert "SKIP team 2" in out and install.team_posts == []


def test_a_second_seed_run_makes_no_team_no_account_and_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    path = tmp_path / "staging-roles.env"

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0
    written = path.read_bytes()
    values = role_accounts.read_env(path)
    second = values["STG_ROLES_TEAM_2"]
    made = list(install.invited)
    assert install.team_posts == ["Roles team 2"] and second != TEAM
    # Each team has its own account per role, with its own address: one person in both teams would make every
    # cross-team check pass for nothing.
    by_team = {t: sorted(m["role"] for m in install.members if m["team"] == t) for t in (TEAM, second)}
    assert by_team == {TEAM: sorted(role_accounts.ROLES), second: sorted(role_accounts.ROLES)}
    assert {values[f"STG_ROLE2_{r.upper()}_EMAIL"] for r in role_accounts.ROLES}.isdisjoint(
        values[f"STG_ROLE_{r.upper()}_EMAIL"] for r in role_accounts.ROLES
    )
    # The addresses and passwords go only to the roles file, mode 600, never to the (public) deploy log.
    out = capsys.readouterr().out
    assert path.stat().st_mode & 0o777 == 0o600
    assert not [v for k, v in values.items() if k.endswith(("_EMAIL", "_PASSWORD")) and v in out]

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    assert install.team_posts == ["Roles team 2"] and install.invited == made
    assert path.read_bytes() == written


def test_staging_calls_verify_with_certifi_unless_ssl_cert_file_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    ctx = role_accounts.tls_context()
    assert ctx is not None and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/cert.pem")
    assert role_accounts.tls_context() is None


def test_a_seed_with_no_team_one_id_makes_the_team_by_name_when_generating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After a staging database reset the id typed into the file belongs to the dropped database; the reset clears it.
    install = Install({"first@x": ("admin-pw", "admin")})
    (tmp_path / "staging-roles.env").write_text("")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))
    monkeypatch.delenv("STG_ROLES_TEAM", raising=False)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    values = role_accounts.read_env(tmp_path / "staging-roles.env")
    assert install.team_posts[0] == "Roles team 1"
    assert values["STG_ROLES_TEAM"] == install.teams[0]["id"]
    assert sorted(m["role"] for m in install.members if m["team"] == values["STG_ROLES_TEAM"]) == sorted(
        role_accounts.ROLES
    )


def test_a_team_the_seed_makes_is_invited_into_with_a_token_issued_after_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Roles team 2 is made by the run that seeds it. A token names its teams when it is issued, so the session that
    # signed in before the team existed gets team_forbidden on every invitation (seen on staging after a reset).
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    second = role_accounts.read_env(tmp_path / "staging-roles.env")["STG_ROLES_TEAM_2"]
    assert sorted(m["role"] for m in install.members if m["team"] == second) == sorted(role_accounts.ROLES)


class ForgetfulInstall:
    """A platform-service after a database reset: it signs the first admin in, and answers every call that names a
    team with the real 403 team_forbidden envelope (`{"error": {"code": ...}}`, ops_identity/resolve.py), because the
    team ids in the roles file belong to the database that was dropped."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                self.reply(200, {"data": {"token": "t"}})

            def do_GET(self) -> None:
                self.reply(403, {"error": {"code": "team_forbidden", "message": "not a member of this team"}})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


def test_a_team_forbidden_refusal_names_the_stale_team_id_not_a_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The 12-08 staging reset: STAGING_ROLES_ENV kept the dropped database's team ids, every invitation answered 403
    # team_forbidden, and the log told the owner to reset a password that was never the problem.
    install = ForgetfulInstall()
    (tmp_path / "staging-roles.env").write_text("STG_ROLES_TEAM=team_old_a\nSTG_ROLES_TEAM_2=team_old_b\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))
    monkeypatch.delenv("STG_ROLES_TEAM", raising=False)
    monkeypatch.delenv("STG_ROLES_TEAM_2", raising=False)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    failed = role_accounts.seed(install.origin, admin_env, generate=True)
    install.server.shutdown()

    out = capsys.readouterr().out
    assert failed != 0
    assert "team_old_a" in out and "team_old_b" in out, out
    assert "STG_ROLES_TEAM" in out, out
    assert "another password" not in out, out
