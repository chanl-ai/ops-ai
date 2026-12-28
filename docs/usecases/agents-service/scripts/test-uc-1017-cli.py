"""uc-1017 a workflow asks a person a question, cli layer:
docs/usecases/agents-service/a-workflow-asks-a-person-a-question.md, steps 5 to 8.

James Richardson (builder, team_ops) builds the workflow from a file with `opsai workflows`, and Maya Okafor (approver,
team_ops) answers its question with `opsai tasks`."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from apps_walk import ops_cli
from ask_stack import ANSWER, PROMPT, REQUEST, WID, ask_stack, definition
from usecase_harness import check, finish, until

folder = Path(tempfile.mkdtemp(prefix="uc-1017-cli-"))
file = folder / "ask.json"
file.write_text(json.dumps(definition()))


def said(answer: Any) -> dict[str, Any]:
    """A command's JSON answer; a refused command answers in words, which the check's detail then shows."""
    return answer if isinstance(answer, dict) else {}

with ask_stack("uc1017-cli"):
    code, applied = ops_cli("builder", "workflows", "apply", str(file), options_first=True)
    code_live, live = ops_cli("builder", "workflows", "publish", WID, options_first=True)
    check(
        "5 `opsai workflows apply` and `publish` make the file's Ask step live",
        code == 0 and code_live == 0 and said(live).get("status") == "approved",
        {"applied": applied, "published": live},
    )

    _code, started = ops_cli(
        "builder", "workflows", "run", WID, "--live", "--input", json.dumps(REQUEST), options_first=True
    )
    run = str(said(started).get("runId"))
    task_id = f"{run}:ask:1"

    def asked() -> dict[str, Any] | None:
        _code, listed = ops_cli("approver", "tasks", "list", "--view", "open")
        rows = listed if isinstance(listed, list) else said(listed).get("data") or []
        return next((t for t in rows if t.get("runId") == run), None)

    task = until(asked) or {}
    check(
        "6 the run waits, and `opsai tasks list` shows the question by its prompt",
        (task.get("id"), task.get("kind"), task.get("title")) == (task_id, "question", PROMPT),
        task or started,
    )

    code, answered = ops_cli("approver", "tasks", "decide", task_id, "approved", "--reason", ANSWER)
    code_again, again = ops_cli("approver", "tasks", "decide", task_id, "approved", "--reason", ANSWER)
    code_other, other = ops_cli("approver", "tasks", "decide", task_id, "approved", "--reason", "Another account")
    check(
        "7 `opsai tasks decide` answers the question once: the same answer again reads as the first, other words do not",
        code == 0
        and said(answered).get("status") == "approved"
        and code_again == 0
        and said(again).get("decisionReason") == ANSWER
        and code_other != 0,
        {"answered": answered, "again": again, "other": other},
    )

    def ended() -> dict[str, Any] | None:
        _code, detail = ops_cli("builder", "runs", "show", run)
        return detail if said(detail).get("status") in ("succeeded", "failed", "cancelled") else None

    done = until(ended) or {}
    ask = next((s for s in done.get("steps") or [] if s.get("nodeId") == "ask"), {})
    check(
        "8 `opsai runs show` shows the run went down the reply with the answer and ended as answered",
        (done.get("status"), done.get("outcome"), ask.get("port")) == ("succeeded", "answered", "replied")
        and ANSWER in str(ask.get("output")),
        {"status": done.get("status"), "outcome": done.get("outcome"), "ask": ask},
    )

finish()
