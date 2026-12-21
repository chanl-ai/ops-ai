"""The AI Risk demo's bank story, walked through the public routes (`make demo-risk-walk`), after `make demo-risk`.

As the same admin as the seed (demo_risk.py owns the stack, account and staging settings): add the project "Loan
approval assistant" in Retail lending with an owner, answer the assessment, set the level by hand with a reason, answer
the assessment again to show the hand-set level stands, find the project in the AI inventory, export the audit log as
CSV, and download the project's evidence file. Each step prints PASS or FAIL with what it saw; the files land in
.logs/demo-risk-walk. A second run reuses the project. DEMO_ENV=staging walks staging behind the seed's CONFIRM gate.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo_risk as seed

OUT = Path(__file__).resolve().parents[1] / ".logs" / "demo-risk-walk"
PROJECT = {
    "name": "Loan approval assistant",
    "kind": "vendor_feature",
    "businessLine": "Retail lending",
    "usesAi": True,
    "provider": "Northwind Scoring",
    "model": "LoanAssist",
    "version": "2.1",
}
# A person decides, personal data, unchecked actions, a vendor model, up to 10,000 people: the intake rates it critical.
ANSWERS = {
    "decides": "person",
    "personalData": "yes",
    "actsOnOutput": "unchecked",
    "vendorModel": "yes",
    "reach": "up_to_10000",
}
HAND_SET = ("high", "Every declined application is reviewed by an underwriter before the customer is told")

failures: list[str] = []


def check(label: str, ok: bool, seen: Any = "") -> None:
    seed.say("PASS" if ok else "FAIL", label + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def project(p: httpx.Client) -> str:
    """The story's project, made on the first run and found by name after."""
    found = seed.data(
        p.get("/v1/risk/inventory", params={"search": PROJECT["name"], "pageSize": 5}), "inventory search"
    )
    held = next((r for r in (found or {}).get("data", []) if r.get("name") == PROJECT["name"]), None)
    if held:
        seed.say("FOUND", f"project {PROJECT['name']}")
        return str(held["id"])
    hits = seed.data(p.get("/v1/risk/owner-options", params={"search": "j.richardson"}), "owner options")
    owner = next(iter((hits or {}).get("data", [])), {}).get("id")
    body = {**PROJECT, **({"ownerUserId": owner} if owner else {})}
    made = seed.create(p, "/v1/risk/projects", body, key="id", ids=seed.spare("rp_demo_loan_approval"), what="project")
    pid = str(seed.data(made, "create the project")["id"])
    seed.say("MADE", f"project {PROJECT['name']}" + (" with James Richardson as owner" if owner else ", owned by you"))
    return pid


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    auth = seed.Session()
    h = {"X-Team-Id": seed.TEAM} if seed.TEAM else {}
    with httpx.Client(base_url=seed.PLATFORM, headers=h, auth=auth, timeout=120) as p:
        if seed.STAGING:
            seed.staging_gate(p)
        pid = project(p)

        first = seed.data(p.post(f"/v1/risk/projects/{pid}/assessments", json={"answers": ANSWERS}), "assessment")
        check("1 the assessment rates the project critical", first.get("riskLevel") == "critical", first)

        level, reason = HAND_SET
        set_ = seed.data(
            p.put(f"/v1/risk/projects/{pid}/risk-level", json={"riskLevel": level, "reason": reason}), "level"
        )
        check("2 an admin sets the level to high by hand with a reason", set_.get("riskLevel") == level, set_)

        again = seed.data(p.post(f"/v1/risk/projects/{pid}/assessments", json={"answers": ANSWERS}), "assessment again")
        check(
            "3 a new assessment keeps its own critical level and the hand-set high stands",
            (again.get("riskLevel"), again.get("projectLevel"), again.get("levelSource"))
            == ("critical", level, "manual"),
            again,
        )

        entry = seed.data(p.get(f"/v1/risk/inventory/{pid}"), "inventory entry")
        check(
            "4 the AI inventory shows the vendor, model, version and the hand-set level",
            (entry.get("provider"), entry.get("model"), entry.get("version"), entry.get("riskLevel"))
            == (PROJECT["provider"], PROJECT["model"], PROJECT["version"], level),
            entry,
        )

        exported = p.get("/v1/audit/export", params={"format": "csv"})
        rows = list(csv.DictReader(io.StringIO(exported.text))) if exported.status_code == 200 else []
        (OUT / "audit-export.csv").write_text(exported.text)
        mine = [r for r in rows if PROJECT["name"] in " ".join(str(v) for v in r.values())]
        check(
            "5 the audit export holds the project's entries",
            exported.status_code == 200 and len(mine) >= 3,
            exported.status_code,
        )

        got = p.get(f"/v1/risk/projects/{pid}/evidence")
        bundle = got.json() if got.status_code == 200 else {}
        (OUT / "evidence.json").write_text(json.dumps(bundle, indent=2))
        entries = bundle.get("auditEntries") or []
        check(
            "6 the evidence file holds the project, its latest assessment and its audit entries",
            got.status_code == 200
            and (bundle.get("project") or {}).get("project", {}).get("id") == pid
            and (bundle.get("assessment") or {}).get("riskLevel") == "critical"
            and bundle.get("counts", {}).get("auditEntries") == len(entries) > 0
            and all(e.get("targetId") == pid for e in entries),
            got.text[:300],
        )
    print(f"demo-risk-walk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}; files in {OUT}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
