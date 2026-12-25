"""The dev seed re-run over a database seeded before the stack's agents were approved for their tools, by failure
mode: the re-run does not reach an untouched tool set, or reaches it twice; it changes a tool set a person edited, or
skips it without a word; it takes an approval from another team.

`old` is the seed without the approvals SEED_TEAM holds for the operations the agents name; `new` is the seed as it
stands now. The agents' operations come from agents-service's seed/chat_agents.json."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.modules.directory import grant_reaches
from ops_tools.modules.seed import load
from ops_tools.store.modules import Approval, Module, ModuleStore

# The team agents-service seeds its agents under; spelled here because a service's tests may not import another service.
SEED_TEAM = "team_ops"
SERVICE = Path(__file__).parents[1]
STACK_SEED = SERVICE / "seed" / "tool_modules.json"
STACK_AGENTS = SERVICE.parent / "agents-service" / "seed" / "chat_agents.json"


@pytest.fixture
def engine(both_engine: AsyncEngine) -> AsyncEngine:
    """These tests run on PostgreSQL and SQL Server (conftest.database_url)."""
    return both_engine


def stack_seeds() -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """(old, new, module id by operation) for the operations the stack's agents name."""
    new: dict[str, Any] = json.loads(STACK_SEED.read_text())
    named = {t for a in json.loads(STACK_AGENTS.read_text()) for t in a["tools"] if not t.startswith("workflow:")}
    old: dict[str, Any] = json.loads(json.dumps(new))
    for m in old["modules"]:
        m["approvals"] = [
            a for a in m["approvals"] if not (a.get("workflowTeamId") == SEED_TEAM and named & set(a["operations"]))
        ]
    holder = {o["name"]: m["id"] for m in new["modules"] for o in m["operations"] if o["name"] in named}
    return old, new, holder


async def approvals_by_module(store: ModuleStore, tenant: str, seed: dict[str, Any]) -> dict[str, list[Approval]]:
    out: dict[str, list[Approval]] = {}
    for m in seed["modules"]:
        stored = await store.get(tenant, m["id"])
        assert stored is not None, m["id"]
        out[m["id"]] = list(stored["approvals"])
    return out


async def test_a_seed_run_gives_an_untouched_tool_set_its_teams_approvals_once(store: ModuleStore, tenant: str) -> None:
    old, new, holder = stack_seeds()
    now = datetime.now(UTC)
    await load(store, old, tenant_id=tenant, now=now)
    await load(store, new, tenant_id=tenant, now=now)
    once = await approvals_by_module(store, tenant, new)
    # The gateway's own rule: the team's workflows and agents reach an operation through an approval that names it.
    refused = [op for op, mod in holder.items() if not any(grant_reaches(a, SEED_TEAM, op, now) for a in once[mod])]
    assert refused == [], f"{SEED_TEAM} holds no approval for these after the re-run"
    await load(store, new, tenant_id=tenant, now=now)
    again = await approvals_by_module(store, tenant, new)
    for mod, rows in again.items():
        ids = [a["id"] for a in rows]
        assert len(ids) == len(set(ids)), f"{mod} holds an approval twice"
        assert ids == [a["id"] for a in once[mod]], f"{mod}: a second re-run changed its approvals"


async def test_a_seed_run_leaves_an_edited_tool_set_alone_and_says_so(
    store: ModuleStore, tenant: str, caplog: pytest.LogCaptureFixture
) -> None:
    old, new, holder = stack_seeds()
    now = datetime.now(UTC)
    await load(store, old, tenant_id=tenant, now=now)
    module_id = holder["place_wire_hold"]
    first = await store.get(tenant, module_id)
    assert first is not None
    person = cast(Module, {**first, "description": "edited by a person"})
    edited = await store.put(person, expected_revision=first["revision"])
    caplog.set_level(logging.INFO)
    await load(store, new, tenant_id=tenant, now=now)
    after = await store.get(tenant, module_id)
    assert after is not None
    assert after["description"] == "edited by a person"
    assert [a["id"] for a in after["approvals"]] == [a["id"] for a in edited["approvals"]], "an edited set was changed"
    # The approval it did not get is the cost of editing it, so the run names it for whoever seeds the database.
    noted = [r for r in caplog.records if r.name.startswith("ops_tools") and module_id in r.getMessage()]
    assert noted, f"the re-run skipped {module_id} without a word in the log: {caplog.text!r}"


async def test_a_seed_run_keeps_every_approval_of_every_other_team(store: ModuleStore, tenant: str) -> None:
    old, new, _ = stack_seeds()
    now = datetime.now(UTC)
    await load(store, old, tenant_id=tenant, now=now)
    before = await approvals_by_module(store, tenant, new)
    await load(store, new, tenant_id=tenant, now=now)
    after = await approvals_by_module(store, tenant, new)

    def kept(a: Mapping[str, Any]) -> tuple[Any, ...]:
        return a["id"], a["workflow_team_id"], a["workflow_id"], tuple(sorted(a["operations"])), a["status"]

    # Without a new approval the comparison below proves nothing: the re-run must have something to add.
    added = [kept(a) for mod, rows in after.items() for a in rows if kept(a) not in {kept(b) for b in before[mod]}]
    assert added, "the re-run added no approval, so there is nothing it could have taken from another team"
    for mod, rows in before.items():
        gone = [kept(a) for a in rows if kept(a) not in {kept(b) for b in after[mod]}]
        assert gone == [], f"{mod} lost approvals in the re-run"
