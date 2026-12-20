"""OPS_ENV=staging in the use-case harness, by failure mode: dev headers were sent to a deployed host, a role with no
account fell back to something else, a password reached the output, the service address skipped /api/<service>, and a
sign-in or acting team outside roles team 1 was sent to the deployed host."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "docs/usecases/lib"
SNIPPET = """
import sys
sys.path.insert(0, {lib!r})
import usecase_harness as h
h._GUARDED = True  # host and script rules: test_usecase_deployed_guard.py

class Api:
    def post(self, path, json=None):
        print("sign-in", json["email"] == "a@x.example", flush=True)
        return type("R", (), {{"status_code": 200, "text": "", "json": lambda s: {{"data": {{"token": "tok"}}}}}})()

{act}
"""


def _run(tmp: Path, act: str, roles: str | None) -> subprocess.CompletedProcess[str]:
    conf = tmp / "conf"
    conf.mkdir(exist_ok=True)
    if roles is not None:
        (conf / "staging-roles.env").write_text(roles)
    env = {"PATH": "", "OPS_USECASE_BASE_URL": "https://acme-web.fly.dev", "OPS_STAGING_CONFIG": str(conf)}
    code = SNIPPET.format(lib=str(LIB), act=textwrap.dedent(act))
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)


ROLES = "STG_ROLES_TEAM=team_x\nSTG_ROLE_VIEWER_EMAIL=a@x.example\nSTG_ROLE_VIEWER_PASSWORD=hunter2-secret\n"


def test_a_role_signs_in_with_its_account_and_only_the_session_is_sent(tmp_path: Path) -> None:
    done = _run(tmp_path, 'print(h.as_role(Api(), "viewer"))', ROLES)
    assert done.returncode == 0, done.stderr
    assert "sign-in True" in done.stdout and "'Authorization': 'Bearer tok'" in done.stdout
    assert "'X-Team-Id': 'team_x'" in done.stdout
    assert "hunter2-secret" not in done.stdout + done.stderr and "a@x.example" not in done.stdout.replace("True", "")


def test_a_role_with_no_account_fails_and_never_falls_back_to_dev_headers(tmp_path: Path) -> None:
    done = _run(tmp_path, 'h.as_role(Api(), "builder")', ROLES)
    assert done.returncode != 0 and "no staging account for builder" in done.stdout + done.stderr
    assert "X-Dev-User" not in done.stdout


def test_dev_headers_are_refused_on_a_deployed_host(tmp_path: Path) -> None:
    done = _run(tmp_path, 'h.dev_user("Maya Okafor")', ROLES)
    assert done.returncode != 0 and "local only" in done.stdout + done.stderr


def test_dev_headers_are_unchanged_locally() -> None:
    code = (
        f"import sys; sys.path.insert(0, {str(LIB)!r}); import usecase_harness as h; "
        "assert h.dev_user('Nadia', team='team_x') == {'X-Dev-User': 'Nadia', 'X-Team-Id': 'team_x'}; "
        "assert h.in_team(None) == {} and h.in_team('team_ops') == h.TEAM"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={"PATH": ""}, check=False)
    assert done.returncode == 0, done.stderr


# The harness's own client(), signed in through the real sign-in path, against a network that records every request and
# answers each one. `__ACT__` is what a use case would do.
CLIENT_SCRIPT = """
import json, sys
sys.path.insert(0, "__LIB__")
import httpx
sent = []
def handle(req):
    who = json.loads(req.content)["email"] if req.url.path.endswith("/v1/auth/sign-in") else ""
    sent.append([req.method, str(req.url), req.headers.get("x-team-id", ""), who])
    return httpx.Response(200, json={"data": {"token": "tok-" + who} if who else []})
real = httpx.Client.__init__
def init(self, *a, **kw):
    kw["transport"] = httpx.MockTransport(handle)
    real(self, *a, **kw)
httpx.Client.__init__ = init
import usecase_harness as h
h._GUARDED = True  # host and script rules: test_usecase_deployed_guard.py
try:
__ACT__
finally:
    print("SENT", json.dumps(sent))
