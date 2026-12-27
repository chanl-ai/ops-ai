"""uc-1010, sdk layer (test-uc-1010-api.py is the api layer): a risk admin keeps a project's risk register with the
Python SDK, signed in as the team's admin, and a second session reads what the first saved. On a running stack with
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
from ops_ai.errors import Conflict  # noqa: E402

failures: list[str] = []
ANSWERS = {"decides": "person", "personalData": "yes", "actsOnOutput": "unchecked", "vendorModel": "yes", "reach": "up_to_10000"}


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def new_id(prefix: str) -> str:
    return prefix + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))


def main() -> int:
    urls = api_as.addresses("local")
    session = api_as.token("local", "admin", urls)
    email, password = api_as.credentials("local", "admin")
    signed = {"base_url": urls["platform"], "services": urls, "team": session.get("team")}
    with OpsAI.sign_in(email, password, **signed) as ops, OpsAI.sign_in(email, password, **signed) as later:
        risk = ops.raw.platform
        pid = risk.risk_create_project({"name": f"Loan letter drafter {secrets.token_hex(2)}", "kind": "model", "usesAi": True})["id"]
        try:
            entry = {"id": new_id("re_"), "title": "Letters quote a rate the customer was not offered", "category": "accuracy",
                     "origin": "internal", "likelihood": 3, "impact": 5, "cause": "The model reads an old rate sheet"}
            r = risk.risk_add_entry(pid, entry)
            check("2 a risk rated 3 by 5 is saved: score 15, band high, open", (r["inherentScore"], r["band"], r["status"]) == (15, "high", "open"), r)
            again = risk.risk_add_entry(pid, entry)
            check("3 the same add again returns the saved risk and adds no second one", again["id"] == r["id"] and len(risk.risk_register(pid)["data"]) == 1, again)
            seen = later.raw.platform.risk_register(pid)["data"]
            check("4 a second session reads the same register", [e["title"] for e in seen] == [entry["title"]], seen)
            e = risk.risk_edit_entry(pid, r["id"], {"revision": r["revision"], "residualLikelihood": 1, "residualImpact": 4})
            check("5 the residual rating 1 by 4 gives score 4, band low", (e["residualScore"], e["band"]) == (4, "low"), e)
            try:
                later.raw.platform.risk_edit_entry(pid, r["id"], {"revision": r["revision"], "title": "An older edit"})
                stale: Any = "saved"
            except Conflict as exc:
                stale = exc
            check("6 an edit from the revision before is refused with stale_revision", getattr(stale, "code", None) == "stale_revision", stale)
            closed = risk.risk_close_entry(pid, r["id"], {"revision": e["revision"]})
            check("7 the closed risk stays in the register as closed", closed["status"] == "closed" and [x["status"] for x in risk.risk_register(pid)["data"]] == ["closed"], closed)
            sent = risk.risk_submit_assessment(pid, {"answers": ANSWERS})
            reviews = sent["reviews"]
            check("8 the intake asks for a privacy and a vendor review, each waiting with its own id",
                  sorted(x["kind"] for x in reviews) == ["privacy", "vendor"] and all(x["status"] == "waiting" and x.get("id") for x in reviews), reviews)
        finally:
            risk.risk_delete_project(pid)
    print(f"uc-1010 sdk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
