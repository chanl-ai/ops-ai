# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1005 a risk admin downloads a project's evidence file, api layer:
docs/usecases/platform-service/a-risk-admin-downloads-evidence.md. Needs the stack `make up` started with risk_area on
and saved projects (OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored). The run deletes the project it made."""

from __future__ import annotations

import secrets

from usecase_harness import check, client, data, finish, require_risk_stack, scratch

ANSWERS = {
    "decides": "person",
    "personalData": "yes",
    "actsOnOutput": "unchecked",
    "vendorModel": "yes",
    "reach": "up_to_10000",
}
ACTION = "risk_project.evidence_exported"


def new_id() -> str:
    return "rp_" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))


def downloads(admin, pid: str) -> list[dict]:
    entries = data(admin.get("/v1/audit", params={"action": ACTION, "pageSize": 100})).get("data", [])
    return [e for e in entries if e.get("targetId") == pid]


with scratch() as run, client("platform", "admin") as admin, client("platform", "builder") as member:
    require_risk_stack(admin)
    pid = new_id()
    made = admin.post("/v1/risk/projects", json={"id": pid, "name": run.name("claims-triage-model"), "kind": "model", "usesAi": True})
    check("1 the admin adds the claims triage model (201)", made.status_code == 201, made.text[:300])
    path = f"/v1/risk/projects/{pid}"
    try:
        sent = admin.post(f"{path}/assessments", json={"answers": ANSWERS})
        check("2 five answers rate it critical (201)", sent.status_code == 201 and data(sent).get("riskLevel") == "critical", sent.text[:300])

        got = admin.get(f"{path}/evidence")
        disposition = got.headers.get("Content-Disposition", "")
        check(
            "3 the evidence downloads as an attachment named <project>-evidence-<date>.json (200)",
            got.status_code == 200 and "attachment" in disposition and f"{pid}-evidence-" in disposition and disposition.endswith('.json"'),
            (got.status_code, disposition, got.text[:300]),
        )

        f = got.json() if got.status_code == 200 else {}
        entries = f.get("auditEntries") or []
        docs = f.get("documents")
        counts = f.get("counts") or {}
        check(
            "4 the file holds the project, the critical assessment, a documents list and only this project's entries, counted",
            (f.get("project") or {}).get("project", {}).get("id") == pid
            and (f.get("assessment") or {}).get("riskLevel") == "critical"
            and isinstance(docs, list)
            and len(entries) > 0
            and all(e.get("targetId") == pid for e in entries)
            and counts == {"auditEntries": len(entries), "documents": len(docs)},
            {"counts": counts, "targets": sorted({e.get("targetId") for e in entries}), "notice": f.get("documentsNotice")},
        )

        mine = downloads(admin, pid)
        check(
            "5 the audit log keeps one download entry for the project with the same counts",
            len(mine) == 1 and (mine[0].get("detail") or {}).get("rows") == counts.get("auditEntries")
            and (mine[0].get("detail") or {}).get("documents") == counts.get("documents"),
            mine,
        )

        refused = member.get(f"{path}/evidence")
        check(
            "6 a builder of the team is refused (403) and no further download is audited",
            refused.status_code == 403 and len(downloads(admin, pid)) == 1,
            refused.text[:300],
        )
    finally:
        gone = admin.delete(path)
        check("the project this run made is deleted", gone.status_code in (200, 204), gone.text[:200])

finish()
