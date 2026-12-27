"""Which tools a turn is offered and how many discovery calls it gets, by failure mode: a mid-sized agent hiding its
tools, a large one offering every schema, a few tools with very long schemas filling the prompt, and the deployment's
discovery cap not reaching the turn or overriding the agent's own. Settings come through the catalogue, as a chat
turn's do, with the install flag tool_search on."""

from __future__ import annotations

import json
from typing import Any, cast

from ops_agent_kernel.types import ToolGrant
from ops_agents.activities.catalog import AgentDefinition, load_catalog
from ops_agents.api.agent_registry import definition_of
from ops_agents.api.run_trace import trace_of
from ops_agents.graphs.common import turn_event
from ops_agents.store.events import EventOut
from ops_service_kit.http import Json
from tests.conftest import SEED as SEED_DIR
from tests.unit.test_tool_search_mode import BALANCE, FILLER, Model, Tools, call, say, turn

CATALOG = load_catalog(SEED_DIR, tool_search=True)
AGENT = CATALOG.agents[0]
SETTINGS = CATALOG.settings_for(AGENT, "m")
BUILTINS_ONLY = ["plan", "present", "search_tools"]


async def test_25_small_tools_are_all_offered() -> None:
    model = Model([say("Priya's balance is ready.")])
    await turn(model, Tools(), [*FILLER[:24], BALANCE], user_turn="What is Priya's balance?", settings=SETTINGS)
    assert "get_account_balance" in model.offered[0] and len(model.offered[0]) == 25 + 3, model.offered[0]


async def test_31_tools_hide_behind_search() -> None:
    model = Model([say("I need to look first.")])
    await turn(model, Tools(), [*FILLER[:30], BALANCE], user_turn="What is Priya's balance?", settings=SETTINGS)
    assert model.offered[0] == BUILTINS_ONLY, model.offered[0]


async def test_ten_tools_with_long_schemas_hide_behind_search() -> None:
    # A trade desk's order tools, each with a long field list: about 1,500 tokens a schema, 15,000 for ten.
    fields: Json = {f"field_{n}": {"type": "string", "description": "x" * 60} for n in range(70)}
    schema: Json = {"type": "object", "properties": fields}
    grants = [ToolGrant(f"orders_tool_{n}", "orders", "An order tool.", "read", schema) for n in range(10)]
    model = Model([say("I need to look first.")])
    await turn(model, Tools(), grants, user_turn="Book the order.", settings=SETTINGS)
    assert model.offered[0] == BUILTINS_ONLY, model.offered[0]


async def test_the_deployment_discovery_cap_reaches_the_turn_and_an_agent_value_wins() -> None:
    # A rehearsal needed four discovery calls before it could answer; a cap of 3 starved it.
    steps = [call("search_tools", {"queries": [f"balance {n}"]}) for n in range(4)] + [say("Balance ready.")]
    result = await turn(Model(steps), Tools(), [BALANCE], user_turn="What is Priya's balance?", settings=SETTINGS)
    searches = [c.status for c in result.tool_calls if c.tool == "search_tools"]
    assert searches == ["ok"] * 4 and result.status == "completed", (searches, result.error)
    deployment = load_catalog(SEED_DIR, max_builtin_calls=4)
    own = AGENT.model_copy(update={"max_builtin_calls": 2})
    caps = [SETTINGS, deployment.settings_for(AGENT, "m"), deployment.settings_for(own, "m")]
    assert [s.max_builtin_calls for s in caps] == [6, 4, 2], "the kernel's default, the deployment's, the agent's"


def _defined(tools: Json, **spec: Any) -> AgentDefinition:
    """An agent version as the registry stores it after a spec save with the agent's tool settings."""
    stored: Json = {"name": "Wealth desk", "role": "Answers advisers.", "model": "", "tools": tools, **spec}
    return definition_of("ag_wealth", 1, stored)


async def test_a_pinned_tool_is_offered_above_the_hide_point() -> None:
    # Fails when a pin does not reach the turn: the balance tool hides behind search with the other 30.
    agent = _defined({"pinned": ["get_account_balance"]}, toolIds=["get_account_balance"])
    model = Model([say("Priya's balance is ready.")])
    settings = CATALOG.settings_for(agent, "m")
    await turn(model, Tools(), [*FILLER[:30], BALANCE], user_turn="What is Priya's balance?", settings=settings)
    assert model.offered[0] == ["get_account_balance", *BUILTINS_ONLY], model.offered[0]


