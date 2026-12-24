"""The knowledge step with nothing written to search with searches what arrives at it."""

import dataclasses
from typing import Any, cast

from ops_engine.compiler import ai_knowledge
from ops_engine.definition import WorkflowDefinition
from ops_engine.ports import EnginePorts

from .test_leftover_nodes import FakeTools, Passage, call


class Heard:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        self.asked.append(query)
        return []


async def test_an_empty_query_searches_what_the_joined_step_put_out() -> None:
    heard = Heard()
    step = call(
        "ops.ai.knowledge",
        {"kbIds": ["kb"]},
        ports=EnginePorts(tools=FakeTools(), reviews=cast(Any, None), knowledge=heard),  # type: ignore[arg-type]
    )
    node = {"type": "ops.ai.knowledge", "typeVersion": 1}
    definition = WorkflowDefinition.model_validate(
        {
            "schemaVersion": 2,
            "id": "wf",
            "nodes": [{**node, "id": "before"}, {**node, "id": step.node.id}],
            "connections": [{"from": {"node": "before", "port": "found"}, "to": {"node": step.node.id, "port": "in"}}],
        }
    )
    scope: Any = {"input": None, "nodes": {"before": {"out": "wire cutoff time"}}}
    await ai_knowledge(dataclasses.replace(step, definition=definition, scope=scope))
    assert heard.asked == ["wire cutoff time"]
