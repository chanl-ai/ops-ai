# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1010 a risk admin keeps a risk register that is saved, api layer:
docs/usecases/platform-service/a-risk-admin-keeps-a-risk.md. Needs the stack `make up` started with risk_area on and
saved projects (OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored). The run deletes the project it made."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from usecase_harness import check, client, data, finish, scratch

ANSWERS = {
    "decides": "person",
    "personalData": "yes",
    "actsOnOutput": "unchecked",
    "vendorModel": "yes",
    "reach": "up_to_10000",
}


def new_id(prefix: str) -> str:
    return prefix + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(12))


with (
    scratch() as run,
    client("platform", "admin") as admin,
    client("platform", "admin") as later,
    client("platform", "builder") as member,
):
    pid = new_id("rp_")
    made = admin.post("/v1/risk/projects", json={"id": pid, "name": run.name("loan-letter-drafter"), "kind": "model", "usesAi": True})
    check("1 the admin adds the loan letter drafter (201)", made.status_code == 201, made.text[:300])
    path = f"/v1/risk/projects/{pid}"
    try:
        rid = new_id("re_")
        risk = {
            "id": rid,
            "title": "Letters quote a rate the customer was not offered",
            "category": "accuracy",
            "origin": "internal",
            "likelihood": 3,
            "impact": 5,
            "cause": "The model reads an old rate sheet",
        }
        added = admin.post(f"{path}/risks", json=risk)
        r = data(added) if added.status_code == 201 else {}
        check(
            "2 the admin adds a risk rated 3 by 5: score 15, band high, open (201)",
            (r.get("inherentScore"), r.get("band"), r.get("status")) == (15, "high", "open"),
            added.text[:300],
        )

        again = admin.post(f"{path}/risks", json=risk)
        check("3 the same add again answers 200 with the saved risk, no second one", again.status_code == 200 and data(again).get("id") == rid, again.text[:300])

        seen = data(later.get(f"{path}/risks")).get("data", [])
        check("4 a second session reads the register from the server: one risk, the same title", [e.get("title") for e in seen] == [risk["title"]], seen)

        edited = admin.patch(f"{path}/risks/{rid}", json={"revision": r.get("revision"), "residualLikelihood": 1, "residualImpact": 4})
        e = data(edited) if edited.status_code == 200 else {}
        check("5 the admin records the residual rating 1 by 4: score 4, band low (200)", (e.get("residualScore"), e.get("band")) == (4, "low"), edited.text[:300])

        stale = later.patch(f"{path}/risks/{rid}", json={"revision": r.get("revision"), "title": "An older edit"})
        check("6 an edit from the revision before is refused (409 stale_revision)", stale.status_code == 409 and "stale_revision" in stale.text, stale.text[:300])

        closed = admin.post(f"{path}/risks/{rid}/close", json={"revision": e.get("revision")})
        check("7 the admin closes the risk; it stays in the register as closed (200)", closed.status_code == 200 and data(closed).get("status") == "closed", closed.text[:300])

        sent = admin.post(f"{path}/assessments", json={"answers": ANSWERS})
        reviews = data(sent).get("reviews", []) if sent.status_code == 201 else []
        check(
            "8 the intake asks for a privacy and a vendor review, each waiting with its own id (201)",
            sorted(x.get("kind") for x in reviews) == ["privacy", "vendor"]
            and all(x.get("status") == "waiting" and x.get("id") for x in reviews),
            sent.text[:300],
        )

        decision = {"projectId": pid, "assessmentId": data(sent).get("id"), "decision": "approved", "decider": "j.lee@bank.example"}
        person = admin.post(f"/v1/risk/reviews/{reviews[0].get('id') if reviews else 'rr_none'}/decision", json=decision)
        check("9 a person cannot decide a review by calling AI Risk directly (403 service_required)", person.status_code == 403 and "service_required" in person.text, person.text[:300])

        refused = {"read": member.get(f"{path}/risks").status_code, "add": member.post(f"{path}/risks", json={**risk, "id": new_id("re_")}).status_code}
        check("10 a builder of the team is refused reading and adding risks (403 each)", set(refused.values()) == {403}, refused)

        def counts() -> tuple[int, int, int]:
            s = data(admin.get("/v1/risk/portfolio")).get("summary", {})
            return (s.get("openRisks", -1), s.get("mitigationsOverdue", -1), s.get("projectsWithOverdueMitigations", -1))

        yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
        before = counts()
        three = []
        for n, due in enumerate((None, None, yesterday)):
            body = {**risk, "id": new_id("re_"), "title": f"Portfolio count risk {n}", **({"dueOn": due} if due else {})}
            made_risk = admin.post(f"{path}/risks", json=body)
            three.append(data(made_risk) if made_risk.status_code == 201 else {})
        after = counts()
        check(
            "11 three more open risks, one due yesterday: the portfolio reads 3 more open, 1 more overdue, 1 more project with an overdue mitigation",
            tuple(a - b for a, b in zip(after, before)) == (3, 1, 1),
            {"before": before, "after": after},
        )

        closed_one = admin.post(f"{path}/risks/{three[0].get('id')}/close", json={"revision": three[0].get("revision")})
        check(
            "12 one of them closed: the next read says 2 more open than before and the overdue counts do not move",
            closed_one.status_code == 200 and tuple(a - b for a, b in zip(counts(), before)) == (2, 1, 1),
            {"closed": closed_one.status_code, "now": counts(), "before": before},
        )
    finally:
        gone = admin.delete(path)
        check("the project this run made is deleted", gone.status_code in (200, 204), gone.text[:200])

finish()
