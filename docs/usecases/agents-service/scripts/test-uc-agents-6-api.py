"""uc-agents-6 a case record keeps its case number and account id readable and masks a person's own numbers, api layer.

Doc: docs/usecases/agents-service/a-case-record-keeps-its-ids-readable.md. ai_steps_stack (platform-service, models-service
on the fake OpenAI, agents service, worker). The fake model presents a Salesforce-style case record; the agent's
redactPii is on by default.
"""

from __future__ import annotations

import json

from ai_steps_stack import OPS, ai_stack
from usecase_harness import check, data, finish, new_agent, sse

# Written as the record's own numbers: kept as they are.
KEPT = ("00044817", "001300000000ACMEAA")
# A person's own numbers: the member number, an account number that looks like a record id, the SSN's last four.
HIDDEN = ("123456789", "001300000000XYZ", "4471")


def seen(text: str) -> list[str]:
    return [v for v in HIDDEN if v in text]


with ai_stack("ucag6") as (api, _people):
    made = data(api.post("/v1/agents", json=new_agent("Case Reader", "Answers about cases"), headers=OPS))
    aid = made["id"]
    # No publish review on this team, so the request goes live at once; the check fails if it waits for a person.
    asked = api.post(f"/v1/agents/{aid}/publish-requests", json={"version": made["version"], "note": "first"}, headers=OPS)
    check("0 the agent is published", (data(asked) or {}).get("status") in ("approved", "published"), asked.text[:300])

    tid = data(api.post("/chat/threads", json={"agentId": aid, "kbIds": []}, headers=OPS))["id"]
    res = api.post(
        f"/chat/threads/{tid}/messages",
        json={"content": "UCAG6-CASE show Ann's case"},
        headers={**OPS, "Accept": "text/event-stream"},
        timeout=120,
    )
    events = sse(res.text)
    streamed = json.dumps(events)
    check(
        "1 the streamed record keeps the case number and account id and masks the member number, account number and last four",
        any(e.get("type") in ("tool_end", "part") for e in events)
        and all(k in streamed for k in KEPT)
        and not seen(streamed)
        and "[account]" in streamed
        and "[SSN]" in streamed
        and "Ann Lee" in streamed,
        {"types": [e.get("type") for e in events], "streamed": streamed[:900]},
    )

    kept = json.dumps(data(api.get(f"/chat/threads/{tid}", headers=OPS))["messages"])
    check(
        "2 the stored record reads the same",
        all(k in kept for k in KEPT) and not seen(kept) and "[SSN]" in kept and "Ann Lee" in kept,
        kept[:900],
    )

finish()
