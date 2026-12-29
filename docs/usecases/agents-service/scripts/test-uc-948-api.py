"""uc-948, api layer: docs/usecases/agents-service/agent-page-in-one-editor.md, steps 1 to 4 and 23. A builder saves an agent's
brief with every field, reads the prompt it makes (Never last), asks for a publish that waits for a reviewer, takes it
back, sends it again and saves meanwhile without the waiting version changing, and is told in one blocker shape what a
mentioned workflow lacks. Once the publish is approved the builder discards the next draft. A publish waits for a review."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, new_agent, save_agent, scratch

BRIEF: dict[str, Any] = {
    "purpose": "Answers cardholders about disputes.",
    "goal": "Every dispute ends with a clear next step.",
    "howToAnswer": "Keep answers short and say what you checked.",
    "handOff": ["The cardholder asks for a person", "The charge is over the card limit"],
    "examples": "Cardholder: Can I dispute a charge? You: Yes, tell me the date and the amount.",
    "never": ["Promise a refund before the review"],
    "success": ["The cardholder knows what happens next"],
}


def made(res: Any) -> dict[str, Any]:
    if res.status_code not in (200, 201):
        raise SystemExit(f"FAIL setup: {res.status_code} {res.text[:400]}")
    return data(res)


with scratch() as run, client("agents", "builder", run) as api:
    agent = made(api.post("/v1/agents", json=new_agent(run.name("dispute-desk"), "Answers disputes")))
    aid = str(agent["id"])
    saved = made(save_agent(api, aid, {"brief": BRIEF}))
    read = made(api.get(f"/v1/agents/{aid}"))
    same = {k: (read.get("brief") or {}).get(k) for k in BRIEF}
    check(
        "1 a brief with all seven fields saves and reads back the same",
        same == BRIEF and saved["promptMode"] == "brief",
        {k: (same.get(k), BRIEF[k]) for k in BRIEF if same.get(k) != BRIEF[k]},
    )

    shown = made(api.get(f"/v1/agents/{aid}/prompt", params={"version": read["version"]}))
    prompt = str(shown.get("prompt") or shown.get("text") or shown)
    heads = [h for h in ("# Who you are", "# Goal", "# How to answer", "# Hand off", "# Examples", "# Never") if h in prompt]
    check(
        "2 the prompt the brief makes has its bands in order and Never last",
        len(heads) == 6 and [prompt.index(h) for h in heads] == sorted(prompt.index(h) for h in heads) and heads[-1] == "# Never" and prompt.rindex("# ") == prompt.index("# Never"),
        (heads, prompt[-200:], list(shown)[:6]),
    )

    asked = made(api.post(f"/v1/agents/{aid}/publish-requests", json={"version": read["version"], "note": "first"}))
    waiting_before = next((v for v in made(api.get(f"/v1/agents/{aid}/versions")) if v["version"] == read["version"]), {})
    edited = save_agent(api, aid, {"brief": {**BRIEF, "goal": "A different goal."}})
    after_view = made(api.get(f"/v1/agents/{aid}"))
    waiting = next((v for v in made(api.get(f"/v1/agents/{aid}/versions")) if v["version"] == read["version"]), {})
    withdrawn = api.post(f"/v1/publish-requests/{asked['id']}/withdraw")
    again = api.post(f"/v1/agents/{aid}/publish-requests", json={"version": after_view["version"], "note": "again", "follows": asked["id"]})
    check(
        "3 a waiting version names its review, is never edited in place (a save opens the next one), and the request can be taken back and sent again",
        asked["status"] == "pending"
        and edited.status_code == 200
        and after_view["version"] == read["version"] + 1
        and (waiting.get("savedAt"), waiting.get("changes")) == (waiting_before.get("savedAt"), waiting_before.get("changes")) and waiting.get("state") == "in_review"
        and waiting.get("reviewId") == asked["id"]
        and withdrawn.status_code == 200
        and again.status_code == 201,
        (asked["status"], edited.status_code, after_view.get("version"), waiting.get("state"), waiting_before.get("state"), waiting.get("reviewId"), withdrawn.status_code, again.status_code, again.text[:200]),
    )

    mentions = made(api.post("/v1/agents", json=new_agent(run.name("workflow-desk"), "Starts a workflow")))
    made(save_agent(api, mentions["id"], {"brief": {**BRIEF, "howToAnswer": "Start the dispute with @workflow:ghost_dispute."}}))
    got = made(api.get(f"/v1/agents/{mentions['id']}/publish-check", params={"version": 1}))
    blockers = got.get("blockers") or []
    check(
        "4 a mentioned workflow the team lacks blocks the publish, in the one blocker shape",
        got["canRequest"] is False and blockers and {"code", "message"} <= set(blockers[0]),
        got,
    )

    # The second request is approved, so the agent has a live version to go back to.
    with client("agents", "approver", run) as reviewer:
        approved = made(reviewer.post(f"/v1/publish-requests/{data(again)['id']}/decision", json={"decision": "approved"}))
    live = after_view["version"]
    made(save_agent(api, aid, {"brief": {**BRIEF, "goal": "A goal nobody keeps."}}))
    draft = made(api.get(f"/v1/agents/{aid}"))
    dropped = api.delete(f"/v1/agents/{aid}/draft")
    now = made(api.get(f"/v1/agents/{aid}"))
    listed = [v["version"] for v in made(api.get(f"/v1/agents/{aid}/versions"))]
    check(
        "23 a discarded draft leaves the agent at its live version, with nothing newer in its versions",
        approved["status"] == "approved"
        and draft["version"] == live + 1
        and dropped.status_code == 200
        and now["version"] == live
        and (now.get("brief") or {}).get("goal") == "A different goal."
        and max(listed) == live,
        (approved["status"], live, draft["version"], dropped.status_code, dropped.text[:200], now.get("version"), listed),
    )

finish()
