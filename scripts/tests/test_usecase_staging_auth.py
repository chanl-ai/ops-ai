"""OPS_ENV=staging in the use-case harness, by failure mode: dev headers were sent to a deployed host, a role with no
account fell back to something else, a password reached the output, and the service address skipped /api/<service>."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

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
