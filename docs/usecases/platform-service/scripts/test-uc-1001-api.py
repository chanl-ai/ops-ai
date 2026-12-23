# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1001 a risk admin assesses a project and sets its level by hand, api layer:
docs/usecases/platform-service/a-risk-admin-assesses-a-project.md. Needs the stack `make up` started with risk_area on
and saved projects (OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored). The run deletes the project it made."""

from __future__ import annotations

import secrets

from ops_service_kit.settings import Settings
from usecase_harness import check, client, data, finish, person, require_risk_stack, scratch, service_headers, target_team

ANSWERS = {
    "decides": "person",
    "personalData": "yes",
    "actsOnOutput": "unchecked",
    "vendorModel": "yes",
    "reach": "up_to_10000",
}
REASON = "The pilot runs in one region with a person reading every flagged claim."


def new_id() -> str:
    return "rp_" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))


with scratch() as run, client("platform", "admin") as admin, client("platform", "builder") as member:
    require_risk_stack(admin)
    pid = new_id()
    project_name = run.name("claims-triage-model")
    made = admin.post("/v1/risk/projects", json={"id": pid, "name": project_name, "kind": "model", "usesAi": True})
    check("1 the admin adds the claims triage model, not yet rated (201)", made.status_code == 201 and data(made).get("residual") is None, made.text[:300])
    path = f"/v1/risk/projects/{pid}"
    try:
        before = admin.get(f"{path}/assessment")
        check("2 a project not yet assessed reads as none (200, null)", before.status_code == 200 and before.json().get("data") is None, before.text[:300])

        sent = admin.post(f"{path}/assessments", json={"answers": ANSWERS})
        a = data(sent) if sent.status_code == 201 else {}
        reviews = sorted((r.get("kind"), r.get("status")) for r in a.get("reviews", []))
        check(
            "3 five answers give 11 points, critical, and a privacy and a vendor review waiting (201)",
            (a.get("points"), a.get("riskLevel"), reviews) == (11, "critical", [("privacy", "waiting"), ("vendor", "waiting")]),
            sent.text[:300],
        )

        again = data(admin.get(f"{path}/assessment")) or {}
        check(
            "4 the assessment reads back with the same answers and the project's level from it",
            (again.get("answers"), again.get("projectLevel"), again.get("levelSource")) == (ANSWERS, "critical", "assessment"),
            again,
        )

        listed = data(admin.get("/v1/risk/inventory", params={"riskLevel": "critical", "pageSize": 100})).get("data", [])
        check("5 the AI inventory filtered to critical lists the project", pid in [e.get("id") for e in listed], [e.get("id") for e in listed])

        short = {k: v for k, v in ANSWERS.items() if k != "reach"}
        refused = admin.post(f"{path}/assessments", json={"answers": short})
        kept = data(admin.get(f"{path}/assessment")) or {}
        check(
            "6 answers with reach left out are refused (400 validation_failed naming reach) and nothing changes",
            refused.status_code == 400 and "validation_failed" in refused.text and "reach" in refused.text and kept.get("id") == a.get("id"),
            refused.text[:300],
        )

        blank = admin.put(f"{path}/risk-level", json={"riskLevel": "high", "reason": "   "})
        still = (data(admin.get(f"{path}/assessment")) or {}).get("projectLevel")
        check("7 a level set with a blank reason is refused (400) and the level stays critical", blank.status_code == 400 and still == "critical", blank.text[:300])

        set_ = admin.put(f"{path}/risk-level", json={"riskLevel": "high", "reason": REASON})
        s = data(set_) if set_.status_code == 200 else {}
        check(
            "8 the admin sets the level to high with a reason (200): critical before, high now, by hand",
            (s.get("previousLevel"), s.get("riskLevel"), s.get("levelSource")) == ("critical", "high", "manual"),
            set_.text[:300],
        )

        entries = data(admin.get("/v1/audit", params={"action": "risk_project.risk_level_set", "pageSize": 50})).get("data", [])
        mine = [e.get("detail") for e in entries if e.get("targetId") == pid]
        check(
            "9 the audit log keeps one level-set entry with the project's name, critical, high and the reason",
            mine == [{"name": project_name, "from": "critical", "to": "high", "reason": REASON}],
            mine or entries[:3],
        )

        seen = {"read": member.get(f"{path}/assessment").status_code, "answer": member.post(f"{path}/assessments", json={"answers": ANSWERS}).status_code}
        check("10 a builder of the team is refused reading and answering the assessment (403 each)", set(seen.values()) == {403}, seen)

        def waiting() -> tuple[int, int, int]:
            stats = data(admin.get(f"{path}/hub")).get("stats", {})
            overall = data(admin.get("/v1/risk/portfolio")).get("summary", {}).get("openQuestions", -1)
            return (overall, stats.get("openQuestions", -1), stats.get("questionsWaitingOnProject", -1))

        none_yet = waiting()
        aid = data(admin.get(f"{path}/assessment")).get("id")
        made_draft = admin.post(f"/v1/risk/assessments/{aid}/draft", json={"id": "rd_" + new_id()[3:]})
        items = data(made_draft).get("questions", []) if made_draft.status_code in (200, 201) else []
        asked = admin.post(f"/v1/risk/assessments/{aid}/draft/items/{items[0].get('id') if items else 'di_none'}/ask", json={"question": "Who reads every flagged claim?"})
        one = waiting()
        check(
            "12 one question sent to the project team: the portfolio reads one more waiting, the hub reads 1 and 1 waiting on the project",
            made_draft.status_code in (200, 201) and asked.status_code == 200 and (one[0] - none_yet[0], one[1], one[2]) == (1, 1, 1),
            {"draft": made_draft.status_code, "ask": asked.status_code, "before": none_yet, "after": one},
        )

        retaken = admin.post(f"{path}/assessments", json={"answers": ANSWERS})
        ended = waiting()
        check(
            "13 a retake ends the waiting question: the hub reads 0 and 0, and the portfolio is back to where it was",
            retaken.status_code == 201 and (ended[0], ended[1], ended[2]) == (none_yet[0], 0, 0),
            {"retake": retaken.status_code, "before": none_yet, "ended": ended},
        )

        def portfolio_sign_off() -> tuple[list[object], bool, object]:
            shown = data(admin.get("/v1/risk/portfolio"))
            approved = [p.get("id") for p in shown.get("projects", []) if p.get("status") == "approved"]
            listed = "medianDaysToSignOff" in (shown.get("notTracked") or [])
            return approved, listed, shown.get("summary", {}).get("medianDaysToSignOff")

        # Approved the way the Reviews queue's tool does it: each waiting review decided with the service token, the
        # sign-off asked for once the intake's own reviews are approved.
        svc = service_headers("platform", service="tools", team=target_team(), scopes=Settings().service_scopes.get("tools", []))
        decider = person("admin")

        def decide_waiting() -> list[int]:
            latest = data(admin.get(f"{path}/assessment")) or {}
            codes = []
            for review in latest.get("reviews", []):
                if review.get("status") == "waiting":
                    body = {"projectId": pid, "assessmentId": latest.get("id"), "decision": "approved", "decider": decider}
                    codes.append(admin.post(f"/v1/risk/reviews/{review.get('id')}/decision", json=body, headers=svc).status_code)
            return codes

        first = decide_waiting()
        asked_off = admin.post(f"{path}/sign-off", json={"id": "rr_" + new_id()[3:]})
        second = decide_waiting()
        approved_now, listed_now, median_now = portfolio_sign_off()
        check(
            "14 the project is approved through the Reviews queue's tool, so the Portfolio has an approved project",
            asked_off.is_success and set(first + second) == {200} and pid in approved_now,
            {"first": first, "sign_off": asked_off.status_code, "second": second, "approved": approved_now},
        )
        check(
            "15 with a project approved the sign-off time is a whole number (a same-day approval reads 0) and is not listed as not tracked",
            listed_now is False and isinstance(median_now, int),
            {"listed": listed_now, "median": median_now},
        )
    finally:
        gone = admin.delete(path)
        check("the project this run made is deleted", gone.status_code in (200, 204), gone.text[:200])

finish()
