# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-959 a test chat streams typed events and a turn can be stopped, api layer:
docs/usecases/agents-service/a-test-chat-streams-typed-events.md, steps 1 to 5.

agents-service on the scripted model under dev auth. A branch member asks the fraud assistant to hold a wire: the
automatic loop plans before the write, and the plan event is checked against the stream schema the API describes. The
run that paused cannot be stopped again, a teammate who cannot read the chat cannot stop it, and a chat turn's first
frame names its run. A turn stopped while it runs is the unit suite's (tests/engine/test_turn_stop.py): no public
route can hold a scripted call open."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from usecase_harness import agents, check, data, finish, sse

ROOT = Path(__file__).resolve().parents[4]
ME = {"X-Team-Id": "team_ops", "X-Dev-User": "m.okafor@harborpine.example"}
TEAMMATE = {"X-Team-Id": "team_ops", "X-Dev-User": "n.petrov@harborpine.example"}
STREAM = "/v1/threads/{thread_id}/runs/stream"


def frame_schema(doc: dict[str, Any], event: str) -> dict[str, Any] | None:
    """The member of the thread stream's declared union whose `event` is `event`, with the document's components."""
    ok = doc["paths"][STREAM]["post"]["responses"]["200"]["content"]["text/event-stream"]["schema"]
    members = ok.get("oneOf") or ok.get("anyOf") or []
    comps = doc.get("components", {}).get("schemas", {})
    for m in members:
        target = comps.get(m.get("$ref", "").rsplit("/", 1)[-1], m)
        if (target.get("properties", {}).get("event") or {}).get("const") == event:
            return {**target, "$defs": comps}
    return None


def valid(schema: dict[str, Any], value: Any) -> bool:
    text = json.dumps(schema).replace("#/components/schemas/", "#/$defs/")
    return Draft202012Validator(json.loads(text)).is_valid(value)


doc = json.loads((ROOT / "services/agents-service/openapi.json").read_text())

with agents() as api:
    made = api.post("/v1/threads", json={"graph": "agent:ag_fraud", "metadata": {"usecase": True}}, headers=ME)
    tid = str(data(made)["threadId"])
    res = api.post(
        f"/v1/threads/{tid}/runs/stream", json={"input": {"message": "Hold wire W-48213 please"}}, headers=ME
    )
    events = sse(res.text) if res.status_code == 200 else []
    plans = [e for e in events if e.get("event") == "plan"]
    schema = frame_schema(doc, "plan")
    check(
        "1 the plan event matches the stream schema the API describes, and seq rises by one",
        bool(plans)
        and schema is not None
        and all(valid(schema, p) for p in plans)
        and [e["seq"] for e in events] == list(range(len(events))),
        {"http": res.status_code, "plans": plans[:1], "declared": schema is not None},
    )
    check(
        "2 that schema refuses a plan event without its steps",
        schema is not None and bool(plans) and not valid(schema, {**plans[0], "data": {"title": "Make the change"}}),
        schema and schema.get("properties", {}).get("data"),
    )

    run_id = str(events[0]["runId"]) if events else "run_missing"
    cancel = f"/v1/threads/{tid}/runs/{run_id}/cancel"
    ended = api.post(cancel, headers=ME)
    check(
        "3 a run that already stopped for review cannot be stopped again (409)",
        ended.status_code == 409 and ended.json()["error"]["code"] == "run_finished",
        ended.text[:300],
    )

    chat = data(api.post("/chat/threads", json={"kbIds": []}, headers=ME))
    said = api.post(
        f"/chat/threads/{chat['id']}/messages",
        json={"content": "Hello"},
        headers={**ME, "Accept": "text/event-stream"},
        timeout=120,
    )
    frames = sse(said.text) if said.status_code == 200 else []
    start = next((f for f in frames if f.get("type") == "start"), {})
    check(
        "5 a chat turn's start frame names the run a person would stop",
        str(start.get("runId") or "").startswith("run"),
        start,
    )
    hidden = api.post(f"/v1/threads/{chat['id']}/runs/{start.get('runId')}/cancel", headers=TEAMMATE)
    check("4 a teammate who cannot read the chat cannot stop its turn (404)", hidden.status_code == 404, hidden.text[:300])

finish()
