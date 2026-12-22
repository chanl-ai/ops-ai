"""uc-1001, cli layer: the intake commands a person types, run in this process as `opsai` runs them, signed in as the
dev seed's admin (`--as admin`). `opsai risk assess` refuses a missing answer and saves five, `--show` reads it back,
`opsai risk level` sets the level by hand with a reason, and `opsai risk projects send` sends it for sign-off, refused
before an assessment and while one waits. On a running stack with risk_area on and saved projects
(`OPS_PORT_OFFSET` for a lane). The run deletes the project it made."""

from __future__ import annotations

import contextlib
import io
import os
import secrets
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402
from ops_ai.cli import main as opsai  # noqa: E402

failures: list[str] = []
FLAGS = ["--decides", "person", "--personal-data", "yes", "--acts-on-output", "unchecked", "--vendor-model", "yes"]


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = opsai([*argv, "--as", "admin"])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue()


def main() -> int:
    urls = api_as.addresses("local")
    # `--as` finds the dev seed from the working folder, as a person runs opsai from the repository.
    os.chdir(ROOT)
    for svc, url in urls.items():
        os.environ.setdefault(f"OPS_{svc.upper()}_PORT", url.rsplit(":", 1)[1])
    session = api_as.token("local", "admin", urls)
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        made = ops.raw.platform.risk_create_project({"name": f"Use case claims model {secrets.token_hex(2)}", "kind": "model", "usesAi": True})
        pid = made["id"]
        try:
            code, out = run("risk", "assess", pid, "--show")
            check("1 opsai risk assess --show says a new project is not assessed yet", code == 0 and "Not assessed yet" in out, out)
            code, out = run("risk", "projects", "send", pid)
            check(
                "11 opsai risk projects send before any assessment exits non-zero with no_assessment in the route's words",
                code != 0 and "no_assessment: Take the assessment before sending this project for sign-off." in out,
                (code, out),
            )
            code, out = run("risk", "assess", pid, *FLAGS)
            check("2 with --reach left out nothing is sent, exit 2, naming the missing answer", code == 2 and "reach" in out, out)
            code, out = run("risk", "assess", pid, *FLAGS, "--reach", "up_to_10000")
            check("3 five answers print 11 points, critical, and both reviews waiting", code == 0 and "11 points" in out and "critical" in out and "privacy" in out and "vendor" in out, out)
            code, out = run("risk", "level", pid, "high", "--reason", "Pilot in one region only.")
            check("4 opsai risk level prints critical -> high", code == 0 and "critical -> high" in out, out)
            code, out = run("risk", "projects", "send", pid)
            check("12 opsai risk projects send sends the assessed project for sign-off and prints it now in_review", code == 0 and "now in_review" in out, (code, out))
            code, out = run("risk", "projects", "send", pid)
            check(
                "13 a second send exits non-zero with sign_off_waiting in the route's words",
                code != 0 and "sign_off_waiting: A sign-off is already waiting for this project." in out,
                (code, out),
            )
        finally:
            ops.raw.platform.risk_delete_project(pid)
    print(f"uc-1001 cli: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
