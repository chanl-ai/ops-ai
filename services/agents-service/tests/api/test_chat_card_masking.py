"""The card a chat shows for a workflow run its reply started, read by GET /v1/runs/{run_id}?inChat=true, by failure
mode: the team shows real values and the chat's agent masks, and the card shows an email the chat itself would mask;
neither masks, and the card hides a value the chat shows."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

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


async def ended_run(c: AsyncClient, rt: Runtime, lines: Lines, *, agent_masks: bool) -> str:
    """A run that a chat's reply started and a worker ended with an email in its output. Its team shows real values;
    the chat's agent masks as `agent_masks` says."""
    ends = {"outcome": "made", "output": {"contact": EMAIL}}
    await publish(rt, flow(WORKFLOW, {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ends}, {}))
    hold(rt, AGENT, redact_pii=agent_masks)
    run = await started_one(c, rt, lines, await chat(c))
    await worked(rt)
    assert await runs(rt) == [(run, "succeeded")], await runs(rt)
    async with rt.db.connect() as conn:
        team = (await conn.execute(select(engine_runs.c.team_id).where(engine_runs.c.id == run))).scalar_one()
    rt.policies = Policies({team: False})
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
