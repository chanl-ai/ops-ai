"""The card a chat shows for a workflow run its reply started, read by GET /v1/runs/{run_id}?inChat=true, by failure
mode: the team shows real values and the chat's agent masks, and the card shows an email the chat itself would mask;
neither masks, and the card hides a value the chat shows; the chat or its agent cannot be read, and the card shows the
value; the team masks and the agent does not, and the card shows it."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from ops_agents.api.deps import Runtime
from ops_engine.store.tables import engine_runs
from tests.api.test_chat_workflow_runs import (  # noqa: F401
    AGENT,
    WORKFLOW,
    Desk,
    Lines,
    chat,
    desk,  # pyright: ignore[reportUnusedImport]
    hold,
    model,  # pyright: ignore[reportUnusedImport]
    runs,
    started_one,
)
from tests.api.test_engine_workflow_tool import publish
from tests.api.test_workflow_call_next_message import worked
from tests.engine.test_run_reads_masked import Policies
from tests.engine.test_wait_and_reminders import flow

EMAIL, MASKED = "mia.tan@example.com", "[email]"


async def ended_run(c: AsyncClient, rt: Runtime, lines: Lines, *, agent_masks: bool, team_masks: bool = False) -> str:
    """A run that a chat's reply started and a worker ended with an email in its output. Its team and the chat's agent
    mask as `team_masks` and `agent_masks` say."""
    ends = {"outcome": "made", "output": {"contact": EMAIL}}
    await publish(rt, flow(WORKFLOW, {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ends}, {}))
    hold(rt, AGENT, redact_pii=agent_masks)
    run = await started_one(c, rt, lines, await chat(c))
    await worked(rt)
    assert await runs(rt) == [(run, "succeeded")], await runs(rt)
    async with rt.db.connect() as conn:
        team = (await conn.execute(select(engine_runs.c.team_id).where(engine_runs.c.id == run))).scalar_one()
    rt.policies = Policies({team: team_masks})
    return run


async def contact(c: AsyncClient, run: str, **query: str) -> object:
    """The contact in the run's output, as a read with `query` shows it."""
    read = await c.get(f"/v1/runs/{run}", params=query)
    assert read.status_code == 200, read.text
    data: dict[str, Any] = read.json()["data"]
    return data["output"]["contact"]


async def test_the_card_masks_when_the_chats_agent_does_and_the_runs_page_follows_the_team(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    run = await ended_run(c, rt, model, agent_masks=True)
    page = await contact(c, run)
    assert page == EMAIL, f"the run's page does not follow its team, which shows real values: {page}"
    card = await contact(c, run, inChat="true")
    assert card == MASKED, f"the chat's agent masks personal data and the card shows the email as written: {card}"


async def test_the_card_shows_real_values_when_neither_the_team_nor_the_agent_masks(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    run = await ended_run(c, rt, model, agent_masks=False)
    card = await contact(c, run, inChat="true")
    assert card == EMAIL, f"neither the team nor the chat's agent masks and the card hides the email: {card}"


@pytest.mark.parametrize("gone", ["chat", "agent"])
async def test_the_card_masks_when_the_chat_or_its_agent_cannot_be_read(
    gone: str,
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    run = await ended_run(c, rt, model, agent_masks=False)
    before = await contact(c, run, inChat="true")
    assert before == EMAIL, f"the card hides the email before the {gone} is gone: {before}"
    if gone == "chat":
        async with rt.db.begin() as conn:
            await conn.execute(update(engine_runs).where(engine_runs.c.id == run).values(chat_id="th_gone"))
    else:
        rt.catalog.agents[:] = [a for a in rt.catalog.agents if a.id != AGENT]
    card = await contact(c, run, inChat="true")
    assert card == MASKED, f"the {gone} cannot be read and the card shows the email as written: {card}"


async def test_the_card_masks_when_the_team_does_and_the_agent_does_not(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
) -> None:
    c, rt = desk
    run = await ended_run(c, rt, model, agent_masks=False, team_masks=True)
    card = await contact(c, run, inChat="true")
    assert card == MASKED, f"the run's team masks personal data and the card shows the email as written: {card}"
