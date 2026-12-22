# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1000 a risk admin creates a project, makes the Policy library and asks both, api layer:
docs/usecases/platform-service/a-risk-admin-creates-a-project.md. Needs the stack `make up` started with risk_area on
and saved projects (OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored). Risk projects have no delete yet, so the project and
the policy page stay; their names carry the run's prefix."""

from __future__ import annotations

import json
import secrets
from collections.abc import Generator

import httpx
from usecase_harness import check, client, data, finish, require_risk_stack, scratch, sign_in_again

POLICY = (
    "## Vendor model changes\n"
    "When a vendor changes the model behind a feature we use, the business owner must notify Model Risk within 10 "
    "business days. Model Risk re-runs the validation tests before the change goes live."
)
QUESTION = "Who must be told when a vendor changes the model, and within how many business days?"


def new_id(prefix: str, n: int) -> str:
    return prefix + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(n))


class StaleTokenRetry(httpx.Auth):
    """Another use case on the shared stack can change the team's roles while this one runs, which moves the permission
    version and makes the token this client signed in with stale: 401 `permissions_changed`, marked retryable. The call
    is sent once more on a new sign-in as the same role, which client() does and whose headers are used as they come;
    every other 401 is returned as it came."""

    requires_response_body = True

    def __init__(self, service: str, role: str) -> None:
        self.service = service
        self.role = role
        self.session: httpx.Headers | None = None

    @staticmethod
    def stale(res: httpx.Response) -> bool:
        if res.status_code != 401:
            return False
        try:
            error = res.json().get("error") or {}
        except ValueError:
            return False
        return error.get("code") == "permissions_changed" and error.get("retryable") is not False

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        if self.session is not None:
            request.headers.update(self.session)
        response = yield request
        if self.stale(response):
            sign_in_again(self.role)
            with client(self.service, self.role) as fresh:
                self.session = httpx.Headers(fresh.headers)
            request.headers.update(self.session)
            yield request


