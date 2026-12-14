# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-6 a case record keeps its case number and account id readable and masks a person's own numbers, api layer:
docs/usecases/agents-service/a-case-record-keeps-its-ids-readable.md.

The agents service on the target, with the scripted model presenting a Salesforce-style case record (the UCAG6-CASE rule
of services/models-service/seed/demo-fake-openai). A builder makes an agent, whose Redact personal data setting is on by
default, and an approver approves its publish when it waits. The builder asks for Ann's case, then reads the thread
back. Everything the run makes is deleted."""

from __future__ import annotations

import json

from usecase_harness import check, client, data, finish, new_agent, scratch, sse

# Written as the record's own numbers: kept as they are.
KEPT = ("00044817", "001300000000ACMEAA")
# A person's own numbers: the member number, an account number that looks like a record id, the SSN's last four.
HIDDEN = ("123456789", "001300000000XYZ", "4471")


def seen(text: str) -> list[str]:
    return [v for v in HIDDEN if v in text]


with scratch() as run, client("agents", "builder", run) as api, client("agents", "approver", run) as approver:
    made = data(api.post("/v1/agents", json=new_agent(run.name("case-reader"), "Answers about cases")))
    asked = api.post(f"/v1/agents/{made['id']}/publish-requests", json={"version": made["version"], "note": "uc-agents-6"})
    request = data(asked) or {}
    if request.get("status") not in ("approved", "published"):
        decided = approver.post(f"/v1/publish-requests/{request.get('id')}/decision", json={"decision": "approved"})
        assert decided.status_code == 200, decided.text[:300]

    opened = api.post("/chat/threads", json={"agentId": made["id"], "kbIds": []})
    assert opened.status_code == 201, opened.text[:300]
    tid = data(opened)["id"]
    res = api.post(f"/chat/threads/{tid}/messages", json={"content": "UCAG6-CASE show Ann's case"}, timeout=120)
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

    kept = json.dumps(data(api.get(f"/chat/threads/{tid}"))["messages"])
    check(
        "2 the stored record reads the same",
        all(k in kept for k in KEPT) and not seen(kept) and "[SSN]" in kept and "Ann Lee" in kept,
        kept[:900],
    )

finish()
