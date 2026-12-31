"""uc-002 write tool pauses and an approval resumes it, api layer:
docs/usecases/agents-service/write-tool-approval-step-up.md.

The model is the fake OpenAI behind this run's models-service. It answers a follow-up only from what the request still
carries: the result of an earlier call, or the passages found beside an earlier question. The last part publishes a
tool that asks for a step-up, on the scripted model with tools-service as the gateway and the fake bank behind it."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from fake_bank_https import HOST, fake_bank
from main_chains import ACCOUNT, MAYA, agent_with, holds, publish_bank_module
from usecase_harness import AGENTS_PORT, TOOLS_PORT, agents, check, data, fake_openai, finish, in_team, local_url
from usecase_harness import models, sse, tools

# The dev user asks and approves: the dev header caller holds every cell, Approvals · decide included. In the last part
# tools-service has the approval rules and refuses an asker's own approval, so Maya approves there.

# The fixture knowledge bases' team (seed_fixture_knowledge.py, the dev default): a chat sees only its own team's
# bases, so the chat runs in Operations.
TEAM = in_team("team_ops")
CHAT = {"agentId": "ag_fraud", "kbIds": ["kb_people"]}

# The stored conversation masks the account number, so a follow-up knows the account by its holder.
BALANCE = r"holder\W+(?P<who>\w+ \w+).*?balance\W+(?P<sum>\$[\d,.]*\d)"
APPROVED = r"reviewed this call and approved it.*?(?P<ref>NB-\w+)"
DECLINED = "reviewed this call and declined it"
PASSAGE = r"\[(?P<n>\d+)\][^\[\]]*(?P<limit>\$25,000)"
# The first rule that applies answers. `known` reads the results of earlier calls, `before` the earlier messages.
RULES = [
    {"when": "whose account did you look up", "known": BALANCE, "text": "I looked up {who}: {sum}."},
    {
        "when": "what did you do with wire W-88213",
        "known": f"{BALANCE}.*{APPROVED}",
        "text": "I found {sum}, and once a reviewer approved it I placed hold {ref} on the wire.",
    },
    {"when": "is wire W-88214 on hold", "known": DECLINED, "text": "No. A reviewer declined it: no hold was placed."},
    {"when": "which limit did you find", "before": PASSAGE, "text": "I found {limit} [{n}]."},
    {
        "when": "whose account did you look up|what did you do with|is wire W-88214 on hold|which limit did you find",
        "text": "I have no record of that.",
    },
    {"when": r"Look up account (?P<id>CHQ-\d+)", "tool": "lookup_account", "arguments": {"query": "{id}"}},
    {"after": "lookup_account", "result": BALANCE, "text": "The balance is {sum}."},
    {
        "when": r"Place a 24-hour hold on wire (?P<wire>W-\d+)",
        "tool": "place_wire_hold",
        "arguments": {
            "wireId": "{wire}",
            "action": "hold",
            "hours": 24,
            "reason": "First wire to a payee added this morning.",
        },
    },
    {"after": "place_wire_hold", "result": DECLINED, "text": "A reviewer declined it, so no hold was placed."},
    {"after": "place_wire_hold", "result": APPROVED, "text": "The hold is in place."},
    {"when": f"{PASSAGE}.*daily wire limit", "text": "The daily wire limit is {limit} [{n}]."},
]


def say(thread_id: str, text: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One message: its events, and the reply as a reload of the chat reads it."""
    res = api.post(
        f"/chat/threads/{thread_id}/messages",
        json={"content": text},
        headers={**TEAM, "Accept": "text/event-stream"},
    )
    return sse(res.text), data(api.get(f"/chat/threads/{thread_id}", headers=TEAM))["messages"][-1]


