"""Which tools a turn is offered and how many discovery calls it gets, by failure mode: a mid-sized agent hiding its
tools, a large one offering every schema, a few tools with very long schemas filling the prompt, and the deployment's
discovery cap not reaching the turn or overriding the agent's own. Settings come through the catalogue, as a chat
turn's do, with the install flag tool_search on."""

from __future__ import annotations

from ops_agent_kernel.types import ToolGrant
from ops_agents.activities.catalog import load_catalog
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
