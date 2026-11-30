# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-512 read a workflow step in plain words, api layer: docs/usecases/workflows/read-a-workflow-step-in-plain-words/page.md,
checks 1 to 4. The sample route lists each earlier step's fields: with no run it lists them with their paths and no
values; after a run each field shows the run's value, an email masked; a step added to the working copy lists its fields
at once and a step the copy lacks says it is not saved yet; a viewer reads the same. No model is called."""

from __future__ import annotations

import secrets

from usecase_harness import check, client, data, finish, scratch, until

WF = f"refund_check_{secrets.token_hex(3)}"


def definition(extra: bool = False) -> dict:
    nodes = [
        {
            "id": "start",
            "type": "ops.trigger.request",
            "typeVersion": 1,
            "name": "Refund asked",
            "parameters": {
                "inputSchema": {"type": "object", "properties": {"amount": {"type": "number"}, "customer": {"type": "string"}}}
            },
        },
        {
            "id": "fields",
            "type": "ops.data.set",
            "typeVersion": 1,
            "name": "Fields",
            "parameters": {"values": {"amount": "$.input.amount", "contact": "$.input.customer"}},
        },
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "ok"}},
    ]
    wires = [("start", "payload", "fields"), ("fields", "out", "done")]
    if extra:
        nodes.append({"id": "note", "type": "ops.data.set", "typeVersion": 1, "name": "Note", "parameters": {"values": {"why": "x"}}})
        wires = [("start", "payload", "fields"), ("fields", "out", "note"), ("note", "out", "done")]
    return {
        "schemaVersion": 2,
        "id": WF,
        "name": "Refund check",
        "nodes": nodes,
        "connections": [{"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}} for a, p, b in wires],
    }


def fields(body: dict, step: str) -> dict:
    found = next((s for s in body.get("steps") or [] if s["id"] == step), {"fields": []})
    return {f["name"]: f for f in found["fields"]}


with (
    scratch() as run,
    client("agents", "builder", run) as builder,
    client("agents", "viewer", run) as viewer,
):
    path = f"/v1/workflows/definitions/{WF}"
    saved = builder.post("/v1/workflows/definitions", json={"definition": definition()})
    live = builder.post(f"{path}/publish-requests", json={"note": "First release"})
    before = data(builder.get(f"{path}/sample", params={"step": "done"})) or {}
    check(
        "1 before any run the sample lists the earlier steps' fields with their paths and no run",
        saved.status_code == 201
        and live.status_code in (200, 201)
        and before.get("run") is None
        and {"amount", "contact"} <= set(fields(before, "fields"))
        and fields(before, "start")["amount"]["path"] == "$.input.amount",
        {"saved": saved.status_code, "live": live.status_code, "before": before},
    )

    started = data(
        builder.post(
            "/v1/runs",
            json={"workflowId": WF, "input": {"amount": 42, "customer": "alex.moreau@harborpine.example"}, "mode": "live"},
        )
    ) or {}
    ended = until(lambda: (r := data(builder.get(f"/v1/runs/{started.get('runId')}")) or {}) and r.get("status") == "succeeded" and r)
    after = data(builder.get(f"{path}/sample", params={"step": "done"})) or {}
    got = fields(after, "fields")
    check(
        "2 after a run each field shows the run's value and the customer's email is masked",
        bool(ended)
        and (after.get("run") or {}).get("id") == started.get("runId")
        and got.get("amount", {}).get("sample") == "42"
        and got.get("contact", {}).get("sample") is not None
        and "alex.moreau" not in str(got["contact"]["sample"]),
        {"ended": bool(ended), "run": after.get("run"), "fields": got},
    )

    view = data(builder.get(path)) or {}
    base = view.get("saveBase") or {}
    put = builder.put(
        f"{path}/working-copy",
        json={"definition": definition(extra=True), "baseVersion": base.get("version"), "baseDigest": base.get("digest")},
    )
    added = data(builder.get(f"{path}/sample", params={"step": "done"})) or {}
    unsaved = data(builder.get(f"{path}/sample", params={"step": "drawn_only"})) or {}
    check(
        "3 a step added to the working copy lists its fields at once, and a step the copy lacks says it is not saved yet",
        put.status_code == 200
        and "why" in fields(added, "note")
        and unsaved.get("saved") is False
        and unsaved.get("steps") == [],
        {"put": put.status_code, "steps": [s["id"] for s in added.get("steps") or []], "unsaved": unsaved},
    )

    seen = viewer.get(f"{path}/sample", params={"step": "done"})
    check(
        "4 a viewer reads the same sample",
        seen.status_code == 200 and fields(data(seen) or {}, "fields").get("amount", {}).get("sample") == "42",
        {"http": seen.status_code, "body": seen.text[:200]},
    )

    builder.post(f"{path}/archive")

finish()