rules = tempfile.TemporaryDirectory(prefix="uc002-")
(Path(rules.name) / "script.json").write_text(json.dumps({"rules": RULES}))
with (
    fake_openai(Path(rules.name)) as fake_url,
    models({"OPS_MODELS_FAKE_OPENAI_URL": fake_url}) as models_url,
    agents(models_url=models_url, models_key="mk_dev_agents") as api,
):
    thread = data(api.post("/chat/threads", json=CHAT, headers=TEAM))
    _, looked = say(thread["id"], "Look up account CHQ-2219. What is its balance?")
    _, named = say(thread["id"], "Without looking again: whose account did you look up, and what did you find?")
    check(
        "a follow-up names what the agent looked up and calls nothing",
        [c["name"] for c in looked.get("toolCalls") or []] == ["lookup_account"]
        and "Priya Natarajan" in named["content"]
        and "18,412.06" in named["content"]
        and not named.get("toolCalls"),
        (looked["content"], named["content"], named.get("toolCalls")),
    )

    events, _ = say(thread["id"], "Place a 24-hour hold on wire W-88213")
    widget = next((e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval"), None)
    check("write tool paused on an approval widget", widget is not None, [e["type"] for e in events])
    assert widget is not None
    check(
        "widget is pending and asks for no step-up, though two people approve this tool's calls",
        widget["state"] == "pending" and not widget.get("stepUp"),
        widget,
    )
    gated = next((e["call"] for e in events if e["type"] == "tool_end"), {})
    check("call routed to Fraud Operations", gated.get("gated", {}).get("reviewers") == "Fraud Operations", gated)

    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"
    approved = api.post(url, json={"type": "approve"}, headers=TEAM)
    check(
        "approve succeeds without signing in again",
        approved.status_code == 200 and data(approved)["state"] == "approved",
        approved.text[:200],
    )
    again = api.post(url, json={"type": "approve"}, headers=TEAM)
    check("a second decision is refused (409)", again.status_code == 409, again.status_code)

    messages = data(api.get(f"/chat/threads/{thread['id']}", headers=TEAM))["messages"]
    last = messages[-1]
    check("run resumed and the hold is in place", "hold is in place" in last["content"], last["content"])
    call = (last.get("toolCalls") or [{}])[0]
    reference = str(call.get("output", {}).get("reference", ""))
    check(
        "tool ran once with a reference",
        call.get("status") == "success" and reference.startswith("NB-"),
        call,
    )

    _, both = say(thread["id"], "Without looking: what balance did you find, and what did you do with wire W-88213?")
    check(
        "after the approved change the agent still knows the lookup and the change, and calls nothing",
        "18,412.06" in both["content"]
        and bool(reference)
        and reference in both["content"]
        and "approved" in both["content"]
        and not both.get("toolCalls"),
        (both["content"], both.get("toolCalls")),
    )

    events, _ = say(thread["id"], "Place a 24-hour hold on wire W-88214")
    card = next((e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval"), {})
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{card.get('id')}/actions"
    declined = api.post(url, json={"type": "reject", "reason": "The payee is known."}, headers=TEAM)
    went_on = data(api.get(f"/chat/threads/{thread['id']}", headers=TEAM))["messages"][-1]
    _, later = say(thread["id"], "Without looking: is wire W-88214 on hold?")
    check(
        "after a declined change the agent says it was not made, then and in the next message",
        declined.status_code == 200
        and "no hold was placed" in went_on["content"]
        and "no hold was placed" in later["content"]
        and not later.get("toolCalls"),
        (declined.status_code, went_on["content"], later["content"], later.get("toolCalls")),
    )

    policy = data(api.post("/chat/threads", json=CHAT, headers=TEAM))
    _, answered = say(policy["id"], "What is the daily wire limit for a personal account?")
    _, kept = say(policy["id"], "Which limit did you find for my last question?")
    check(
        "a follow-up on an answer from the knowledge base keeps the figure and its source, and calls nothing",
        "$25,000" in answered["content"]
        and "$25,000" in kept["content"]
        and bool(kept.get("citations"))
        and not kept.get("toolCalls"),
        (answered["content"], kept["content"], kept.get("citations"), kept.get("toolCalls")),
    )

# A helper's change, on the scripted model.
with agents() as api:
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

RUN = int(time.time())
APPROVER = {**TEAM, **MAYA}
with (
    fake_bank() as bank,
    agents(gateway_url=local_url(TOOLS_PORT)) as api,
    tools(settings={**bank.settings, "OPS_AGENTS_URL": local_url(AGENTS_PORT)}, approval_rules=True) as gw,
):
    for path, value in (("hosts", HOST), ("ranges", bank.range)):
        gw.post(f"/v1/egress/{path}", json={"value": value, "note": "uc-002 fake bank"})
    _, _, write = publish_bank_module(gw, RUN, approval=True, step_up=True)
    agent = agent_with(api, RUN, [write])
    thread = data(api.post("/chat/threads", json={"agentId": agent, "kbIds": []}, headers=TEAM))
    events, _ = say(thread["id"], f"call {write} {json.dumps({'accountId': ACCOUNT})}")
    card = next((e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval"), {})
    check("a tool set to ask for a step-up says so on its approval widget", card.get("stepUp") is True, card)
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{card.get('id')}/actions"
    refused = api.post(url, json={"type": "approve"}, headers=APPROVER)
    unsigned = api.post(url, json={"type": "approve", "stepUpToken": "stepup_test"}, headers=APPROVER)
    check(
        "that tool's approval is refused (422) with no step-up and with an unsigned one, and nothing reaches the bank",
        (refused.status_code, unsigned.status_code) == (422, 422)
        and "step-up" in refused.json()["error"]["message"]
        and not holds(bank),
        (refused.text[:200], unsigned.text[:200], len(holds(bank))),
    )
    # Non-vacuous pair: the same person approves the same call with a step-up, so the refusal is about the step-up alone.
    token = data(api.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=APPROVER))["token"]
    approved = api.post(url, json={"type": "approve", "stepUpToken": token}, headers=APPROVER)
    check(
        "the same approval with a step-up succeeds and the write runs once",
        approved.status_code == 200 and data(approved)["state"] == "approved" and len(holds(bank)) == 1,
        (approved.text[:200], len(holds(bank))),
    )

finish()
