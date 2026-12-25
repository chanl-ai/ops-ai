"""The defaults the version comparison leaves out (ops_contracts.agent_settings) are the defaults the spec's models
write and the runtime's loop settings run on: a default changed in one place and not the other fails here. Caller
limits are left out only when every key they hold is at its default, so a key added later counts as a set limit."""

from __future__ import annotations

import dataclasses
from typing import Any, get_args

import pytest
from pydantic import BaseModel
from pydantic.alias_generators import to_snake

from ops_agent_kernel.types import LoopSettings
from ops_agents.domain import agent_spec as spec
from ops_contracts.agent_settings import DOCUMENT_KEY, settings_of

# Each loop kind's model with the parts it cannot be written without.
LOOPS: dict[str, tuple[type[BaseModel], dict[str, Any]]] = {
    "auto": (spec.LoopAuto, {}),
    "single": (spec.LoopSingle, {}),
    "plan_execute": (spec.LoopPlanExecute, {}),
    "supervisor": (spec.LoopSupervisor, {}),
    "swarm": (spec.LoopSwarm, {}),
    "workflow": (spec.LoopWorkflow, {"workflow": "claims_intake"}),
    "evaluator": (spec.LoopEvaluator, {"rubric": "Names the claim number."}),
    "long_running": (spec.LoopLongRunning, {}),
}
# The parts of a spec only its document holds, as objects, with what each cannot be written without. Helper agents
# are a list, and evals left out means the agent's saved cases, so neither has defaults to compare.
DOCUMENT_PARTS: dict[str, tuple[type[BaseModel], dict[str, Any]]] = {
    "sandbox": (spec.Sandbox, {"image": "python"}),
    "hooks": (spec.Hooks, {}),
    "output": (spec.Output, {}),
}
# What a version of model `fast` with no tools, knowledge or widgets stores for caller limits nobody set.
UNSET_LIMITS: dict[str, Any] = {
    "allowedModels": ["fast"],
    "defaultModel": "fast",
    "allowedKnowledgeBaseIds": [],
    "switchableToolIds": [],
    "callersMayAddInstructions": False,
    "switchableWidgetIds": [],
}


def _held(field: str, value: dict[str, Any]) -> dict[str, Any]:
    """The settings of a version whose document holds `value` as `field`."""
    return settings_of({DOCUMENT_KEY: {"written": {field: value}}})


def _spelled_out(model: type[BaseModel], needed: dict[str, Any]) -> dict[str, Any]:
    """`needed` with every default of `model` written beside it, as a spec that names each one."""
    return model.model_validate(needed).model_dump(by_alias=True, mode="json")


@pytest.mark.parametrize("kind", list(LOOPS))
def test_a_loop_with_its_defaults_spelled_out_is_the_loop_left_at_them_and_runs_on_them(kind: str) -> None:
    models = get_args(get_args(spec.Loop)[0])
    kinds = {get_args(m.model_fields["kind"].annotation)[0] for m in models}
    assert kinds == set(LOOPS), f"loop kinds with no model named here: {kinds ^ set(LOOPS)}"
    model, needed = LOOPS[kind]
    bare = {"kind": kind, **needed}
    assert _held("loop", _spelled_out(model, bare)) == _held("loop", bare)
    runs_on = {f.name: f.default for f in dataclasses.fields(LoopSettings)}
    differs = {
        name: (f.default, runs_on[to_snake(name)])
        for name, f in model.model_fields.items()
        # None in the runtime keeps the agent's own cap, which the stored version holds.
        if name not in bare and f.default is not None and runs_on.get(to_snake(name)) not in (None, f.default)
    }
    assert not differs, f"the spec's default and the runtime's differ for {differs}"


@pytest.mark.parametrize("field", list(DOCUMENT_PARTS))
def test_a_document_part_with_its_defaults_spelled_out_is_the_part_left_at_them(field: str) -> None:
    model, needed = DOCUMENT_PARTS[field]
    assert _held(field, _spelled_out(model, needed)) == _held(field, needed)


def test_caller_limits_holding_a_key_the_comparison_does_not_know_are_a_set_limit() -> None:
    assert "limits" not in settings_of({"model": "fast", "limits": UNSET_LIMITS})
    assert "limits" in settings_of({"model": "fast", "limits": {**UNSET_LIMITS, "maxTurnsPerCaller": 5}})
