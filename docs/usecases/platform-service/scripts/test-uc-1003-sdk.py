"""uc-1003, sdk layer (test-uc-1003-api.py is the api layer, test-uc-1003-ui.mjs the screen): a script downloads a risk
project's evidence file with the Python SDK as the team's admin and checks it is whole. On a running stack with
risk_area on and saved projects (`make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`, `OPS_PORT_OFFSET` for a lane).
The run deletes the project it made."""

from __future__ import annotations

import secrets
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402

failures: list[str] = []
ANSWERS = {"decides": "person", "personalData": "yes", "actsOnOutput": "unchecked", "vendorModel": "yes", "reach": "up_to_10000"}


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def main() -> int:
    urls = api_as.addresses("local")
    session = api_as.token("local", "admin", urls)
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        risk = ops.raw.platform
        made = risk.risk_create_project({"name": f"Use case evidence model {secrets.token_hex(2)}", "kind": "model", "usesAi": True})
        pid = made["id"]
        try:
            saved = risk.risk_submit_assessment(pid, {"answers": ANSWERS})
            check("1 five answers rate the project critical", saved["riskLevel"] == "critical", saved)
            f = risk.risk_project_evidence(pid)
            check("2 the evidence file names the project and holds its assessment", (
                f["project"]["project"]["id"], (f["assessment"] or {}).get("riskLevel")) == (pid, "critical"), f)
            entries = f["auditEntries"]
            check("3 the counts match the lists and every entry is about this project", (
                f["counts"]["auditEntries"] == len(entries) > 0
                and f["counts"]["documents"] == len(f["documents"] or [])
                and all(e["targetId"] == pid for e in entries)), f["counts"])
        finally:
            risk.risk_delete_project(pid)
    print(f"uc-1003 sdk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
