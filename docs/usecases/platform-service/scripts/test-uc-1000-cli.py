"""uc-1000, cli layer: the AI Risk commands a person types, run in this process as `opsai` runs them, signed in as the
dev seed's admin (`--as admin`). Business lines: `opsai risk lines add` adds one, `opsai risk lines list` shows it,
and the list is put back as it was. On a running stack with risk_area on (`OPS_PORT_OFFSET` for a lane)."""

from __future__ import annotations

import contextlib
import io
import json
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


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = opsai([*argv, "--as", "admin"])
    return code, out.getvalue()


def main() -> int:
    urls = api_as.addresses("local")
    # `--as` finds the dev seed from the working folder, as a person runs opsai from the repository.
    os.chdir(ROOT)
    # The CLI reads the stack's ports from the environment, as `make` exports them.
    for svc, url in urls.items():
        os.environ.setdefault(f"OPS_{svc.upper()}_PORT", url.rsplit(":", 1)[1])
    session = api_as.token("local", "admin", urls)
    line = f"Use case line {secrets.token_hex(2)}"
    # Signed in through the SDK, so a token a policy write makes stale is renewed as a real client renews it.
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        before = ops.raw.platform.risk_business_lines()["data"]
        try:
            code, out = run("risk", "lines", "add", line, "--json")
            check("1 opsai risk lines add adds the line", code == 0 and json.loads(out)["data"] == [*before, line], out)
            code, out = run("risk", "lines", "list")
            check("2 opsai risk lines list shows it, one line each", code == 0 and line in out.splitlines(), out)
        finally:
            ops.raw.platform.policies_set_policy("riskBusinessLines", {"value": before})
        me = ops.raw.platform.me_get()["user"]
        code, out = run("risk", "owners", "--search", me["email"])
        check("3 opsai risk owners lists the admin with the user id a create takes", code == 0 and me["id"] in out, out)
        name = f"Use case scoring model {secrets.token_hex(2)}"
        code, out = run(
            "risk", "inventory", "add", name, "--kind", "model", "--provider", "Orbit Telematics", "--version", "v5",
            "--json",
        )  # fmt: skip
        added = json.loads(out) if code == 0 else {}
        try:
            saved = added.get("provider") == "Orbit Telematics"
            check("4 opsai risk inventory add saves an AI system built elsewhere", saved, out)
            code, out = run("risk", "inventory", "list", "--search", name, "--not-assessed")
            check("5 opsai risk inventory list shows it in the Not assessed view", code == 0 and name in out, out)
        finally:
            if added.get("id"):
                ops.raw.platform.risk_delete_project(added["id"])
    print(f"uc-1000 cli: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
