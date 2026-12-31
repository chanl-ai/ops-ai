"""Stop (POST /v1/threads/{id}/runs/{run}/cancel) where a reply is not the only thing running, by failure mode: an
agent the reply asked goes on calling its tools after the stop; and a stop of a reply that waits for an approval is
taken, so the approval can no longer be decided."""

from __future__ import annotations

import asyncio

import pytest
from httpx import AsyncClient

from ops_agent_kernel.ports import ToolOutcome
from ops_agent_kernel.testing import Answer
from ops_agents.activities.tools import LocalToolExecutor
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_action_roles import ADMIN, VIEWER
from tests.api.test_chat_reviews import (
    APPROVER,
    ASKER,
    _hold,  # pyright: ignore[reportPrivateUsage]
    client,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)


class HeldAtTheHelper:
    """The scripted model, held on the second call of the reply (the asked agent's first) until `release` is set."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.inner = conftest.scripted

    async def __call__(self, messages: list[Json], tools: list[Json]) -> Answer:
        if conftest.last_user_text(messages).startswith("<remember>"):
            return self.inner(messages, tools)
        self.calls += 1
        if self.calls == 2:
            self.asked.set()
            await self.release.wait()
        return self.inner(messages, tools)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Every call the app's stand-in for the systems behind the tools is asked to run: the tool, and whether the call
    carried an approval."""
    seen: list[tuple[str, bool]] = []
    execute = LocalToolExecutor.execute

    async def recorded(
        self: LocalToolExecutor, tool: str, arguments: Json, *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        seen.append((tool, bool(approval_token)))
        return await execute(self, tool, arguments, key=key, approval_token=approval_token)

    monkeypatch.setattr(LocalToolExecutor, "execute", recorded)
    return seen


async def runs(c: AsyncClient, thread: str, headers: dict[str, str], status: str) -> list[str]:
    res = await c.get(f"/v1/threads/{thread}/runs", headers=headers)
    assert res.status_code == 200, res.text
    return [str(r["runId"]) for r in res.json()["data"] if r["status"] == status]


async def test_a_stopped_reply_also_stops_the_agent_it_asked(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: list[tuple[str, bool]],
) -> None:
    c, _ = stack
    held = HeldAtTheHelper()
    monkeypatch.setattr(conftest, "scripted", held)
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    # The asked agent's model answers CHQ- with a lookup_account call: the call the stop must keep from running.
    sending = asyncio.create_task(
        c.post(
            f"/v1/chat/threads/{thread}/messages",
            json={"content": ask("ag_fraud", "What is on account CHQ-2219?")},
            headers=VIEWER,
        )
    )
    await asyncio.wait_for(held.asked.wait(), 30)
    (run_id,) = await runs(c, thread, VIEWER, "running")
    stop = await c.post(f"/v1/threads/{thread}/runs/{run_id}/cancel", headers=VIEWER)
    assert stop.status_code == 200, stop.text
    held.release.set()
    res = await asyncio.wait_for(sending, 60)
    assert res.status_code == 200, res.text

    assert "lookup_account" not in [tool for tool, _ in asked], f"the asked agent still ran its tool: {asked}"
    assert held.calls == 2, f"the model was called {held.calls} times: after the stop, neither agent asks it again"


async def test_a_stop_of_a_reply_that_waits_for_an_approval_is_refused_and_the_approval_stays_open(
    client: AsyncClient,  # noqa: F811
) -> None:
    thread = await _hold(client)
    (waiting,) = await runs(client, thread, ASKER, "interrupted")
    stop = await client.post(f"/v1/threads/{thread}/runs/{waiting}/cancel", headers=ASKER)
    assert stop.status_code == 409 and stop.json()["error"]["code"] == "run_finished", stop.text
    decided = await client.post(f"/reviews/{thread}/decision", json={"decision": "approved"}, headers=APPROVER)
    assert decided.status_code == 200 and decided.json()["data"]["status"] == "approved", decided.text