with scratch() as run, client("platform", "admin") as admin, client("kb", "admin") as kb, client(
    "platform", "builder"
) as member:
    admin.auth = StaleTokenRetry("platform", "admin")
    kb.auth = StaleTokenRetry("kb", "admin")
    member.auth = StaleTokenRetry("platform", "builder")
    require_risk_stack(admin)
    name = run.name("credit-limit-model")
    body = {"id": new_id("rp_", 12), "name": name, "kind": "model", "usesAi": True}
    made = admin.post("/v1/risk/projects", json=body)
    project = data(made) if made.status_code == 201 else {}
    check(
        "1 the admin creates a model project and it gets its own knowledge base (201)",
        made.status_code == 201 and project.get("kbId") == f"kb_{body['id']}" and project.get("residual") is None,
        made.text[:300],
    )

    again = admin.post("/v1/risk/projects", json=body)
    check(
        "2 the same create again answers the saved project (200), so a retried press makes no second one",
        again.status_code == 200 and data(again).get("id") == body["id"],
        again.text[:300],
    )

    clash = admin.post("/v1/risk/projects", json={**body, "id": new_id("rp_", 12), "name": name.upper()})
    err = clash.json().get("error", {}) if clash.status_code == 409 else {}
    check(
        "3 a second project with the same name in any case is refused with name_taken on the name field (409)",
        (err.get("code"), (err.get("details") or {}).get("field")) == ("name_taken", "name"),
        clash.text[:300],
    )

    corpus_res = admin.post("/v1/risk/corpus", json={"requestId": new_id("", 20)})
    corpus = data(corpus_res) if corpus_res.status_code in (200, 201) else {}
    check(
        "4 the admin makes the Policy library, or gets the one the team has (201 or 200, ready)",
        corpus.get("state") == "ready" and bool(corpus.get("kbId")),
        corpus_res.text[:300],
    )

    page = kb.post(f"/v1/knowledge-bases/{corpus.get('kbId')}/pages", json={"title": run.name("model-change-policy"), "text": POLICY})
    check("5 a policy page is added to the Policy library (201)", page.status_code == 201, page.text[:300])

    asked = admin.post(f"/v1/risk/projects/{body['id']}/answers", json={"question": QUESTION})
    answer = data(asked) if asked.status_code == 200 else {}
    roles = {c.get("role") for c in answer.get("citations", [])}
    check(
        "6 asking the project reads its own base and the corpus, and cites the corpus page labelled Policy library",
        answer.get("read") == [project.get("kbId"), corpus.get("kbId")]
        and any(c.get("role") == "corpus" and c.get("label") == "Policy library" for c in answer.get("citations", [])),
        {"status": asked.status_code, "read": answer.get("read"), "roles": sorted(r for r in roles if r)},
    )

    home = admin.post("/v1/risk/answers", json={"question": QUESTION})
    home_answer = data(home) if home.status_code == 200 else {}
    check(
        "7 asking from the Risk home reads the corpus alone",
        home_answer.get("read") == [corpus.get("kbId")] and bool(home_answer.get("citations")),
        {"status": home.status_code, "read": home_answer.get("read")},
    )

    refused = member.post(f"/v1/risk/projects/{body['id']}/answers", json={"question": QUESTION})
    check("8 a builder of the team, without access.manage, is refused the project's Ask (403)", refused.status_code == 403, refused.text[:200])

    reads = {
        "portfolio": "/v1/risk/portfolio",
        "project page": f"/v1/risk/projects/{body['id']}/hub",
        "Policy library": "/v1/risk/corpus",
    }
    admin_reads = {what: admin.get(path).status_code for what, path in reads.items()}
    check("9 the admin role reads the portfolio, the project page and the Policy library (200 each)", set(admin_reads.values()) == {200}, admin_reads)
    member_reads = {what: member.get(path).status_code for what, path in reads.items()}
    check("10 a builder is refused each of them (403)", set(member_reads.values()) == {403}, member_reads)

    found = admin.get("/v1/risk/owner-options", params={"search": "j.richardson"})
    james = next(iter(data(found).get("data", [])), {}).get("id") if found.status_code == 200 else None
    owned_body = {"id": new_id("rp_", 12), "name": run.name("fraud-alerts-model"), "kind": "model", "usesAi": True, "ownerUserId": james}
    owned = admin.post("/v1/risk/projects", json=owned_body)
    check(
        "11 the admin finds James among the owner options and makes him the owner of a new project (201)",
        bool(james) and owned.status_code == 201 and data(owned).get("ownerUserId") == james,
        {"options": found.status_code, "create": owned.text[:300]},
    )
    still_out = member.get(f"/v1/risk/projects/{owned_body['id']}/hub")
    check("12 owning it gives James no access: he is still refused the project page (403)", still_out.status_code == 403, still_out.text[:200])
    stranger = admin.post(
        "/v1/risk/projects",
        json={"id": new_id("rp_", 12), "name": run.name("no-such-owner"), "kind": "model", "usesAi": True, "ownerUserId": "usr_not_in_team"},
    )
    serr = stranger.json().get("error", {}) if stranger.status_code == 400 else {}
    check(
        "13 an owner who is not in the team is refused on the ownerUserId field (400)",
        (serr.get("details") or {}).get("field") == "ownerUserId",
        stranger.text[:300],
    )

    # Editing the project of step 1. Numbers 14 to 17 belong to the console steps of this use case.
    edit_path = f"/v1/risk/projects/{body['id']}"
    # A name that does not contain the first one, so step 21 can tell the old name in the log from the new.
    renamed = run.name("treasury-forecast-model")
    saved = admin.patch(edit_path, json={"revision": project.get("revision"), "name": renamed})
    after = data(saved) if saved.status_code == 200 else {}
    check(
        "18 the admin renames the project; the answer is the saved project at the next revision (200)",
        after.get("name") == renamed and after.get("revision") == 1 and after.get("kbId") == project.get("kbId"),
        saved.text[:300],
    )

    given = admin.patch(edit_path, json={"revision": 1, "ownerUserId": james}) if james else None
    handed = data(given) if given is not None and given.status_code == 200 else {}
    check(
        "19 the admin gives the project to James with the revision the rename answered (200, revision 2)",
        bool(james) and handed.get("ownerUserId") == james and handed.get("revision") == 2,
        given.text[:300] if given is not None else "no James among the owner options",
    )

    stale = admin.patch(edit_path, json={"revision": 0, "name": run.name("written-over")})
    stale_err = stale.json().get("error", {}) if stale.status_code == 409 else {}
    kept = admin.get(edit_path)
    check(
        "20 a save from a revision that is no longer the saved one is refused with stale_revision and changes nothing (409)",
        (stale_err.get("code"), (stale_err.get("details") or {}).get("revision"), (data(kept) or {}).get("name")) == ("stale_revision", 2, renamed),
        {"save": stale.text[:200], "read": kept.text[:200]},
    )

    log = admin.get("/v1/audit", params={"action": "risk_project.updated", "targetKind": "risk_project"})
    entries = [e for e in (data(log).get("data", []) if log.status_code == 200 else []) if e.get("targetId") == body["id"]]
    said = json.dumps([e.get("detail") for e in entries])
    check(
        "21 the audit log holds one risk_project.updated entry for each of the two saves, naming the old and the new name",
        len(entries) == 2 and name in said and renamed in said,
        {"status": log.status_code, "entries": len(entries), "said": said[:300]},
    )

    refused_edit = member.patch(edit_path, json={"revision": 2, "name": run.name("by-a-builder")})
    unchanged = admin.get(edit_path)
    read_back = data(unchanged) or {}
    check(
        "22 a builder of the team, without access.manage, is refused the edit (403) and the project reads back as saved",
        (refused_edit.status_code, read_back.get("name"), read_back.get("revision")) == (403, renamed, 2),
        {"edit": refused_edit.text[:200], "read": unchanged.text[:200]},
    )

    # Refused edits of the same project, each read back at revision 2 with the name of step 18. Numbers 23 to 25 belong
    # to the console steps.
    def saved_as_before() -> bool:
        held = data(admin.get(edit_path)) or {}
        return (held.get("name"), held.get("revision"), held.get("kind")) == (renamed, 2, "model")

    def refusal(res: httpx.Response) -> tuple[int, str | None, str | None]:
        e = res.json().get("error", {}) if res.status_code >= 400 else {}
        return res.status_code, e.get("code"), (e.get("details") or {}).get("field")

    taken = admin.patch(edit_path, json={"revision": 2, "name": owned_body["name"].upper()})
    check(
        "26 a rename onto the name of step 11's project in capitals is refused with name_taken (409) and nothing is saved",
        refusal(taken) == (409, "name_taken", "name") and saved_as_before(),
        taken.text[:300],
    )

    outsider = admin.patch(edit_path, json={"revision": 2, "ownerUserId": "usr_not_in_team"})
    check(
        "27 an owner who is not in the team is refused on the ownerUserId field (400) and nothing is saved",
        refusal(outsider)[0::2] == (400, "ownerUserId") and saved_as_before(),
        outsider.text[:300],
    )

    no_subject = admin.patch(edit_path, json={"revision": 2, "kind": "agent"})
    check(
        "28 a change of kind to agent with no agent named is refused on the subject field (400) and nothing is saved",
        refusal(no_subject)[0::2] == (400, "subject") and saved_as_before(),
        no_subject.text[:300],
    )

    same = admin.patch(edit_path, json={"revision": 2, "name": renamed, "kind": "model", "usesAi": True})
    log_after = admin.get("/v1/audit", params={"action": "risk_project.updated", "targetKind": "risk_project"})
    updates = [e for e in (data(log_after).get("data", []) if log_after.status_code == 200 else []) if e.get("targetId") == body["id"]]
    check(
        "29 a save that changes nothing answers the project at revision 2 and writes no third audit entry (200)",
        same.status_code == 200 and (data(same) or {}).get("revision") == 2 and len(updates) == 2,
        {"save": same.text[:200], "entries": len(updates)},
    )

    # The corpus is the team's own and outlives the run, so the page this run added is removed from it.
    page_id = data(page).get("id") if page.status_code == 201 else None
    gone = kb.delete(f"/v1/items/{page_id}") if page_id else None
    check("the policy page this run added is deleted from the Policy library", gone is not None and gone.status_code == 204, gone.text[:200] if gone is not None else "no page")

finish()
