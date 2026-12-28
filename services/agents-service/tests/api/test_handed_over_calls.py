"""The calls of an agent a chat was handed over to in one reply, by failure mode: a call at the same place in its turn
as one of the agent before it is answered with that agent's run; a name with a long agent id does not fit where a run
keeps it; and the same call, which is one run by rule, starts a second one while the first goes on. An agent that asks
for different inputs gets its own."""

from __future__ import annotations

import pytest

from ops_agent_kernel.testing import ToolCall
from ops_agents.activities.catalog import SpecLoop
from ops_engine.store.tables import engine_runs
from tests.api.test_chat_workflow_runs import (
    AGENT,
    HELPER,
    TOOL,
    WORKFLOW,
    Desk,
    Lines,
    calls,
    chat,
    desk,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    hold,
    model,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    run_named,
    say,
)

FIRST, SECOND = {"customer": "Priya Natarajan"}, {"customer": "Tomas Okafor"}


@pytest.mark.parametrize("asked", [SECOND, FIRST], ids=["another customer", "the same customer"])
async def test_the_agent_handed_to_gets_the_run_of_its_own_call_at_the_same_place_in_its_turn(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
    asked: dict[str, str],
) -> None:
    c, rt = desk
    hold(rt, AGENT, loop=SpecLoop(kind="swarm"), handoffs=[HELPER])
    hold(rt, HELPER, loop=SpecLoop(kind="single"))
    thread = await chat(c)
    hand = [ToolCall("hand_over", {"agentId": HELPER, "message": "Make the other report."})]
    model.then([ToolCall(TOOL, FIRST)], hand, "A colleague takes over.", [ToolCall(TOOL, asked)], "Both are started.")
    one, two = calls(await say(c, thread, "Make both reports."))
    assert (one["status"], two["status"]) == ("success", "success"), two["output"]
    async with rt.db.connect() as conn:
        rows = (await conn.execute(engine_runs.select().where(engine_runs.c.workflow_id == WORKFLOW))).all()
    made = {r.id: r.input["customer"] for r in rows}
    wanted = {run_named(one): FIRST["customer"], run_named(two): asked["customer"]}
    assert len(rows) == (1 if asked == FIRST else 2), made
    assert made == wanted, f"each agent is answered with the run of its own call: {made}"
    # An agent's id has at most 64 characters, a run's key 200.
    assert all(len(r.run_key) + 64 - len(HELPER) <= 200 for r in rows), [r.run_key for r in rows]
