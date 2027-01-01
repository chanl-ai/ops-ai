"""The agent page shows what works, by failure mode: the test panel promising a different
approval from the one a real run opens; recent runs missing a chat or listing another agent's; and a control the
page offers that the runtime never reads."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.testing import Answer, Reply, ToolCall, trailing_tool_results
from ops_agents.activities.tool_directory import CatalogTools, OperationRef
from ops_agents.api.agent_registry import CONTROLS, GUARDRAILS, definition_of
from ops_agents.api.app import create_app
from ops_agents.api.deps import Runtime
from ops_agents.store.base import metadata
from ops_engine.store import metadata as engine_metadata
from ops_pii import masked
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests.api.test_chat import new_thread, send
from tests.conftest import (
    SCRIPTED_PLAN,
    SEED,
    FakeGraphModels,
    fixture_knowledge,
    plan_first_refused,
    scripted_model,
)

from ..saves import save_agent

WIRE = "Place a 24-hour hold on wire W-88213"


@pytest.fixture
async def stack() -> AsyncIterator[tuple[AsyncClient, Runtime]]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as c:
        await c.run_sync(metadata.create_all)
        await c.run_sync(engine_metadata.create_all)  # the runner's tables, as a migrated database has them
    app = create_app(
        Settings(database_url="sqlite+aiosqlite://", seed_dir=SEED),
        model=scripted_model(),
        engine=engine,
        checkpointer=InMemorySaver(),
        graph_models=FakeGraphModels(),
        knowledge=fixture_knowledge(),
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client, cast(Runtime, app.state.runtime)


async def test_the_test_panel_shows_the_approval_a_real_run_opens(stack: tuple[AsyncClient, Runtime]) -> None:
    client, _ = stack
    turn = (await client.post("/v1/agents/ag_fraud/test", json={"message": WIRE})).json()["data"]
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": WIRE})
    widget = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    real = widget.get("data", widget)
    shown = turn["wouldPause"]
    assert (shown["tool"], shown["action"], shown["stepUp"]) == (real["tool"], real["action"], bool(real["stepUp"])), (
        shown,
        widget,
    )


@pytest.mark.parametrize(
    ("named", "title", "action"),
    [
        ("wire_id", "Outbound wire W-88213: hold", "Wire W-88213: hold, 24 hours"),
        # A value the card's words name and the call has under no such name: every input is a row instead.
        ("payment", "Place wire hold", None),
    ],
)
async def test_an_approval_names_what_it_is_for_however_the_call_spells_it(
    stack: tuple[AsyncClient, Runtime], monkeypatch: pytest.MonkeyPatch, named: str, title: str, action: str | None
) -> None:
    """The card's words name `wireId`; the operation takes the wire under `named`."""
    client, _ = stack
    catalogue = CatalogTools.operations
    call = ToolCall("place_wire_hold", {named: "W-88213", "action": "hold", "hours": 24, "reason": "New payee."})

    async def operations(self: CatalogTools) -> list[OperationRef]:
        return [
            dataclasses.replace(o, input_schema={"type": "object", "properties": {named: {"type": "string"}}})
            if o.name == call.name
            else o
            for o in await catalogue(self)
        ]

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if refused := plan_first_refused(messages):
            return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), *refused])
        return "Done." if trailing_tool_results(messages) else Reply(tool_calls=[call])

    monkeypatch.setattr(CatalogTools, "operations", operations)
    monkeypatch.setattr("tests.conftest.scripted", script)
    turn = (await client.post("/v1/agents/ag_fraud/test", json={"message": WIRE})).json()["data"]
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": WIRE})
    message = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    card: dict[str, Any] = next(w for w in message["widgets"] if w["kind"] == "approval")
    assert card["title"] == title and "W-88213" in [f["value"] for f in card["fields"]], card
    assert card["action"] == turn["wouldPause"]["action"] and card["action"] in message["content"], (card, turn)
    assert action is None or card["action"] == action, card


