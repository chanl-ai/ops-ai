"""uc-1010, cli layer: `opsai risk register` run in this process as a person runs it, signed in as the dev seed's admin
(`--as admin`): add a risk, add it again, list, record a residual rating, refuse an older edit, close. On a running
stack with risk_area on and saved projects (`OPS_PORT_OFFSET` for a lane). The run deletes the project it made."""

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
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = opsai([*argv, "--as", "admin"])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue()


def as_json(out: str) -> Any:
    try:
        return json.loads(out)
    except ValueError:
        return {}


def main() -> int:
    urls = api_as.addresses("local")
    # `--as` finds the dev seed from the working folder, as a person runs opsai from the repository.
    os.chdir(ROOT)
    for svc, url in urls.items():
        os.environ.setdefault(f"OPS_{svc.upper()}_PORT", url.rsplit(":", 1)[1])
    session = api_as.token("local", "admin", urls)
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        pid = ops.raw.platform.risk_create_project({"name": f"Loan letter drafter {secrets.token_hex(2)}", "kind": "model", "usesAi": True})["id"]
        try:
            rid = "re_" + secrets.token_hex(6)
            add = ("risk", "register", "add", pid, "Letters quote a rate the customer was not offered",
                   "--category", "accuracy", "--likelihood", "3", "--impact", "5", "--id", rid)
            code, out = run(*add)
            check("2 register add exits 0 and prints score 15, band high, open", code == 0 and f"{rid}" in out and "15" in out and "high  open" in out, out)
            code, out = run(*add)
            check("3 the same add again prints the saved risk", code == 0 and rid in out, out)
            code, out = run("risk", "register", "list", pid, "--json")
            # A list verb prints its rows as a bare JSON array, every page read.
            rows = as_json(out)
            listed = rows if isinstance(rows, list) else []
            check("4 register list shows one risk with the title", code == 0 and [e.get("id") for e in listed] == [rid], out)
            revision = str(listed[0]["revision"]) if listed else "1"
            code, out = run("risk", "register", "edit", pid, rid, "--revision", revision, "--residual-likelihood", "1", "--residual-impact", "4", "--json")
            edited = as_json(out)
            check("5 register edit records the residual 1 by 4: score 4, band low", code == 0 and (edited.get("residualScore"), edited.get("band")) == (4, "low"), out)
            code, out = run("risk", "register", "edit", pid, rid, "--revision", revision, "--title", "An older edit")
            check("6 an edit from the revision before exits non-zero and names stale_revision", code != 0 and "stale_revision" in out, out)
            code, out = run("risk", "register", "close", pid, rid, "--revision", str(edited.get("revision")))
            check("7 register close prints the risk as closed", code == 0 and "closed" in out, out)
        finally:
            ops.raw.platform.risk_delete_project(pid)
    print(f"uc-1010 cli: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