async def test_pins_past_the_schema_budget_are_deferred_and_the_rest_still_offered() -> None:
    # Fails when pins skip the 12,000-token schema budget: 40 pinned order tools of about 2,000 tokens each send every
    # schema on every step and the provider refuses the turn. Fails too when no pin is offered at all.
    fields: Json = {f"field_{n}": {"type": "string", "description": "x" * 60} for n in range(70)}
    schema: Json = {"type": "object", "properties": fields}
    grants = [ToolGrant(f"orders_tool_{n:02d}", "orders", "An order tool.", "read", schema) for n in range(40)]
    names = [g.name for g in grants]
    settings = CATALOG.settings_for(_defined({"pinned": [*names]}, toolIds=names), "m")
    model = Model([say("Booked.")])
    await turn(model, Tools(), grants, user_turn="Book the order.", settings=settings)
    offered = [g for g in grants if g.name in model.offered[0]]
    sent = [{"name": g.name, "description": g.description, "parameters": g.input_schema} for g in offered]
    tokens = len(json.dumps(sent)) // 4
    assert 0 < len(sent) < len(names) and tokens <= 12000, (len(sent), tokens)


async def test_pins_are_capped_by_tool_count_as_well_as_tokens() -> None:
    # Fails when pins skip the count cap: 200 tiny tools fit the token budget, so all of them are sent on every step and
    # the direct OpenAI path refuses a request with more than 128 tools.
    schema: Json = {"type": "object", "properties": {"id": {"type": "string"}}}
    grants = [ToolGrant(f"short_tool_{n:03d}", "desk", "A short tool.", "read", schema) for n in range(200)]
    names = [g.name for g in grants]
    settings = CATALOG.settings_for(_defined({"pinned": [*names]}, toolIds=names), "m")
    model = Model([say("Done.")])
    await turn(model, Tools(), grants, user_turn="Look up the record.", settings=settings)
    pins, above = [t for t in model.offered[0] if t in names], cast(int, SETTINGS.tool_search_above)
    assert 0 < len(pins) <= above and len(model.offered[0]) < 128, (len(pins), len(model.offered[0]), above)


async def test_the_agent_discovery_cap_stops_searches_and_the_trace_names_it() -> None:
    # Fails when discoveryCap does not reach the turn (the default 6 lets all 3 searches run), or when a turn that hit
    # the cap and still answered leaves no mark the run trace can show.
    settings = CATALOG.settings_for(_defined({"discoveryCap": 2}), "m")
    steps = [call("search_tools", {"queries": [f"balance {n}"]}) for n in range(3)] + [say("Balance ready.")]
    result = await turn(Model(steps), Tools(), [BALANCE], user_turn="What is Priya's balance?", settings=settings)
    searches = [c.status for c in result.tool_calls if c.tool == "search_tools"]
    assert result.status == "completed" and result.text == "Balance ready.", (result.status, result.error)
    reached = cast(int | None, getattr(result, "discovery_cap_reached", None))
    assert len(searches) == 3 and reached == 2, (searches, reached)
    data = turn_event(result, loop="auto", version=1)
    event = EventOut(id="e1", seq=1, type="turn", thread_id="th", run_id="r1", node=None, at="2026-12-13", data=data)
    step = trace_of("th", "r1", [event]).steps[0]
    assert step.detail == {"discoveryCapReached": 2}, step.detail


def test_knowledge_search_off_gives_the_turn_no_knowledge_and_on_restores_it() -> None:
    # Fails when the switch is ignored (search_knowledge still granted), when off still hands the turn its bases (the
    # automatic knowledge block would search them and the answer cite them; every turn path reads the bases from the
    # definition), or when unset stops being today's default.
    bases: Json = {
        "collections": ["kb_house_view"],
        "allTeamKnowledgeBases": True,
        "toolIds": ["search_knowledge", "get_account_balance"],
    }
    agents = [_defined({"knowledgeSearch": on}, **bases) for on in (False, True, None)]
    assert agents[0].granted_tools() == ["get_account_balance"], agents[0].granted_tools()
    assert (agents[0].default_kb_ids, agents[0].all_team_knowledge) == ([], False), agents[0]
    assert all("search_knowledge" in a.granted_tools() for a in agents[1:]), [a.granted_tools() for a in agents]
    assert all((a.default_kb_ids, a.all_team_knowledge) == (["kb_house_view"], True) for a in agents[1:])
