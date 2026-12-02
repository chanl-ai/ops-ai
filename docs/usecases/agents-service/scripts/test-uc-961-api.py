# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-961 a chat answer from a code tool draws and reloads, api layer:
docs/usecases/agents-service/a-chat-answer-from-a-code.md.

tools-service with the runner and agents-service on the scripted model. A builder publishes a Python function that
totals an invoice and gives it to an agent; a person asks the agent, which calls the function. The code tool answers
with its run trace beside its output; the reply streams to the end and the conversation reloads with the call."""

from __future__ import annotations

import secrets
from typing import Any

import httpx
from usecase_harness import TEAM, TOOLS_PORT, agents, approve_tool_review, check, data, finish, runner, sse, tools

SECURITY = {"X-Dev-User": "Nadia Petrov", "X-Team-Id": "team_security"}
FUNCTION = "uc952_invoice_total"
SOURCE = """
def main(input):
    lines = [{"item": "Freight", "amount": 1200}, {"item": "Handling", "amount": 300}]
    return {"invoice": input.get("invoice", "INV-2"), "total": sum(x["amount"] for x in lines), "lines": lines}
"""

with (
    agents(gateway_url=f"http://127.0.0.1:{TOOLS_PORT}") as api,
    runner() as runner_url,
    tools(settings={"OPS_RUNNER_URL": runner_url}) as gw,
):
    for m in data(gw.get("/v1/tool-modules", params={"search": "uc961", "pageSize": 50}))["data"]:
        gw.delete(f"/v1/tool-modules/{m['id']}")
    function = {
        "name": FUNCTION,
        "description": "Totals an invoice's lines",
        "access": "read",
        "input": [{"name": "invoice", "type": "string", "required": False}],
        "code": {"source": SOURCE, "bindings": [], "secrets": [], "limits": {"memoryMb": 128, "timeS": 2, "calls": 1}},
    }
    module = data(
        gw.post(
            "/v1/tool-modules",
            json={"name": f"uc961-{secrets.token_hex(2)}", "displayName": "uc961 Invoices", "system": "Invoices",
                  "type": "code", "endpoint": "", "function": function},
            headers=TEAM,
        )
    )  # fmt: skip
    data(gw.post(f"/v1/tool-modules/{module['id']}/reviews", json={"note": "uc-961"}, headers=TEAM))
    approve_tool_review(gw, module["id"], SECURITY)

    made = api.post("/v1/agents", json={"name": f"Invoice desk {secrets.token_hex(2)}", "role": "Drafted"}, headers=TEAM)
    agent = str(data(made)["id"])
    path = f"/v1/agents/{agent}/spec"
    view: dict[str, Any] = data(api.get(path, headers=TEAM)) or {}
    spec = {**view["spec"], "toolIds": [FUNCTION]}
    saved = api.put(path, json={"spec": spec, "baseVersion": view["version"], "baseDigest": view["digest"]}, headers=TEAM)
    published = api.post(
        f"/v1/agents/{agent}/publish-requests", json={"version": (data(saved) or {}).get("version"), "note": "uc-961"},
        headers=TEAM,
    )  # fmt: skip
    check(
        "1 the agent is given the code tool and published",
        saved.status_code == 200 and published.status_code == 201 and data(published)["status"] == "approved",
        {"saved": saved.text[:300], "published": published.text[:300]},
    )

    thread = str(data(api.post("/chat/threads", json={"agentId": agent, "kbIds": []}, headers=TEAM))["id"])
    try:
        asked = api.post(
            f"/chat/threads/{thread}/messages",
            json={"content": f"What is the total of invoice INV-2? (action: {FUNCTION}, invoice: INV-2)"},
            headers={**TEAM, "Accept": "text/event-stream"},
            timeout=120,
        )
        status, body = asked.status_code, asked.text
    except httpx.RemoteProtocolError as e:
        # The stream ending with no last frame: what a person sees as "connection dropped".
        status, body = 0, f"connection dropped: {e}"
    frames = sse(body) if status == 200 else []
    kinds = [str(f.get("type")) for f in frames]
    ended = next((f for f in frames if f.get("type") in ("done", "error")), {})
    calls = [f["call"] for f in frames if f.get("type") == "tool_end"]
    check(
        "2 the reply calls the code tool and streams to its end",
        status == 200 and ended.get("type") == "done" and any(c.get("name") == FUNCTION for c in calls),
        {"http": status, "kinds": kinds, "ended": ended, "calls": calls, "body": body[:200]},
    )

    reread = api.get(f"/chat/threads/{thread}", headers=TEAM)
    stored = (data(reread) or {}).get("messages") or []
    reply = stored[-1] if stored else {}
    check(
        "3 the conversation reloads with the call, its output drawn as a table and no card made from the run trace",
        reread.status_code == 200
        and any(c.get("name") == FUNCTION and c.get("status") == "success" for c in reply.get("toolCalls") or [])
        and not reply.get("widgets")
        and [p.get("type") for p in reply.get("parts") or []] == ["widget"],
        {"http": reread.status_code, "calls": reply.get("toolCalls"), "widgets": reply.get("widgets"), "parts": [p.get("type") for p in reply.get("parts") or []]},
    )
finish()
