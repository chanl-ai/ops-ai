"""Who may finish a step a run waits at: by its step type, whatever event name its builder typed, and never a reviewer
for a kind of wait that is not listed."""

from __future__ import annotations

from typing import Any

import pytest

from ops_engine.definition import Finisher, parse

EXTERNAL = {"kind": "external", "node": "step"}
CONNECTED = "app_account.connected"


@pytest.mark.parametrize(
    ("step_type", "paused", "by"),
    [
        ("ops.flow.humanReview", {"kind": "review"}, {Finisher.DECISION}),
        ("ops.ai.agent", {"kind": "review"}, {Finisher.DECISION}),
        ("ops.flow.ask", EXTERNAL | {"event": "ask.replied"}, {Finisher.DECISION, Finisher.LINK}),
        ("ops.flow.waitFor", EXTERNAL | {"event": ""}, {Finisher.LINK}),
        ("ops.flow.waitFor", EXTERNAL | {"event": "ask.replied"}, {Finisher.LINK}),
        ("ops.flow.waitFor", EXTERNAL | {"event": CONNECTED}, {Finisher.LINK}),
        ("ops.action.tool", EXTERNAL | {"event": CONNECTED}, {Finisher.ACCOUNT}),
        ("ops.ai.extract", EXTERNAL | {"event": "extraction.finished"}, {Finisher.SERVICE}),
        ("ops.flow.wait", {"kind": "wait"}, {Finisher.TIME}),
        ("ops.flow.runWorkflow", {"kind": "children"}, {Finisher.RUNS}),
        ("ops.flow.new", {"kind": "added_later"}, {Finisher.SERVICE}),
    ],
)
def test_each_kind_of_wait_names_who_may_finish_it(step_type: str, paused: dict[str, Any], by: set[Finisher]) -> None:
    node: dict[str, Any] = {"id": "step", "type": step_type, "typeVersion": 1, "parameters": {}}
    flow = parse({"schemaVersion": 2, "id": "one_step", "nodes": [node], "connections": []})
    assert flow.finished_by("step", paused) == by
