"""The approval task of a run an email started shows the email the run read.

A task's `received` region is bound from the step's params, so each seeded workflow with an Email received trigger
must bind the run input's body there; without it the task page says "The email had no text." for a mail that had
text. The bindings are resolved as the engine resolves them, against the input the email trigger builds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from ops_engine.compiler import resolve
from ops_service_kit.http import Json

SEED: dict[str, Json] = {
    cast(str, w["id"]): w
    for w in cast(list[Json], json.loads((Path(__file__).parents[1] / "seed" / "engine_workflows.json").read_text()))
}
EMAIL: Json = {
    "from": "ada@harborpine.example",
    "subject": "Account freeze",
    "body": "Please freeze the account for J. Doe.",
    "mailbox": "levy@harborpine.example",
    "attachments": [],
}


def email_task_params() -> list[tuple[str, Json]]:
    found: list[tuple[str, Json]] = []
    for workflow_id, w in SEED.items():
        nodes = cast(list[Json], w["nodes"])
        if not any(n["type"] == "ops.trigger.email" for n in nodes):
            continue
        for n in nodes:
            params = cast(Json, cast(Json, n.get("parameters") or {}).get("params") or {})
            if "received" in params:
                found.append((workflow_id, params))
    return found


def test_every_seeded_email_workflow_task_is_shown_the_email_it_read() -> None:
    tasks = email_task_params()
    assert len(tasks) >= 2, "the seed no longer has an email workflow with a task, so this test checks nothing"
    for workflow_id, params in tasks:
        received = cast(Json, resolve(params["received"], {"input": EMAIL, "nodes": {}}))
        assert (received["from"], received["subject"], received.get("body")) == (
            EMAIL["from"],
            EMAIL["subject"],
            EMAIL["body"],
        ), workflow_id
