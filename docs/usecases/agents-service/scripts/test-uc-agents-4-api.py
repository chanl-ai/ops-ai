# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-4 a person retries a chat reply that failed on a busy model, api layer:
docs/usecases/agents-service/a-person-retries-a-chat-reply.md.

The agents service with its turns through models-service on the fake provider, whose rules answer the question with
an account lookup and then refuse the next call once as busy (tests/fixtures/chat-retry-fake-openai)."""

from __future__ import annotations

from usecase_harness import AGENTS_DIR, agents, check, data, fake_openai, finish, in_team, models

TEAM = in_team("team_ops")
STREAM = {**TEAM, "Accept": "text/event-stream"}
RULES = AGENTS_DIR / "tests" / "fixtures" / "chat-retry-fake-openai"
QUESTION = "What is the wire limit on account CHQ-2219?"


def shown(api, thread: str) -> list[dict]:
    return data(api.get(f"/v1/chat/threads/{thread}", headers=TEAM))["messages"]


with (
    fake_openai(RULES) as fake,
    models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
    agents(models_url=models_url, models_key="mk_dev_agents") as api,
):
    # The person asks; the model answers with a lookup, then is too busy to write the reply.
    made = api.post("/v1/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=TEAM)
    thread = data(made)["id"]
    sent = api.post(f"/v1/chat/threads/{thread}/messages", json={"content": QUESTION}, headers=STREAM)
    failed = shown(api, thread)[-1] if sent.status_code == 200 else {}
    check(
        "1 the reply stops part-way on a busy model and says it can be tried again",
        failed.get("role") == "assistant" and failed.get("errorCode") in ("rate_limited", "provider_rate_limited"),
        {"status": sent.status_code, "errorCode": failed.get("errorCode"), "content": str(failed.get("content"))[:80]},
    )

    # The person presses Retry on the failed reply.
    retried = api.post(f"/v1/threads/{thread}/messages/{failed.get('id')}/retry", json={}, headers=STREAM)
    check("2 Retry on the failed reply runs it again (200)", retried.status_code == 200, retried.text[:200])

    # Non-vacuous with step 1: the same conversation that showed a failed reply now shows one question and one
    # finished reply, so a retry that asked again or kept the failed reply fails here.
    after = shown(api, thread)
    roles = [(m["role"], m.get("errorCode")) for m in after]
    check(
        "3 the reply finishes and the question shows once",
        roles == [("user", None), ("assistant", None)]
        and after[0]["content"] == QUESTION
        and "wire limit" in after[-1]["content"]
        and after[-1]["id"] != failed.get("id"),
        roles,
    )

finish()
