# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-workflows-1 start a workflow on a schedule, api layer:
docs/usecases/workflows/start-a-workflow-on-a-schedule/page.md, checks 1 to 4. A builder reads a schedule rule in words,
saves it and reads it back, is refused a rule under the floor by its field, and a scheduler's tick starts one run per
key with the tick's day, holds a tick that is not yet due and is refused a tick without the day the trigger requires.
The worker's own schedule clock (a run at each slot, a catch-up after an outage, the days clocks change) is
services/agents-service/tests/engine/test_schedule_clock.py and packages/ops_store/tests/test_schedule_kinds.py. No model
is called."""

from __future__ import annotations

import secrets

from usecase_harness import check, client, data, finish, scratch, until

TAG = secrets.token_hex(3)
WF = f"morning_report_{TAG}"
REPORT = {
    "schemaVersion": 2,
    "id": WF,
    "name": "Morning report",
    "nodes": [
        {
            "id": "start",
            "type": "ops.trigger.schedule",
            "typeVersion": 1,
            "name": "Due",
            "parameters": {
                "key": "morning",
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["day"],
                    "properties": {"day": {"type": "string"}},
                },
            },
        },
        {
            "id": "done",
            "type": "ops.flow.end",
            "typeVersion": 1,
            "name": "Ticked",
            "parameters": {"outcome": "ticked", "output": {"day": "$.input.day"}},
        },
    ],
    "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
}
# A scheduled run sends only the time it is due, so the workflow that carries a rule asks for no other input; the one
# that takes a tick asks for the day, which a tick supplies.
RULED = f"morning_schedule_{TAG}"
RULED_DEFINITION = {
    "schemaVersion": 2,
    "id": RULED,
    "name": "Morning schedule",
    "nodes": [
        {"id": "start", "type": "ops.trigger.schedule", "typeVersion": 1, "name": "Due", "parameters": {}},
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Ticked", "parameters": {"outcome": "ticked"}},
    ],
    "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
}
RULE = {"kind": "every", "every": 15, "unit": "minutes", "start": "07:00", "tz": "Europe/London"}
WORDS = "Every 15 minutes from 07:00, Europe/London"

with scratch() as run, client("agents", "builder", run) as builder:

    def tick(key: str, day: str | None, after_seconds: float = 0):
        body = {"workflowId": WF, "input": {} if day is None else {"day": day}, "runKey": f"{TAG}-{key}"}
        if after_seconds:
            body["afterSeconds"] = after_seconds
        return builder.post("/v1/runs", json=body)

    def ended(run_id: str):
        return until(lambda: (r := data(builder.get(f"/v1/runs/{run_id}")) or {}) and r.get("status") in ("succeeded", "failed") and r) or {}

    builder.post("/v1/workflows/definitions", json={"definition": RULED_DEFINITION})
    live = builder.post(f"/v1/workflows/definitions/{RULED}/publish-requests", json={"note": "First release"})
    url = f"/v1/workflows/definitions/{RULED}/triggers/start/schedule"
    previewed = data(builder.post("/v1/schedules/preview", json={"rule": RULE})) or {}
    saved = data(builder.put(url, json={"rule": RULE})) or {}
    shown = data(builder.get(url)) or {}
    check(
        "1 a rule is read in words with three next runs, saved on the live trigger, and shown back unchanged",
        (data(live) or {}).get("status") == "approved"
        and previewed.get("words") == saved.get("words") == shown.get("words") == WORDS
        and len(previewed.get("nextRuns") or []) == 3
        and shown.get("rule") == saved.get("rule"),
        {"preview": previewed.get("words"), "saved": saved.get("words"), "shown": shown.get("words")},
    )

    floor = builder.put(url, json={"rule": {"kind": "every", "every": 2, "unit": "minutes"}})
    unknown = builder.post("/v1/schedules/preview", json={"rule": {"kind": "daily", "at": "07:30", "tz": "UTC"}})
    check(
        "2 a rule under the floor and a rule with a field its kind lacks are each refused by the field's name",
        floor.status_code in (400, 422)
        and (floor.json().get("error") or {}).get("details", {}).get("field") == "every"
        and unknown.status_code in (400, 422)
        and (unknown.json().get("error") or {}).get("details", {}).get("field") == "at",
        {"floor": floor.text[:200], "unknown": unknown.text[:200]},
    )

    cleared = builder.delete(url)
    after = builder.get(url)
    check(
        "3 a cleared schedule is gone: showing it answers not found",
        cleared.status_code in (200, 204) and after.status_code == 404,
        {"clear": cleared.status_code, "show": after.status_code, "body": after.text[:200]},
    )

    builder.post("/v1/workflows/definitions", json={"definition": REPORT})
    builder.post(f"/v1/workflows/definitions/{WF}/publish-requests", json={"note": "First release"})
    first = data(tick("mon", "monday")) or {}
    first_run = ended(str(first.get("runId")))
    again = data(tick("mon", "monday")) or {}
    other = data(tick("tue", "tuesday")) or {}
    later = data(tick("wed", "wednesday", after_seconds=3600)) or {}
    held = data(builder.get(f"/v1/runs/{later.get('runId')}")) or {}
    bad = tick("thu", None)

    def day(r: dict) -> object:
        steps = [s for s in r.get("steps") or [] if s.get("nodeId") == "done"]
        return (((steps[-1].get("output") or {}).get("output") or {}).get("day")) if steps else None

    check(
        "4 a due tick starts one run with the tick's day, the same key starts none, another key starts another, a tick due in an hour waits, and a tick without the day is refused",
        first.get("created") is True
        and first_run.get("status") == "succeeded"
        and day(first_run) == "monday"
        and again.get("created") is False
        and again.get("runId") == first.get("runId")
        and other.get("runId") != first.get("runId")
        and held.get("status") == "queued"
        and bad.status_code == 422
        and "day" in bad.text,
        {"first": first, "day": day(first_run), "again": again, "held": held.get("status"), "bad": bad.status_code},
    )

    for wid in (WF, RULED):
        builder.post(f"/v1/workflows/definitions/{wid}/archive")

finish()
