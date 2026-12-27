"""What a turn withholds from its person, by failure mode: the model is not told, so it answers that the tool does
not exist; or a turn that withholds nothing carries the heading and the model refuses for no reason."""

from __future__ import annotations

from typing import Any

from ops_agent_kernel.types import TurnRequest
from tests.unit.test_plan_tool import READ, SETTINGS, run, scripted

HEADING = "## Not available to this person"
SENTENCE = "The workflow dispute_email: this person may not run workflows of the team that owns it."
ASK = "Start the dispute email workflow."


async def instructions(**more: Any) -> str:
    """The instructions the model gets for a turn built with `more`."""
    # `withheld` is not on TurnRequest yet: built through Any so the missing field fails the test, not the type check.
    request: Any = TurnRequest
    model, seen = scripted("I cannot start that for you.")
    await run(model, request("t1", "r1", SETTINGS, [READ], user_turn=ASK, **more))
    return seen[0]


async def test_the_model_is_told_what_the_turn_withholds_from_its_person() -> None:
    told = await instructions(withheld=[SENTENCE])
    assert HEADING in told, told
    assert SENTENCE in told.split(HEADING, 1)[1], "the sentence stands under the heading"


async def test_a_turn_that_withholds_nothing_has_no_such_heading() -> None:
    assert HEADING not in await instructions()
