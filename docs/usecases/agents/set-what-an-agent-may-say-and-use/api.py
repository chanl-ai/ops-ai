# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-085 set what an agent may say and use, api layer:
docs/usecases/agents/set-what-an-agent-may-say-and-use/page.md, steps 1 to 4.

A builder writes a guardrail, publishes it and pins version 1 on an agent; a second published version does not move the
pin. The agent's caller limits refuse a default outside its range, naming the limit, and a saved set rides on the
publish request. Switching personal-data masking off does not go live with the publish: it waits for a reviewer. The
answers a guardrail or a mask changes need the model, so they are service tests named on the page."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, save_agent, scratch

with scratch() as run, client("agents", "builder", run) as api, client("agents", "approver", run) as reviewer:
    guardrail = data(
        api.post(
            "/v1/guardrails",
            json={"name": run.name("no-tax-advice"), "topics": ["tax advice"], "message": "I cannot give tax advice."},
        )
    )
    gid = guardrail["id"]
    # A guardrail goes live only when a second person approves it: the reviewer decides, the builder does not.
    first = api.post(f"/v1/guardrails/{gid}/publish-requests", json={"version": 1, "note": "first"})
    assert first.status_code == 201, first.text[:300]
    decided = reviewer.post(f"/v1/guardrails/{gid}/publish-requests/{data(first)['pendingRequestId']}/decision", json={"decision": "approved"})
    assert decided.status_code == 200, decided.text[:300]
    agent = data(api.post("/v1/agents", json={"name": run.name("tips-desk"), "role": "Answers account questions"}))
    pinned = save_agent(api, agent["id"], {"guardrailPins": [{"guardrailId": gid, "version": 1, "enabled": True}]})
    edit = api.patch(f"/v1/guardrails/{gid}", json={"message": "I cannot give tax advice. An adviser can.", "note": "Points to an adviser"})
    assert edit.status_code == 200, edit.text[:300]
    second = api.post(f"/v1/guardrails/{gid}/publish-requests", json={"version": 2, "note": "second"})
    assert second.status_code == 201, second.text[:300]
    reviewer.post(f"/v1/guardrails/{gid}/publish-requests/{data(second)['pendingRequestId']}/decision", json={"decision": "approved"})
    seen = data(api.get(f"/v1/agents/{agent['id']}"))
    named = data(api.get(f"/v1/guardrails/{gid}"))
    check(
        "1 the agent keeps version 1 of its guardrail after version 2 is published",
        first.status_code == 201
        and second.status_code == 201
        and pinned.status_code == 200
        and named["publishedVersion"] == 2
        and [(p["guardrailId"], p["version"]) for p in seen["guardrailPins"]] == [(gid, 1)],
        {"published": named.get("publishedVersion"), "pins": seen.get("guardrailPins")},
    )

    before = seen["version"]
    wide: dict[str, Any] = {**seen["limits"], "temperature": {"min": 0, "max": 0.7, "default": 0.9}}
    refused = save_agent(api, agent["id"], {"limits": wide})
    unchanged = data(api.get(f"/v1/agents/{agent['id']}"))["version"]
    check(
        "2 a default outside its range is refused naming the limit, and nothing is saved",
        refused.status_code == 422
        and refused.json()["error"]["code"] == "invalid_limits"
        and refused.json()["error"]["message"].startswith("limits.temperature.default")
        and unchanged == before,
        {"http": refused.status_code, "body": refused.text[:200], "version": (before, unchanged)},
    )

    fixed = {**seen["limits"], "temperature": {"min": 0, "max": 0.7, "default": 0.4}}
    saved = data(save_agent(api, agent["id"], {"limits": fixed, "guardrails": {**seen["guardrails"], "maxToolCallsPerTurn": None, "maxModelCallsPerTurn": 40}}))
    review = data(api.post(f"/v1/agents/{agent['id']}/publish-requests", json={"version": saved["version"], "note": "Caller limits"}))
    check(
        "3 the saved limits ride on the publish request, and an empty cap saves as no cap",
        saved["limits"]["temperature"] == {"min": 0, "max": 0.7, "default": 0.4}
        and (review.get("agentPublish") or {}).get("limits") == saved["limits"]
        and saved["guardrails"]["maxToolCallsPerTurn"] is None
        and saved["guardrails"]["maxModelCallsPerTurn"] == 40,
        {"saved": saved.get("limits"), "review": (review.get("agentPublish") or {}).get("limits"), "caps": saved.get("guardrails")},
    )

    masked = seen["guardrails"]["redactPii"]
    off = data(save_agent(api, agent["id"], {"guardrails": {**saved["guardrails"], "redactPii": False}}))
    ask = api.post(f"/v1/agents/{agent['id']}/publish-requests", json={"version": off["version"], "note": "Personal data shown as written"})
    asked = data(ask) if ask.status_code == 201 else {}
    check(
        "4 masking is on by default, and switching it off waits for a reviewer instead of going live",
        masked is True and asked.get("status") == "pending" and (asked.get("agentPublish") or {}).get("reviewRequired") is True,
        {"default": masked, "status": asked.get("status"), "record": asked.get("agentPublish")},
    )

finish()
