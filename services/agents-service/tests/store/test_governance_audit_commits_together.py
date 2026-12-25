"""An agent's owner changed with no audit entry: `set_governance` must commit the row and its entries together."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from ops_agents.store.agent_registry import AgentRegistry
from ops_store import isolation
from ops_store.audit import record


async def test_an_entry_that_cannot_be_written_leaves_the_agent_as_it_was(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(database_url)

    async def second_fails(*args: Any, **kwargs: Any) -> str:
        if kwargs["detail"]["field"] == "sponsor":
            raise RuntimeError("no entry")
        return await record(*args, **kwargs)

    monkeypatch.setattr("ops_agents.store.agent_registry.record_audit", second_fails)
    reg = AgentRegistry(engine)
    try:
        with isolation.scope(f"t_{uuid4().hex[:10]}", "team_cards"):
            aid = await reg.create({"name": "Card desk"}, by="t", team_id="team_cards", owner="a@bank.example")
            before = await reg.row(aid)
            with pytest.raises(RuntimeError, match="no entry"):
                await reg.set_governance(aid, {"owner": "b@bank.example", "sponsor": "c@bank.example"}, by="t")
            assert await reg.row(aid) == before
    finally:
        await engine.dispose()
