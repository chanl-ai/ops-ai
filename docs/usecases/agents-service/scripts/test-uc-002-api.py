"""uc-002 write tool pauses, approval resumes with step-up, api layer:
docs/usecases/agents-service/write-tool-approval-step-up.md."""

from __future__ import annotations

import json

from usecase_harness import agents, check, data, finish, in_team, sse

# The dev user asks and approves: the dev header caller holds every cell, Approvals · decide included, so the step-up
# check is what refuses or lets the approval through.

# The fixture knowledge bases' team (seed_fixture_knowledge.py, the dev default): a chat sees only its own team's
# bases, so the chat runs in Operations.
TEAM = in_team("team_ops")

with agents() as api:
    thread = data(api.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=TEAM))
    res = api.post(
        f"/chat/threads/{thread['id']}/messages",
        json={"content": "Place a 24-hour hold on wire W-88213"},
        headers={**TEAM, "Accept": "text/event-stream"},
    )
    events = sse(res.text)
    widget = next((e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval"), None)
    check("write tool paused on an approval widget", widget is not None, [e["type"] for e in events])
    assert widget is not None
    check("widget is pending and asks for a step-up", widget["state"] == "pending" and widget["stepUp"] is True, widget)
    gated = next((e["call"] for e in events if e["type"] == "tool_end"), {})
    check("call routed to Fraud Operations", gated.get("gated", {}).get("reviewers") == "Fraud Operations", gated)

    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"
    # Non-vacuous: the same approve without a step-up token must be refused, so a pass below proves the token counted.
    refused = api.post(url, json={"type": "approve"}, headers=TEAM)
    check(
        "approve without step-up is refused (422)",
        refused.status_code == 422 and "step-up" in refused.json()["error"]["message"],
        refused.text[:200],
    )
    fake = api.post(url, json={"type": "approve", "stepUpToken": "stepup_test"}, headers=TEAM)
    check("approve with an unsigned step-up is refused (422)", fake.status_code == 422, fake.text[:200])
    minted = api.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=TEAM)
    check("step-up minted by re-authenticating (200)", minted.status_code == 200, minted.text[:200])
    token = data(minted)["token"]
    approved = api.post(url, json={"type": "approve", "stepUpToken": token}, headers=TEAM)
    check(
        "approve with step-up succeeds",
        approved.status_code == 200 and data(approved)["state"] == "approved",
        approved.text[:200],
    )
    again = api.post(url, json={"type": "approve", "stepUpToken": token}, headers=TEAM)
    check("a second decision is refused (409)", again.status_code == 409, again.status_code)

    messages = data(api.get(f"/chat/threads/{thread['id']}", headers=TEAM))["messages"]
    last = messages[-1]
    check("run resumed and the hold is in place", "hold is in place" in last["content"], last["content"])
    call = (last.get("toolCalls") or [{}])[0]
    check(
        "tool ran once with a reference",
        call.get("status") == "success" and str(call.get("output", {}).get("reference", "")).startswith("NB-"),
        call,
    )

    # The same hold, asked for by a helper: the chat's agent asks the fraud agent, whose change waits on the chat.
    api.put("/v1/chat/default-agent", json={"agentId": "ag_branch"}, headers=TEAM)
    asking = data(api.post("/chat/threads", json={"kbIds": []}, headers=TEAM))["id"]
    question = json.dumps({"question": "Place a 24-hour hold on wire W-88213"})
    api.post(
        f"/chat/threads/{asking}/messages",
        json={"content": f"call agent__ag_fraud {question}"},
        headers={**TEAM, "Accept": "text/event-stream"},
        timeout=120,
    )
    waiting = [r["id"] for r in data(api.get("/reviews", params={"view": "open"}, headers=TEAM))["data"]]
    minted = data(api.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=TEAM))["token"]
    sent = {"decision": "approved", "reason": "The payee is unknown.", "stepUpToken": minted}
    decided = [api.post(f"/reviews/{asking}/decision", json=sent, headers=TEAM) for _ in range(2)]
    check(
        "a helper's change waits on the chat, and the same decision twice is one decision",
        waiting == [asking] and [d.status_code for d in decided] == [200, 200],
        {"waiting": waiting, "decided": [d.text[:300] for d in decided]},
    )
    shown = data(api.get(f"/chat/threads/{asking}", headers=TEAM))["messages"]
    resolved = data(api.get("/reviews", params={"view": "resolved"}, headers=TEAM))["data"]
    review = [data(api.get(f"/reviews/{asking}", headers=TEAM)), *[r for r in resolved if r["id"] == asking]]
    said = [(r["status"], r["decisionReason"]) for r in review]
    said += [(w["state"], w["reason"]) for m in shown for w in m.get("widgets") or [] if w["kind"] == "approval"]
    check(
        "the review, the resolved list and the chat's card show the decision and its reason",
        said == [("approved", sent["reason"])] * 3,
        said,
    )
    outputs = [c["output"] for m in shown for c in m.get("toolCalls") or []]
    check(
        "the chat goes on with the helper's answer",
        outputs[-1].get("status") == "answered" and "hold is in place" in outputs[-1].get("answer", ""),
        outputs,
    )

finish()
