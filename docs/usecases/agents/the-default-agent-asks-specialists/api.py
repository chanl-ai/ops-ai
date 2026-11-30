# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-128 the default agent asks specialists, api layer: docs/usecases/agents/the-default-agent-asks-specialists/page.md,
steps 1 to 3.

A team admin makes a published agent the team's default; a chat started with no agent runs on it, and a person hands
the chat to a second agent and back. A builder may read the default and not change it. The default is put back as it
was when the run ends. No model is called: the asks, budgets and drafts are the service tests named in the page."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, scratch


def publish(api: httpx.Client, name: str) -> str:
    made = data(api.post("/v1/agents", json={"name": name, "role": "Answers a bank's questions"}))
    live = api.post(f"/v1/agents/{made['id']}/publish-requests", json={"version": made["version"], "note": "default"})
    assert live.status_code == 201, live.text[:300]
    return str(made["id"])


with scratch() as run, client("agents", "builder", run) as api, client("agents", "admin") as admin:
    was: dict[str, Any] = data(admin.get("/v1/chat/default-agent"))
    try:
        front = publish(api, run.name("front-desk"))
        specialist = publish(api, run.name("dispute-desk"))

        seen = data(api.get("/v1/chat/default-agent"))
        refused = api.put("/v1/chat/default-agent", json={"agentId": front})
        check(
            "1 a builder reads the team's default and may not change it: canChange is false and the PUT is a 403",
            seen["canChange"] is False and refused.status_code == 403,
            {"canChange": seen["canChange"], "put": refused.status_code},
        )

        set_ = admin.put("/v1/chat/default-agent", json={"agentId": front})
        thread = data(api.post("/chat/threads", json={"kbIds": []}))
        check(
            "2 an admin sets the default and a chat started with no agent runs on it",
            set_.status_code == 200 and thread["agentId"] == front,
            {"set": set_.status_code, "chat": thread["agentId"], "default": front},
        )

        url = f"/chat/threads/{thread['id']}"
        moved = data(api.patch(url, json={"agentId": specialist}))
        back = data(api.patch(url, json={"agentId": front}))
        check(
            "3 handing the chat to the specialist names the agent it started on, and Back clears it",
            (moved["agentId"], moved.get("startAgentId"), back["agentId"], back.get("startAgentId"))
            == (specialist, front, front, None),
            {"moved": [moved["agentId"], moved.get("startAgentId")], "back": [back["agentId"], back.get("startAgentId")]},
        )
    finally:
        restored = admin.put("/v1/chat/default-agent", json={"agentId": was["agentId"]})
        check("the team's default is put back", restored.status_code == 200, restored.text[:200])
finish()
