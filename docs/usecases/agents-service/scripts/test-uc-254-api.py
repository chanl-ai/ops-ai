"""uc-254 a builder copies a task type and an API caller opens typed Human Tasks, api layer.

Doc: docs/usecases/agents-service/typed-human-tasks.md. The agents service and a workflow worker on the use case
database; no model is called.
"""

from __future__ import annotations

from typing import Any

from steps import required
from usecase_harness import dev_user, TEAM, agents, check, data, engine_worker, every_page, finish, until

CALLER = {**TEAM, **dev_user("lee@harborpine.example")}
REVIEWER = {**TEAM, **dev_user("m.okafor@harborpine.example")}
FACTS = [{"label": "Vendor", "value": "Acme Supplies"}, {"label": "New account", "value": "****4410"}]

with agents() as api, engine_worker("uc254"):
    # 1. The five general types are seeded. A seeded type is a system record: a caller holding workflows.manage (the
    # dev caller, as Builder and Admin since D59) saves a draft over it, and its published v1 stays what tasks open.
    types = every_page(api, "/v1/task-types", headers=CALLER)
    seeded = {t["id"] for t in types if t["origin"] == "seed"}
    check(
        "the five general types are seeded",
        {"generic_decision", "document_check", "write_approval", "acknowledgement", "data_entry"} <= seeded,
        sorted(seeded),
    )
    seed = required(api.get("/v1/task-types/write_approval", headers=CALLER), "read write_approval")["versions"][0]["record"]
    saved = api.put("/v1/task-types/write_approval/draft", json=seed, headers=CALLER)
    check(
        "a caller holding manage saves a draft over a seeded type; its published v1 stays",
        saved.status_code == 200 and data(saved)["publishedVersion"] == 1 and data(saved)["origin"] == "seed",
        saved.text[:200],
    )

    # 2. A copy with its own question, published as v1.
    header = {"region": "header", "bind": {"title": "Change the bank account for {vendor} to {account}?"}}
    props = {**seed["params"]["properties"], "vendor": {"type": "string"}, "account": {"type": "string"}}
    mine: dict[str, Any] = {
        "id": "vendor_bank_change",
        "copyOf": {"id": "write_approval"},
        "name": "Vendor bank change",
        # The question reads vendor and account, so those are required in place of the seed's title.
        "params": {**seed["params"], "properties": props, "required": ["vendor", "account", "call"]},
        "regions": [header, *seed["regions"][1:]],
    }
    made = api.post("/v1/task-types", json=mine, headers=CALLER)
    check(
        "a team copies write_approval (201, draft v1)",
        made.status_code == 201 and data(made)["version"] == 1,
        made.text[:200],
    )
    published = api.post("/v1/task-types/vendor_bank_change/publish", json={"version": 1}, headers=CALLER)
    check("its v1 is published", published.status_code == 200, published.text[:200])

    # 3. An API caller opens a task on it with no version: it pins v1.
    params = {"vendor": "Acme Supplies", "account": "****4410", "facts": FACTS}
    posted = api.post("/v1/tasks", json={"type": "vendor_bank_change", "params": params}, headers=CALLER)
    task = required(posted, "open a task on the copied type")
    check(
        "the task is opened (201) on v1 with a page URL that answers at once",
        # A post waits up to five seconds for the worker; on a loaded machine it answers "starting" and the page opens
        # once the worker reaches the step, which the reads below wait for.
        (task.get("version"), task.get("url", "")[:9]) == (1, "/reviews/") and task.get("status") in ("waiting", "starting"),
        posted.text[:300],
    )
    # The write itself was not passed: a warning, never a refusal.
    check(
        "a missing required value is a warning (call), not a refusal",
        [w["field"] for w in task.get("warnings", [])] == ["call"],
        task.get("warnings"),
    )

    # 4. The type moves on to v2; the open task keeps v1's question.
    v2 = {**required(api.get("/v1/task-types/vendor_bank_change", headers=CALLER), "read the copied type")["versions"][0]["record"]}
    v2["regions"] = [{"region": "header", "bind": {"title": "New bank details for {vendor}"}}, *v2["regions"][1:]]
    required(api.put("/v1/task-types/vendor_bank_change/draft", json=v2, headers=CALLER), "save the v2 draft")
    moved = api.post("/v1/task-types/vendor_bank_change/publish", json={"version": 2}, headers=CALLER)
    check("v2 is published", moved.status_code == 200, moved.text[:200])

    def opened() -> dict[str, Any] | None:
        res = api.get(f"/reviews/{task.get('id')}", headers=REVIEWER)
        return data(res) if res.status_code == 200 and data(res).get("task") else None

    review = until(opened) or {}
    typed = review.get("task") or {}
    regions = {r["region"]: r["data"] for r in typed.get("regions", [])}
    check(
        "the open task still shows v1's question",
        typed.get("type", {}).get("version") == 1
        and regions.get("header") == {"title": "Change the bank account for Acme Supplies to ****4410?"},
        typed.get("type"),
    )
    check(
        "its facts are drawn and the empty write region is left out",
        regions.get("facts") == {"facts": FACTS} and "write_preview" not in regions,
        list(regions),
    )
    check(
        "its actions come in the type's order with their consequence",
        [(a["label"], a["consequence"]) for a in typed.get("actions", [])]
        == [("Make the change", "The change is made now."), ("Decline", "Nothing changes.")],
        typed.get("actions"),
    )

    # 5. A value of the wrong kind is refused naming the field.
    wrong = api.post(
        "/v1/tasks", json={"type": "vendor_bank_change", "params": {**params, "facts": "Acme"}}, headers=CALLER
    )
    check(
        "a wrong-kind value is refused (422 invalid_task_params naming facts)",
        wrong.status_code == 422 and "facts" in wrong.text,
        wrong.text[:200],
    )

    # 6. A person declines it in Human Tasks; the caller reads the decision back.
    decided = api.post(
        f"/reviews/{task.get('id')}/decision",
        json={"decision": "rejected", "reason": "Call the vendor first"},
        headers=REVIEWER,
    )
    check("the reviewer declines it (200)", decided.status_code == 200, decided.text[:200])

    def done() -> dict[str, Any] | None:
        res = api.get(f"/v1/tasks/{task.get('id')}", headers=CALLER)
        return data(res) if res.status_code == 200 and data(res).get("action") else None

    state = until(done) or {}
    check(
        "the caller reads the action, reason and decider",
        (state.get("action"), state.get("reason"), state.get("decidedBy"))
        == ("reject", "Call the vendor first", "m.okafor@harborpine.example"),
        state,
    )

finish()
