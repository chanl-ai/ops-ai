"""uc-049 a write runs only after as many people as its policy names approve it, api layer:
docs/usecases/agents-service/write-approval-policy.md. agents-service runs on the scripted model with tools-service as
its gateway; the write calls the fake bank on https, so "it ran" and "nothing ran" are checked on the bank's side."""

from __future__ import annotations

import json
import time
from typing import Any

from fake_bank_https import HOST, fake_bank
from usecase_harness import (
    in_team,
    dev_user,
    AGENTS_PORT,
    TOOLS_PORT,
    agents,
    approve_tool_review,
    check,
    data,
    finish,
    new_agent,
    save_agent,
    service_headers,
    sse,
    tools,
)

# The fixture knowledge bases' team (seed_fixture_knowledge.py, the dev default): a chat sees only its own team's
# bases, so the chat runs in Operations.
TEAM = in_team("team_ops")

SECURITY = dev_user("Nadia Petrov", team="team_security")
MAYA, PRIYA = dev_user("Maya Okafor"), dev_user("Priya Shah")
RUN = int(time.time())
WRITE = f"freeze_account_{RUN}"
ACCOUNT = "CHQ-2219"


def published_module(gw: Any) -> str:
    """A module with one write whose policy needs two approvers, reviewed and published."""
    made = data(
        gw.post(
            "/v1/tool-modules/blank", json={"displayName": f"Accounts {RUN}", "name": f"accounts-{RUN}", "type": "http"}
        )
    )
    mid = made["id"]
    added = gw.post(
        f"/v1/tool-modules/{mid}/operations",
        json={
            "name": WRITE,
            "description": "Freeze an account",
            "access": "write",
            "method": "POST",
            "url": f"https://{HOST}/v1/accounts/{{accountId}}/holds",
        },
    )
    op_id = next(o["id"] for o in data(added)["operations"] if o["name"] == WRITE)
    # Approvals are off by default (2026-11-01): this use case proves the approval path, so the write's own
    # switch goes on with its two-approver policy.
    patched = gw.patch(f"/v1/tool-modules/{mid}/operations/{op_id}", json={"approvers": 2, "requiresApproval": True})
    check("the operation's policy is set to two approvers", patched.status_code == 200, patched.text[:200])
    data(gw.post(f"/v1/tool-modules/{mid}/reviews", json={"note": "uc-049"}))
    approve_tool_review(gw, mid, SECURITY)
    return str(mid)


def step_up(api: Any, who: dict[str, str]) -> str:
    """A step-up for `who`: approving a write two people approve asks each of them to re-authenticate."""
    return str(
        data(api.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers={**TEAM, **who}))["token"]
    )


def holds(bank: Any) -> list[dict[str, Any]]:
    return [r for r in bank.received if r["method"] == "POST" and r["path"] == f"/v1/accounts/{ACCOUNT}/holds"]


settings = {"OPS_AGENTS_URL": f"http://127.0.0.1:{AGENTS_PORT}"}
with (
    fake_bank() as bank,
    agents(gateway_url=f"http://127.0.0.1:{TOOLS_PORT}") as api,
    tools(settings={**bank.settings, **settings}, approval_rules=True) as gw,
):
    gw.post("/v1/egress/hosts", json={"value": HOST, "note": "uc-049 fake bank"})
    gw.post("/v1/egress/ranges", json={"value": bank.range, "note": "uc-049 fake bank network"})
    module_id = published_module(gw)
    # The read needs the tools:view scope, which agents-service's token carries for it, and names the owning team:
    # a request with no team sees only workspace tools. gw is the dev user, whose team is team_ops.
    policy = data(
        gw.get(f"/v1/tools/{WRITE}", headers=service_headers("tools", scopes=["tools:view"], team="team_ops"))
    )["approval"]
    check("tools-service answers the published policy: two approvers", policy.get("approvers") == 2, policy)

    time.sleep(31)  # agents-service keeps each tenant's tool list for 30 seconds
    agent = data(api.post("/v1/agents", json=new_agent(f"Freezer {RUN}", "Freezes accounts"), headers=TEAM))
    granted = data(save_agent(api, agent["id"], {"toolIds": [WRITE]}, headers=TEAM))
    api.post(
        f"/v1/agents/{agent['id']}/publish-requests",
        json={"version": granted["version"], "note": "uc-049"},
        headers=TEAM,
    )
    thread = data(api.post("/chat/threads", json={"agentId": agent["id"], "kbIds": []}, headers=TEAM))["id"]
    res = api.post(
        f"/chat/threads/{thread}/messages",
        json={"content": f"call {WRITE} {json.dumps({'accountId': ACCOUNT})}"},
        headers={**TEAM, "Accept": "text/event-stream"},
    )
    events = sse(res.text)
    widget = next(
        (e["widget"] for e in events if e.get("type") == "widget" and e["widget"]["kind"] == "approval"), None
    )
    check(
        "the write stops on an approval card that asks for a step-up",
        widget is not None and widget.get("stepUp") is True,
        widget or [e.get("type") for e in events],
    )
    url = f"/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{(widget or {}).get('id')}/actions"
    # The reviewer's queue lists the held write as waiting before anyone has approved it.
    queue = (data(api.get("/reviews", params={"view": "open"}, headers={**TEAM, **MAYA})) or {}).get("data") or []
    held = [r for r in queue if r.get("id") == thread]
    check(
        "the held write waits in the reviewer's Human Tasks",
        len(held) == 1 and held[0].get("status") in ("pending", "in_review") and not holds(bank),
        [(r.get("id"), r.get("status")) for r in queue],
    )

    first = api.post(url, json={"type": "approve", "stepUpToken": step_up(api, MAYA)}, headers={**TEAM, **MAYA})
    check(
        "after one approval the call waits for a second person and nothing reaches the bank",
        first.status_code == 200 and data(first)["state"] == "awaiting_second" and not holds(bank),
        (first.status_code, first.text[:200], len(holds(bank))),
    )
    again = api.post(url, json={"type": "approve", "stepUpToken": step_up(api, MAYA)}, headers={**TEAM, **MAYA})
    check(
        "the same person approving again does not count", again.status_code >= 400 and not holds(bank), again.text[:200]
    )
    second = api.post(url, json={"type": "approve", "stepUpToken": step_up(api, PRIYA)}, headers={**TEAM, **PRIYA})
    check(
        "a second, different person approves and the write runs once",
        second.status_code == 200 and data(second)["state"] == "approved" and len(holds(bank)) == 1,
        (second.status_code, second.text[:200], len(holds(bank))),
    )
    rows = data(gw.get("/v1/executions", params={"tool": WRITE}))["data"]
    check(
        "the gateway allowed it on a token naming two approvers",
        [(r["decision"], r["status"]) for r in rows] == [("allow", "ok")],
        rows,
    )

finish()
