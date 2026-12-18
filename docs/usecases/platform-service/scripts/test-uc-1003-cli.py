"""uc-1003, cli layer: `opsai risk evidence` run in this process as a person runs it, signed in as the dev seed's admin
(`--as admin`). It saves the project's evidence file to `--out` and prints its counts. On a running stack with
risk_area on and saved projects (`OPS_PORT_OFFSET` for a lane). The run deletes the project and the file it made."""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402
from ops_ai.cli import main as opsai  # noqa: E402

failures: list[str] = []
ANSWERS = {"decides": "person", "personalData": "yes", "actsOnOutput": "unchecked", "vendorModel": "yes", "reach": "up_to_10000"}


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
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops, tempfile.TemporaryDirectory() as tmp:
        made = ops.raw.platform.risk_create_project({"name": f"Use case evidence model {secrets.token_hex(2)}", "kind": "model", "usesAi": True})
        pid = made["id"]
        try:
            ops.raw.platform.risk_submit_assessment(pid, {"answers": ANSWERS})
            target = Path(tmp) / "evidence.json"
            code, out = run("risk", "evidence", pid, "--out", str(target))
            check("1 opsai risk evidence --out exits 0 and says where it saved the file", code == 0 and f"Saved {target}" in out, out)
            saved = json.loads(target.read_text()) if target.exists() else {}
            check("2 the saved file names the project and holds its critical assessment", (
                saved.get("project", {}).get("project", {}).get("id"), (saved.get("assessment") or {}).get("riskLevel")) == (pid, "critical"), saved)
            n = saved.get("counts", {}).get("auditEntries")
            check("3 the printed counts are the file's counts", isinstance(n, int) and n > 0 and f"{n} audit entries" in out, out)
        finally:
            ops.raw.platform.risk_delete_project(pid)
    print(f"uc-1003 cli: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
