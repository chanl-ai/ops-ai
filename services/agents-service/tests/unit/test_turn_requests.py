"""How the agent service writes a turn's request (graphs/turn_requests.py), by failure mode: the two ids change
places, so a turn that runs again sends its writes under new keys; a turn searches other bases than its agent may; and
one that goes on after an approval is given a question."""

from __future__ import annotations

from typing import Any, cast

import pytest

from ops_agent_kernel.types import AgentSettings, LoopSettings, Resume, ToolGrant, TurnRequest
from ops_agents.graphs.turn_requests import Bases, Differences, TurnIds, turn_request

SETTINGS = AgentSettings("ag_1", 1, [], "m")
READ = ToolGrant("sales_report", "books", "Totals the sales of a period.", "read", {"type": "object"})
APPROVED = cast(Resume, object())


@pytest.mark.parametrize(
    ("differ", "expected"),
    [
        ({"loop": LoopSettings("single"), "today": "Monday"}, {"user_turn": "What was May?"}),
        ({"resume": APPROVED, "withheld": ["delete_report"]}, {"user_turn": None}),
    ],
)
def test_a_turn_keeps_its_ids_its_bases_and_whether_it_has_a_question(
    differ: dict[str, Any], expected: dict[str, Any]
) -> None:
    made = turn_request(
        settings=SETTINGS,
        tools=(READ,),
        ask="What was May?",
        ids=TurnIds(turn_id="turn_1", run_id="run_1"),
        bases=Bases(("kb_1",), all_team=True),
        differ=Differences(**differ),
    )
    fields: dict[str, Any] = {"kb_ids": ["kb_1"], "all_team_knowledge": True, **expected, **differ}
    assert made == TurnRequest(turn_id="turn_1", run_id="run_1", settings=SETTINGS, tools=[READ], **fields)
