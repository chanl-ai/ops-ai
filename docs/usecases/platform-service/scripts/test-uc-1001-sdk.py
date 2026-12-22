"""uc-1001, sdk layer (test-uc-1001-api.py is the api layer, test-uc-1001-ui.mjs the screens): a script assesses a
risk project with the Python SDK as the team's admin, reads the result, and sets the level by hand with a reason. On a
running stack with risk_area on and saved projects (`make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`,
`OPS_PORT_OFFSET` for a lane). The run deletes the project it made."""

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
        made = risk.risk_create_project({"name": f"Use case claims model {secrets.token_hex(2)}", "kind": "model", "usesAi": True})
        pid = made["id"]
        try:
            check("1 a project never assessed reads as None", risk.risk_latest_assessment(pid) is None)
            saved = risk.risk_submit_assessment(pid, {"answers": ANSWERS})
            kinds = sorted(r["kind"] for r in saved["reviews"])
            check("2 the five answers give 11 points, critical, a privacy and a vendor review", (
                saved["points"], saved["riskLevel"], kinds) == (11, "critical", ["privacy", "vendor"]), saved)
            done = risk.risk_set_level(pid, {"riskLevel": "high", "reason": "Pilot in one region only."})
            check("3 the level set by hand answers critical before and high now", (
                done["previousLevel"], done["riskLevel"]) == ("critical", "high"), done)
            now = risk.risk_latest_assessment(pid)
            check("4 the assessment then reads high, set by hand, with the reason", (
                now["projectLevel"], now["levelSource"], now["levelReason"]) == ("high", "manual", "Pilot in one region only."), now)
        finally:
            risk.risk_delete_project(pid)
    print(f"uc-1001 sdk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
