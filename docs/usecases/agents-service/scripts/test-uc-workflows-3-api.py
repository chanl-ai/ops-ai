"""uc-workflows-3 a workflow started from chat outlasts the wait, api layer:
docs/usecases/agents-service/a-chat-shows-a-workflow-still-running.md. The demo stack (models-service on the fake OpenAI,
tools-service and the core bank, kb-service); ag_advisor holds the seeded customer_summary workflow. No worker runs
while the reply is made, so the run is still queued when the wait ends; one starts afterwards and ends it. Then the same
question is asked with the connection lost, and with the agents service restarted, while the reply waits for its run. No
real model is called."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx

from usecase_harness import (
    DEMO_MAYA,
    KB_PORT,
    MODELS_PORT,
    TOOLS_PORT,
    chat,
    check,
    data,
    demo,
    engine_worker,
    finish,
    in_team,
    until,
)

AGENT = "ag_advisor"
WORKFLOW = "customer_summary"
TOOL = f"workflow__{WORKFLOW}"
ASK = "Run the customer summary workflow for Priya Natarajan."
RUN_ID = re.compile(r"wfrun_[0-9a-z]+")
OPS = in_team("team_ops")
MAYA = {"X-Team-Id": "team_ops", "X-Dev-User": DEMO_MAYA}
# What the worker reaches for the workflow's steps: the core bank behind the gateway, the model and the knowledge.
WORKER = {
    "OPS_GATEWAY_URL": f"http://127.0.0.1:{TOOLS_PORT}",
    "OPS_MODELS_URL": f"http://127.0.0.1:{MODELS_PORT}",
    "OPS_MODELS_KEY": "mk_dev_agents",
    "OPS_KB_URL": f"http://127.0.0.1:{KB_PORT}",
    "OPS_AGENTS_SEED_FILE": "seed/chat_agents.json",
}


def calls_of(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The workflow's calls of one reply, from its stream."""
    return [e["call"] for e in events if e.get("type") == "tool_end" and e["call"]["name"] == TOOL]


