"""uc-1017 a workflow asks a person a question, sdk layer:
docs/usecases/agents-service/a-workflow-asks-a-person-a-question.md, steps 1 to 4.

James Richardson (builder, team_ops) builds and publishes the workflow and Maya Okafor (approver, team_ops) answers,
each through the public Python SDK, signed in with their own password."""

from __future__ import annotations

from typing import Any

from ask_stack import ANSWER, PROMPT, REQUEST, WID, ask_stack, definition
from steps import sign_in_as
from usecase_harness import check, finish, until

from ops_ai import OpsError

with ask_stack("uc1017-sdk"):
    james = sign_in_as("j.richardson@harborpine.example")
    maya = sign_in_as("m.okafor@harborpine.example")

    applied = james.workflows.apply(definition())
    live = james.workflows.publish(WID)
    check(
        "1 a builder applies a workflow with an Ask step and publishes it",
        live.get("status") == "approved",
        {"applied": applied, "published": live},
    )

    run = str(james.workflows.run(WID, input=REQUEST, mode="live")["runId"])
    task_id = f"{run}:ask:1"

    def asked() -> dict[str, Any] | None:
        return next((t for t in maya.tasks.list(view="open") if t.get("runId") == run), None)

    task = until(asked) or {}
    check(
        "2 the run waits, and the approver's task list shows the question by its prompt",
        (task.get("id"), task.get("kind"), task.get("title")) == (task_id, "question", PROMPT),
        task,
    )

    answered = maya.tasks.decide(task_id, "approved", reason=ANSWER)
    again = maya.tasks.decide(task_id, "approved", reason=ANSWER)
    try:
        other = str(maya.tasks.decide(task_id, "approved", reason="Another account"))
    except OpsError as e:
        other = str(e.code)
    check(
        "3 the approver answers the question once: the same answer again reads as the first, other words are refused",
        (answered.get("status"), again.get("decisionReason"), other) == ("approved", ANSWER, "already_decided"),
        {"answered": answered, "again": again, "other": other},
    )

    def ended() -> dict[str, Any] | None:
        detail = james.runs.get(run)
        return detail if detail["status"] in ("succeeded", "failed", "cancelled") else None

    done = until(ended) or {}
    ask = next((s for s in done.get("steps") or [] if s.get("nodeId") == "ask"), {})
    check(
        "4 the run goes on down the reply with the answer and ends as answered",
        (done.get("status"), done.get("outcome"), ask.get("port")) == ("succeeded", "answered", "replied")
        and ANSWER in str(ask.get("output")),
        {"status": done.get("status"), "outcome": done.get("outcome"), "ask": ask},
    )

finish()