"""

# An account for every team a use case could name, so a refusal is the guard's and not a missing account's. The security
# role has a line in roles team 1's keys, as a hand-edited file would.
ROLE_TEAMS = (
    "STG_ROLES_TEAM=team_1\nSTG_ROLES_TEAM_2=team_2\nSTG_ROLES_TEAM_3=team_3\n"
    "STG_ROLE_ADMIN_EMAIL=admin1@x.example\nSTG_ROLE_ADMIN_PASSWORD=pw\n"
    "STG_ROLE_SECURITY_EMAIL=security1@x.example\nSTG_ROLE_SECURITY_PASSWORD=pw\n"
    "STG_ROLE2_ADMIN_EMAIL=admin2@x.example\nSTG_ROLE2_ADMIN_PASSWORD=pw\n"
    "STG_ROLE3_ADMIN_EMAIL=admin3@x.example\nSTG_ROLE3_ADMIN_PASSWORD=pw\n"
)
CALL = 'with {use} as c:\n    c.get("/v1/agents")\n'


def _drive(tmp: Path, act: str, *, staging: bool = True) -> tuple[int, str, list[list[str]]]:
    """Runs `act` (what a use case does with the harness) in a fresh process; returns its exit code, its output and
    every request it sent as [method, url, X-Team-Id, sign-in email]."""
    conf = tmp / "conf"
    conf.mkdir(exist_ok=True)
    (conf / "staging-roles.env").write_text(ROLE_TEAMS)
    env = {"PATH": "", "OPS_STAGING_CONFIG": str(conf), "OPS_EVIDENCE_DIR": str(tmp / "evidence")}
    if staging:
        env["OPS_USECASE_BASE_URL"] = "https://acme-web.fly.dev"
    code = CLIENT_SCRIPT.replace("__LIB__", str(LIB)).replace("__ACT__", textwrap.indent(textwrap.dedent(act), "    "))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    sent = next((json.loads(x[5:]) for x in done.stdout.splitlines() if x.startswith("SENT ")), None)
    return done.returncode, done.stdout + done.stderr, sent if sent is not None else []


def _refused(result: tuple[int, str, list[list[str]]], *, names: str) -> None:
    code, out, sent = result
    assert code != 0 and "deployed-host guard" in out and names in out.lower(), out
    assert sent == [], f"a request went out before the refusal: {sent}"


def test_a_client_signed_in_as_another_roles_team_is_refused_on_staging_before_any_request(tmp_path: Path) -> None:
    _refused(_drive(tmp_path, CALL.format(use='h.client("agents", "admin", team=2)')), names="team 2")


@pytest.mark.parametrize("team", [2, 3])
def test_a_client_acting_in_another_roles_team_is_refused_on_staging_before_any_request(
    tmp_path: Path, team: int
) -> None:
    _refused(_drive(tmp_path, CALL.format(use=f'h.client("agents", "admin", acts_in={team})')), names=f"team {team}")


def test_the_security_role_is_refused_on_staging_before_any_request(tmp_path: Path) -> None:
    _refused(_drive(tmp_path, CALL.format(use='h.client("agents", "security")')), names="security")


@pytest.mark.parametrize("team", [2, 3])
def test_as_role_called_directly_refuses_another_roles_team_on_staging(tmp_path: Path, team: int) -> None:
    act = f'h.as_role(httpx.Client(base_url="https://acme-web.fly.dev/api/platform"), "admin", roles_team={team})\n'
    _refused(_drive(tmp_path, act), names=f"team {team}")


def test_a_local_run_still_signs_in_and_acts_across_roles_teams(tmp_path: Path) -> None:
    act = """
        with h.client("kb", "admin", team=2) as outsider, h.client("kb", "admin", team=2, acts_in=1) as naming:
            with h.client("agents", "admin", acts_in=2) as acting:
                for c in (outsider, naming, acting):
                    c.get("/v1/agents")
    """
    code, out, sent = _drive(tmp_path, act, staging=False)
    assert code == 0, out
    assert [s[2] for s in sent if s[0] == "GET"] == ["team_security", "team_ops", "team_security"], sent


def test_roles_team_1_still_signs_in_and_acts_on_staging(tmp_path: Path) -> None:
    act = CALL.format(use='h.client("agents", "admin")') + CALL.format(use='h.client("kb", "admin", acts_in=1)')
    code, out, sent = _drive(tmp_path, act)
    assert code == 0, out
    assert [s[3] for s in sent if s[3]] == ["admin1@x.example"], sent
    assert [s[2] for s in sent if s[0] == "GET"] == ["team_1", "team_1"], sent


def test_cleanup_only_allows_team_2_sign_in_get_and_delete_only_while_it_lasts(tmp_path: Path) -> None:
    """The sweep signs in to roles teams 2 and 3 to delete what a run left there. Inside cleanup_only that is a sign-in,
    a GET and a DELETE; any other write is refused before it is sent, and once it exits team 2 is refused again."""
    act = """
        with h.cleanup_only():
            with h.client("agents", "admin", team=2) as c:
                print("ANSWERED", c.get("/v1/agents").status_code, c.delete("/v1/agents/a1").status_code)
                for method in ("POST", "PUT", "PATCH"):
                    try:
                        c.request(method, "/v1/agents/a1", json={})
                        print("WRITE-SENT", method)
                    except SystemExit as refusal:
                        print("WRITE-REFUSED", method, refusal)
        with h.client("agents", "admin", team=2) as c:
            c.get("/v1/agents")
    """
    code, out, sent = _drive(tmp_path, act)
    assert "ANSWERED 200 200" in out and "WRITE-SENT" not in out, out
    for method in ("POST", "PUT", "PATCH"):
        said = next((x for x in out.splitlines() if x.startswith(f"WRITE-REFUSED {method} ")), "")
        assert "deployed-host guard" in said, out
    assert not [s for s in sent if s[0] in ("PUT", "PATCH")], sent
    assert all(s[1].endswith("/v1/auth/sign-in") for s in sent if s[0] == "POST"), sent
    last = out.strip().splitlines()[-1]
    assert code != 0 and "deployed-host guard" in last and "team 2" in last, out
    assert [s[0] for s in sent].count("GET") == 1 and len([s for s in sent if s[3]]) == 1, sent