RELEASE: Json = {"wireId": "W-88213", "action": "release", "hours": 24}
PLAIN = "Place wire hold"
MEMBER = 123456789


@pytest.mark.parametrize(
    ("sent", "title", "rows"),
    [
        (RELEASE, "Outbound wire W-88213: release", {("Wire", "W-88213"), ("Action", "release"), ("Hours", "24")}),
        ({**RELEASE, "then": "release_funds"}, PLAIN, {("Then", "release_funds"), ("Action", "release")}),
        ({**RELEASE, "wire_id": "W-1"}, PLAIN, {("Wire id", "W-88213"), ("Wire id", "W-1")}),
        ({**RELEASE, "wireId": ""}, PLAIN, {("Wire id", "(empty)"), ("Hours", "24")}),
        (
            {**RELEASE, "rate": 0.0525, "fee": {"share": 4e-7}, "limit": 1250000.0},
            PLAIN,
            {("Rate", "0.0525"), ("Fee · Share", "0.0000004"), ("Limit", "1,250,000")},
        ),
        (
            {**RELEASE, "memberId": MEMBER, "person": {"memberId": MEMBER}, "owners": [{"memberIds": [MEMBER]}]},
            PLAIN,
            {("Member id", str(MEMBER)), ("Person · Member id", str(MEMBER)), ("Owners · 1 · Member ids", str(MEMBER))},
        ),
        ({**RELEASE, "payee": MEMBER}, PLAIN, {("Payee", str(MEMBER))}),
    ],
    ids=[
        "every input is named",
        "one is not named",
        "two spellings of one",
        "an empty value",
        "decimals",
        "an id",
        "a long number",
    ],
)
async def test_an_approver_reads_every_input_a_call_sends_in_chat_and_in_human_tasks(
    stack: tuple[AsyncClient, Runtime],
    monkeypatch: pytest.MonkeyPatch,
    sent: Json,
    title: str,
    rows: set[tuple[str, str]],
) -> None:
    client, _ = stack

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if refused := plan_first_refused(messages):
            return Reply(tool_calls=[ToolCall("plan", SCRIPTED_PLAN), *refused])
        return "Done." if trailing_tool_results(messages) else Reply(tool_calls=[ToolCall("place_wire_hold", sent)])

    monkeypatch.setattr("tests.conftest.scripted", script)
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": WIRE})
    message = (await client.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    card: dict[str, Any] = next(w for w in message["widgets"] if w["kind"] == "approval")
    task: dict[str, Any] = (await client.get(f"/reviews/{thread['id']}")).json()["data"]
    assert card["title"] == title, card
    for shown in (card["fields"], task["actionFields"]):
        read = [(f["label"], f["value"]) for f in shown]
        assert rows <= set(read) and len(read) == len(sent), read
        # Who may not decide it reads the same rows masked: an id must still be read as one.
        assert str(MEMBER) not in json.dumps(masked(shown)).replace(",", ""), shown
    # What approving does is the template's to say only when the template says the whole call.
    said = [str(w) for w in (card.get("consequence"), task["consequence"], card["toolLabel"], task["actionLabel"])]
    assert ["sends the wire" in w for w in said[:2]] == [title != PLAIN] * 2, said
    assert title != PLAIN or said[2:] == [PLAIN] * 2, said


async def test_recent_runs_are_the_agents_own_threads_newest_first(stack: tuple[AsyncClient, Runtime]) -> None:
    client, _ = stack
    first = await new_thread(client)
    await send(client, first["id"], {"content": "What is the daily wire limit?"})
    other = await new_thread(client, "ag_branch", ["kb_support"])
    second = await new_thread(client)
    runs = (await client.get("/v1/agents/ag_fraud/runs")).json()["data"]
    assert [r["threadId"] for r in runs] == [second["id"], first["id"]], runs
    assert {r["kind"] for r in runs} == {"chat"} and other["id"] not in [r["threadId"] for r in runs]
    assert (await client.get("/v1/agents/ag_nobody/runs")).status_code == 404


def test_the_page_offers_exactly_the_guardrail_settings_a_turn_reads() -> None:
    spec: Json = {"name": "A", "role": "B", "instructions": "C", "guardrails": dict(GUARDRAILS)}
    base = definition_of("ag_x", 1, spec)
    changed: Json = {
        "redactPii": False,
        "maxToolCallsPerTurn": 2,
        "maxModelCallsPerTurn": 3,
        "maxModelCallsPerConversation": 7,
        "maxCostPerConversation": 9.5,
        "whenUnsure": "decline",
        "blockedTopics": ["crypto"],
    }
    read: list[str] = []
    for k, v in changed.items():
        offered: Json = {**spec, "guardrails": {**GUARDRAILS, k: v}}
        if definition_of("ag_x", 1, offered) != base:
            read.append(k)
    assert read == CONTROLS["guardrails"], f"the page offers {CONTROLS['guardrails']}; a turn reads {read}"


async def test_the_agent_says_which_controls_work(stack: tuple[AsyncClient, Runtime]) -> None:
    client, _ = stack
    fraud = (await client.get("/v1/agents/ag_fraud")).json()["data"]
    assert fraud["controls"] == {
        "channels": ["chat"],
        "guardrails": [
            "redactPii",
            "maxToolCallsPerTurn",
            "maxModelCallsPerTurn",
            "maxModelCallsPerConversation",
            "maxCostPerConversation",
        ],
        "evals": True,
    }


async def test_caps_are_optional_numbers_with_no_ceiling(stack: tuple[AsyncClient, Runtime]) -> None:
    """Caps are optional or realistically large; empty is no cap. Seeds keep theirs low."""
    client, rt = stack
    made = (await client.post("/v1/agents", json={"name": "Big Job", "role": "Works long"})).json()["data"]
    assert (made["guardrails"]["maxToolCallsPerTurn"], made["guardrails"]["maxModelCallsPerTurn"]) == (None, 50)
    fraud = (await client.get("/v1/agents/ag_fraud")).json()["data"]
    assert fraud["guardrails"]["maxToolCallsPerTurn"] == 6 and fraud["guardrails"]["maxModelCallsPerTurn"] == 8
    # The caps live on the spec's loop: a cap left out is no cap the builder set.
    saved = await save_agent(client, "ag_fraud", {"loop": {"kind": "auto", "maxToolCalls": 200}})
    assert saved.status_code == 200, saved.text
    spec = (await client.get("/v1/agents/ag_fraud")).json()["data"]
    defn = definition_of("ag_fraud", spec["version"], {"name": "x", "role": "y", "guardrails": spec["guardrails"]})
    assert (defn.max_tool_calls, defn.max_model_calls) == (200, 50), "an empty model-call cap is the platform's 50"
    settings = rt.catalog.settings_for(defn, "m")
    assert (settings.max_tool_calls, settings.max_steps) == (200, 50)
    zero = await save_agent(client, "ag_fraud", {"loop": {"kind": "auto", "maxSteps": 0}})
    assert zero.status_code == 422, zero.text


def test_a_version_saved_before_the_model_call_cap_keeps_eight() -> None:
    old: Json = {"name": "x", "role": "y", "guardrails": {"maxToolCallsPerTurn": 6, "redactPii": True}}
    assert definition_of("ag_x", 1, old).max_model_calls == 8


def test_no_saved_model_call_cap_reaches_the_kernel_as_unlimited() -> None:
    """None would leave the loop without a model-call limit: a looping agent spending real calls until the deadline."""
    shapes: list[Json] = [{"maxModelCallsPerTurn": None}, {}, {"maxModelCallsPerTurn": 400}]
    for caps in shapes:
        defn = definition_of("ag_x", 1, {"name": "x", "role": "y", "guardrails": caps})
        assert isinstance(defn.max_model_calls, int) and defn.max_model_calls > 0, (caps, defn.max_model_calls)
