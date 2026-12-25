"""uc-workflows-3 a workflow started from chat outlasts the wait, api layer:
docs/usecases/agents-service/a-chat-shows-a-workflow-still-running.md. The demo stack (models-service on the fake OpenAI,
tools-service and the core bank, kb-service); ag_advisor holds the seeded customer_summary workflow. No worker runs
while the reply is made, so the run is still queued when the wait ends; one starts afterwards and ends it. No real model
is called."""

from __future__ import annotations

import time
from typing import Any

from usecase_harness import (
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
)

AGENT = "ag_advisor"
WORKFLOW = "customer_summary"
ASK = "Run the customer summary workflow for Priya Natarajan."
OPS = in_team("team_ops")
# What the worker reaches for the workflow's steps: the core bank behind the gateway, the model and the knowledge.
WORKER = {
    "OPS_GATEWAY_URL": f"http://127.0.0.1:{TOOLS_PORT}",
    "OPS_MODELS_URL": f"http://127.0.0.1:{MODELS_PORT}",
    "OPS_MODELS_KEY": "mk_dev_agents",
    "OPS_KB_URL": f"http://127.0.0.1:{KB_PORT}",
    "OPS_AGENTS_SEED_FILE": "seed/chat_agents.json",
}


def main() -> None:
    with demo() as d:
        api = d.api

        def runs() -> int:
            found = data(api.get("/v1/runs", params={"workflowId": WORKFLOW}, headers=OPS))
            return found["pagination"]["total"]

        before = runs()
        asked = time.monotonic()
        _, events = chat(api, AGENT, ASK)
        took = time.monotonic() - asked
        calls = [e["call"] for e in events if e.get("type") == "tool_end" and e["call"]["name"] == f"workflow__{WORKFLOW}"]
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

        run: dict[str, Any] = {}
        with engine_worker("uc-workflows-3", WORKER):
            for _ in range(180):
                run = data(api.get(f"/v1/runs/{run_id}", headers=OPS)) or {}
                if run.get("status") in ("succeeded", "failed", "cancelled"):
                    break
                time.sleep(0.5)
        check(
            "4 once a worker takes it, the run the chat named ends with the customer's summary",
            run.get("status") == "succeeded"
            and run.get("outcome") == "summarised"
            and "Priya Natarajan" in str({s["nodeId"]: s.get("output") for s in run.get("steps", [])}.get("summarise")),
            {"status": run.get("status"), "outcome": run.get("outcome"), "error": run.get("error")},
        )
        after = runs()
        check("5 one request made one run", after == before + 1, (before, after))
    finish()


if __name__ == "__main__":
    main()
