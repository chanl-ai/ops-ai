"""A value the builder meant to pass that never reaches the step, by failure mode: `{{ ... }}` typed into a prompt is
sent to the model as typed, and a rule that reads a field the run lacks takes the false way, past an approval, while
the run ends green."""

from __future__ import annotations

from typing import Any

import pytest

from ops_engine.compiler import NodeCall, StepError, flow_if
from ops_engine.definition import NodeInstance, parse, validate
from ops_engine.node_types import default_registry
from ops_engine.ports import EnginePorts
from ops_service_kit.http import JsonValue


def test_a_prompt_holding_template_text_fails_its_checks_and_points_at_use_a_field() -> None:
    d = parse(
        {
            "schemaVersion": 2,
            "id": "invoice_check",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
                {
                    "id": "agent",
                    "type": "ops.ai.agent",
                    "typeVersion": 1,
                    "name": "Check invoice",
                    "parameters": {"agent": "ag_ap", "prompt": "Look up invoice {{ $.input.invoiceId }}."},
                },
            ],
            "connections": [
                {"source": {"node": "start", "port": "payload"}, "target": {"node": "agent", "port": "in"}}
            ],
        }
    )
    problems = [c for c in validate(d, default_registry()) if c["code"] == "invalid_parameter"]
    assert [(c["node"], c["field"]) for c in problems] == [("agent", "prompt")]
    assert "Use a field" in str(problems[0]["message"])


def _if(left: str, scope: dict[str, Any]) -> NodeCall:
    conditions = [{"left": left, "op": "eq", "right": True}]
    node = NodeInstance.model_validate(
        {"id": "needs_approval", "type": "ops.flow.if", "typeVersion": 1, "parameters": {"conditions": conditions}}
    )
    out = scope["nodes"].get("agent", {}).get("out", {})
    resolved: list[JsonValue] = [{"left": out.get("needsApproval"), "op": "eq", "right": True}]
    return NodeCall(
        run_id="run_1",
        node=node,
        type=default_registry().get("ops.flow.if", 1),
        iteration=1,
        attempt=1,
        key="run_1:needs_approval:1:1",
        params={"conditions": resolved},
        generation=None,
        ports=EnginePorts(tools=None, reviews=None),  # type: ignore[arg-type]
        run_input={},
        scope=scope,
    )


async def test_an_if_that_reads_a_missing_field_fails_instead_of_taking_the_false_way() -> None:
    path = "$.nodes.agent.out.needsApproval"
    with pytest.raises(StepError) as refused:
        await flow_if(_if(path, {"nodes": {"agent": {"out": {"text": "No invoice id was given."}}}}))
    assert path in refused.value.plain
    decided = await flow_if(_if(path, {"nodes": {"agent": {"out": {"needsApproval": True}}}}))
    assert decided.port == "true"
    # A value present as null, and a step on a branch not taken, still compare as false.
    assert (await flow_if(_if(path, {"nodes": {"agent": {"out": {"needsApproval": None}}}}))).port == "false"
    assert (await flow_if(_if(path, {"nodes": {}}))).port == "false"