def main() -> None:
    with demo() as d:
        api = d.api

        def runs() -> int:
            found = data(api.get("/v1/runs", params={"workflowId": WORKFLOW}, headers=OPS))
            return found["pagination"]["total"]

        def run_ids() -> set[str]:
            return set(RUN_ID.findall(api.get("/v1/runs", params={"workflowId": WORKFLOW}, headers=OPS).text))

        def reply(tid: str, seconds: float) -> dict[str, Any]:
            """The chat's last reply as it is kept, once it is written; {} when none is in time."""

            def kept() -> dict[str, Any] | None:
                last = data(api.get(f"/chat/threads/{tid}", headers=MAYA))["messages"][-1]
                return last if last["role"] == "assistant" and (last["content"] or last.get("error")) else None

            return until(kept, seconds) or {}

        def cut_reply(tid: str) -> dict[str, Any]:
            """The chat's first reply: the one the restart cut."""
            return next(m for m in data(api.get(f"/chat/threads/{tid}", headers=MAYA))["messages"] if m["role"] != "user")

        def named(kept: dict[str, Any]) -> list[str]:
            """The runs a kept reply names, in its card, its plan or its words."""
            return sorted(set(RUN_ID.findall(json.dumps(kept))))

        def run_of(run_id: str) -> dict[str, Any]:
            """The run once it has ended, or as it is after a minute and a half."""
            ended = ("succeeded", "failed", "cancelled")
            read = lambda: data(api.get(f"/v1/runs/{run_id}", headers=OPS)) or {}  # noqa: E731
            return until(lambda: (r := read()).get("status") in ended and r, 90) or read()

        @contextmanager
        def waiting_reply() -> Generator[tuple[str, int]]:
            """A new chat whose reply waits for the run it has just started, with the person's stream open: the chat,
            and how many runs there were before. Leaving it closes the stream, as a lost connection does."""
            before = runs()
            tid = data(api.post("/chat/threads", json={"agentId": AGENT, "kbIds": []}, headers=MAYA))["id"]
            headers = {**MAYA, "Accept": "text/event-stream"}
            asks = {"json": {"content": ASK}, "headers": headers, "timeout": 120}
            with httpx.stream("POST", f"{d.agents_url}/chat/threads/{tid}/messages", **asks) as r:
                # Kept by name: the connection closes once nothing holds its reader.
                lines = r.iter_lines()
                next(line for line in lines if '"tool_start"' in line and TOOL in line)
                if not until(lambda: runs() > before, 20):
                    raise SystemExit("FAIL setup: the reply started no run")
                yield tid, before

        before = runs()
        asked = time.monotonic()
        thread, events = chat(api, AGENT, ASK)
        took = time.monotonic() - asked
        calls = calls_of(events)
        call: dict[str, Any] = calls[0] if calls else {}
        out: dict[str, Any] = dict(call.get("output") or {})
        run_id = out.get("runId")
        check(
            "1 with no worker the reply ends within a minute, and the call is not recorded as failed",
            bool(calls) and took < 60 and call.get("status") != "failed",
            {"seconds": round(took), "call": call},
        )
        check(
            "2 the call carries the run id and the run's own status, with no result and no error",
            isinstance(run_id, str) and out.get("status") == "queued" and "outcome" not in out and "error" not in out,
            out,
        )
        check(
            "3 the reply itself finishes",
            any(e.get("type") == "done" for e in events) and not [e for e in events if e.get("type") == "error"],
            events[-3:],
        )

        _, events = chat(api, AGENT, ASK, thread=thread)
        second = [dict(c.get("output") or {}) for c in calls_of(events)]
        check(
            "23 asked a second time in the same chat while the run goes on, the call is answered with that run",
            [o.get("runId") for o in second] == [run_id] and runs() == before + 1,
            {"first": run_id, "second": second, "runs": (before, runs())},
        )

        with engine_worker("uc-workflows-3", WORKER):
            run = run_of(str(run_id))
        check(
            "4 once a worker takes it, the run the chat named ends with the customer's summary",
            run.get("status") == "succeeded"
            and run.get("outcome") == "summarised"
            and "Priya Natarajan" in str({s["nodeId"]: s.get("output") for s in run.get("steps", [])}.get("summarise")),
            {"status": run.get("status"), "outcome": run.get("outcome"), "error": run.get("error")},
        )
        after = runs()
        check("5 one request made one run", after == before + 1, (before, after))

        # The person's connection is lost while the reply waits for its run.
        with waiting_reply() as (lost, before):
            pass
        kept = reply(lost, 60)
        check(
            "24 a reply whose connection was lost while it waited is kept, names its one run and is not an error",
            len(named(kept)) == 1 and not kept.get("error") and runs() == before + 1,
            {"runs": (before, runs()), "kept": kept},
        )

        # The service is stopped while the reply waits, as a deploy stops it; a worker takes up what it left.
        known = run_ids()
        with waiting_reply() as (cut, _):
            [left] = run_ids() - known
            d.restart_agents()
        with engine_worker("uc-workflows-3", WORKER):
            kept = reply(cut, 150)
            run = run_of(left)
        first = cut_reply(cut)
        check(
            "25 a reply cut by a restart of the service keeps its call, naming its one run, which ends with the "
            "summary, and the chat gets a reply that is not an error",
            [c["status"] for c in first["toolCalls"] if c["name"] == TOOL] == ["running"]
            and named(first) == [left]
            and run.get("outcome") == "summarised"
            and run_ids() - known == {left}
            and bool(kept.get("content"))
            and not kept.get("error"),
            {"run": run.get("status"), "made": sorted(run_ids() - known), "cut": first, "kept": kept},
        )
    finish()


if __name__ == "__main__":
    main()
