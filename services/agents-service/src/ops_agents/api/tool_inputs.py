"""The inputs a workflow's tool steps send that their tool does not take.

The gateway refuses such a call whatever the value is (tools-service `invalid_fields`), and a run meets that at the
step, which can be after a person approved the call. So a save warns of it and a publish is refused
(`unknown_tool_input`). Only a tool whose listed schema is closed is judged: an open one may take more than it names."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from ops_engine.definition import WorkflowDefinition
from ops_service_kit.http import Json, JsonValue

from ..activities.tool_directory import ToolDirectory, ToolsUnavailable
from .account_names import TOOL_STEP

CODE = "unknown_tool_input"


def unknown_tool_inputs(
    d: WorkflowDefinition, schemas: Mapping[str, Mapping[str, JsonValue]], level: str
) -> list[Json]:
    """One check of `level` per tool step of `d` that sends an input its tool's schema in `schemas` does not name."""
    out: list[Json] = []
    for n in d.nodes:
        operation, sent = str(n.parameters.get("operation") or ""), n.parameters.get("input")
        schema = schemas.get(operation)
        if n.type != TOOL_STEP or schema is None or not isinstance(sent, dict):
            continue
        takes = schema.get("properties") or {}
        if schema.get("additionalProperties") is not False or not isinstance(takes, dict):
            continue
        if unknown := [k for k in cast(Json, sent) if k not in takes]:
            allowed = ", ".join(takes) or "no input"
            out.append(
                {
                    "node": n.id,
                    "level": level,
                    "code": CODE,
                    "field": "input",
                    "message": f"Step {n.id} sends {', '.join(unknown)}, which {operation} does not take, so the call "
                    f"would be refused. It takes {allowed}.",
                }
            )
    return out


async def tool_input_warnings(directory: ToolDirectory, d: WorkflowDefinition) -> list[Json]:
    """The warnings for a definition being validated or saved; none when tools-service cannot be reached, since a
    warning never refuses a save."""
    if not any(n.type == TOOL_STEP for n in d.nodes):
        return []
    try:
        operations = await directory.operations()
    except ToolsUnavailable:
        return []
    return unknown_tool_inputs(d, {op.name: op.input_schema for op in operations}, "warning")
