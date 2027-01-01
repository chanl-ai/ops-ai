"""The workflow worker's agent port (api/engine_agents.py), by failure mode: a turn that ends without its structured
answer (knowledge out of reach, a refusal, a tool limit) raised as unavailable, so the step retried the same turn and
paid for it again before failing (customer_summary on shared, 2026-10-18: two attempts, 16 model calls); a step's
tool-call cap that does not bound a model that keeps calling tools; a step's model the agent does not allow used
anyway."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.ports import KernelPorts, KnowledgeUnavailableError, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, Script, Structured, ToolCall, last_user_text, tool_names
from ops_agents.activities.catalog import AgentDefinition, load_catalog
from ops_agents.activities.tool_directory import OperationRef
from ops_agents.api.engine_agents import KernelAgents, StepRules
from ops_agents.graphs.common import GraphDeps, agent_grants
from ops_agents.store.agent_registry import AgentRegistry
from ops_agents.store.base import metadata
from ops_engine.ports import AgentRequest, PromptRequest
from ops_service_kit.http import Json
from tests.conftest import SEED, calls_in, model_on

SCHEMA: dict[str, Any] = {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}


class NoTools:
    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        raise AssertionError("no tool runs")


class KnowledgeDown:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        raise KnowledgeUnavailableError("kb-service is down")


class NoDirectory:
    async def operations(self) -> list[Any]:
        return []


def answers(messages: list[Json], tools: list[Json]) -> Answer:
    return Reply(tool_calls=[ToolCall("final_result", {"summary": "never asked"})])


async def test_a_turn_without_its_answer_takes_the_error_port_without_a_retry(local_tenant: None) -> None:
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    spec: Json = {"name": "Advisor", "role": "Summarises customers", "instructions": "", "collections": ["kb_people"]}
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_x", published=True)
    port = KernelAgents(
        db,
        load_catalog(SEED),
        KernelPorts(model_on(answers), NoTools(), KnowledgeDown()),
        NoDirectory(),
        "default",  # type: ignore[arg-type]
    )
    result = await port.turn(
        AgentRequest(agent_id=aid, message="Summarise Priya", turn_id="r:summarise:1", output_schema=SCHEMA)
    )
    assert (result.ok, result.code, result.output) == (False, "no_output", None), result
    assert result.error and "knowledge" in result.error.lower()


class Reads:
    def __init__(self) -> None:
        self.calls = 0

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls += 1
        return ToolOutcome(True, {"id": "CUS-1002", "name": "Priya Natarajan"})


class OneTool:
    async def operations(self) -> list[OperationRef]:
        return [
            OperationRef(
                "get_customer", "One customer", "read", {"type": "object", "properties": {}}, False, None, "Bank"
            )
        ]


def keeps_reading(messages: list[Json], tools: list[Json]) -> Answer:
    # A new customer each time: the kernel answers a repeated identical call from its first result instead.
    return Reply(tool_calls=[ToolCall("get_customer", {"customerId": f"C-{len(messages)}"})])


async def port_on(
    model: Any, tools: Any, *, spec: dict[str, Any] | None = None, agent_loop: bool = True
) -> tuple[KernelAgents, str]:
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    spec = spec or {"name": "Advisor", "role": "Summarises customers", "instructions": "", "toolIds": ["get_customer"]}
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_y", published=True)
    ports = KernelPorts(model, tools, KnowledgeDown())
    port = KernelAgents(db, load_catalog(SEED), ports, OneTool(), "default", agent_loop=agent_loop)  # type: ignore[arg-type]
    return port, aid


async def test_the_steps_tool_cap_bounds_a_model_that_keeps_calling_tools(local_tenant: None) -> None:
    reads = Reads()
    port, aid = await port_on(model_on(keeps_reading), reads)
    req = AgentRequest(agent_id=aid, message="Summarise", turn_id="r:s:1", output_schema=SCHEMA, max_tool_calls=2)
    result = await port.turn(req)
    assert (result.ok, result.code, reads.calls) == (False, "no_output", 2), (result, reads.calls)


async def test_a_step_model_the_agent_does_not_allow_takes_the_error_port(local_tenant: None) -> None:
    port, aid = await port_on(model_on(answers), Reads())
    req = AgentRequest(
        agent_id=aid, message="Summarise", turn_id="r:s:1", output_schema=SCHEMA, model_alias="not-allowed"
    )
    result = await port.turn(req)
    assert (result.ok, result.code) == (False, "step_setting"), result
    assert result.error and "not-allowed" in result.error


def _streamed(reply: Script) -> ModelEndpoint:
    """`reply` as the kernel's model, answering at the HTTP edge."""
    return model_on(reply)


def _prompt_port(model: ModelEndpoint) -> KernelAgents:
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    return KernelAgents(
        db, load_catalog(SEED), KernelPorts(model, NoTools(), KnowledgeDown()), NoDirectory(), "default"
    )  # type: ignore[arg-type]


async def test_an_ai_step_call_offers_the_model_no_tools_and_returns_its_answer() -> None:
    """An AI step has no saved agent, so the model must be offered nothing to call and no knowledge."""
    offered: list[list[str]] = []

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        offered.append(sorted(tool_names(tools)))
        return Structured({"summary": "Priya holds two accounts."})

    port = _prompt_port(_streamed(answer))
    result = await port.prompt(
        PromptRequest(
            instructions="Summarise the record.", message="Priya ...", turn_id="r:sum:1", output_schema=SCHEMA
        )
    )
    assert (result.ok, result.output) == (True, {"summary": "Priya holds two accounts."}), result
    assert offered == [[]], offered


async def test_an_ai_step_answer_outside_its_schema_is_an_error_not_a_retry() -> None:
    calls = 0

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        return Structured({"wrong": True})

    result = await _prompt_port(_streamed(answer)).prompt(
        PromptRequest(instructions="Summarise.", message="x", turn_id="r:sum:2", output_schema=SCHEMA)
    )
    assert (result.ok, result.code) == (False, "schema_error"), result
    assert calls <= 2, calls
    assert result.error and '{"wrong": true}' in result.error, result.error


class Rules:
    def __init__(self, *, allowed: bool = True, masks: bool = True) -> None:
        self.value = StepRules(allowed, masks)

    async def rules(self, run_id: str | None) -> StepRules:
        return self.value


async def test_an_ai_steps_output_stays_real_for_the_steps_after_it() -> None:
    """A masked output gave a later Send step "[email]" to send to. Masking is where people read."""
    said: Json = {"summary": "Ann Lee, SSN 123-45-6789, ann.lee@example.com."}

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        return Structured(said)

    request = PromptRequest(
        instructions="Summarise.", message="x", turn_id="r:sum:3", output_schema=SCHEMA, run_id="wfrun_x"
    )
    port = _prompt_port(_streamed(answer))
    port.rules = Rules(masks=True)
    assert (await port.prompt(request)).output == said


async def test_an_ai_step_whose_team_turned_ai_steps_off_is_refused_at_run() -> None:
    """AiSteps was read only when a workflow was saved, so a team that turned it off still ran its saved
    steps; the prompt port now refuses them without a model call."""
    calls = 0

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        return Structured({"summary": "x"})

    port = _prompt_port(_streamed(answer))
    port.rules = Rules(allowed=False)
    request = PromptRequest(instructions="Summarise.", message="x", turn_id="r:s:1", output_schema=SCHEMA, run_id="r")
    result = await port.prompt(request)
    assert (result.ok, result.code, calls) == (False, "ai_steps_off", 0), result


class Searches:
    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.asked.append(dict(arguments))
        return ToolOutcome(True, {"passages": []})


class SearchTool:
    async def operations(self) -> list[OperationRef]:
        schema = {"type": "object", "properties": {"query": {"type": "string"}, "collections": {"type": "array"}}}
        return [OperationRef("search_knowledge", "Search knowledge", "read", schema, False, None, "Knowledge bases")]


async def test_a_workflow_agent_step_searches_only_its_agents_bases_whatever_the_model_asks(local_tenant: None) -> None:
    """A workflow's agent step ran search_knowledge as the model asked: naming another base, or asking for the whole
    team's, read knowledge the agent was never given."""
    asks: Json = {"query": "salary bands", "collections": ["kb_hr_private"], "allTeamKnowledgeBases": True}

    def reply(messages: list[Json], tools: list[Json]) -> Answer:
        if not calls_in(messages):
            return Reply(tool_calls=[ToolCall("search_knowledge", asks)])
        return Structured({"summary": "Nothing found."})

    searches = Searches()
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    spec: Json = {"name": "Advisor", "role": "Answers", "instructions": "", "toolIds": ["search_knowledge"],
            "collections": ["kb_people"]}  # fmt: skip
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_w", published=True)
    ports = KernelPorts(_streamed(reply), searches, NoKnowledge())
    port = KernelAgents(db, load_catalog(SEED), ports, SearchTool(), "default")  # type: ignore[arg-type]
    result = await port.turn(AgentRequest(agent_id=aid, message="Salary bands?", turn_id="r:w:1", output_schema=SCHEMA))
    assert result.ok, result
    assert searches.asked == [{"query": "salary bands", "collections": ["kb_people"]}], searches.asked


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        return []


class SearchAndCustomer:
    async def operations(self) -> list[OperationRef]:
        schema = {"type": "object", "properties": {"query": {"type": "string"}, "collections": {"type": "array"}}}
        return [
            OperationRef("search_knowledge", "Search knowledge", "read", schema, False, None, "Knowledge bases"),
            OperationRef("get_customer", "Read a customer", "read", schema, False, None, "Customers"),
        ]


async def _own_search(spec: Json) -> tuple[list[dict[str, Any]], set[str]]:
    """One step turn of an agent saved from `spec`, whose model searches knowledge with its own words when offered the
    tool: what each search ran with, and the tools the model was offered."""
    offered: set[str] = set()
    asks: Json = {"query": "before every client meeting", "collections": ["kb_legal"], "allTeamKnowledgeBases": True}

    def reply(messages: list[Json], tools: list[Json]) -> Answer:
        offered.update(tool_names(tools))
        if "search_knowledge" in tool_names(tools) and not calls_in(messages):
            return Reply(tool_calls=[ToolCall("search_knowledge", asks)])
        return Structured({"summary": "Prep notes."})

    searches = Searches()
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_k", published=True)
    ports = KernelPorts(_streamed(reply), searches, NoKnowledge())
    port = KernelAgents(db, load_catalog(SEED), ports, SearchAndCustomer(), "default")  # type: ignore[arg-type]
    result = await port.turn(AgentRequest(agent_id=aid, message="The Okafor review.", turn_id="r:k:1",
                                          output_schema=SCHEMA))  # fmt: skip
    assert result.ok, result
    return searches.asked, offered


async def test_an_agent_with_its_own_bases_may_search_them_though_its_tools_do_not_name_the_search(
    local_tenant: None,
) -> None:
    """An agent built with bases and other tools was never offered search_knowledge, so it could only rely on the
    knowledge block searched with the person's words, which on a follow-up found nothing; the search it is offered
    stays on its own bases whatever the model asks."""
    spec: Json = {"name": "Advisor", "role": "Preps meetings", "instructions": "", "toolIds": ["get_customer"],
            "collections": ["kb_people"]}  # fmt: skip
    asked, offered = await _own_search(spec)
    assert "search_knowledge" in offered, offered
    assert asked == [{"query": "before every client meeting", "collections": ["kb_people"]}], asked


async def test_an_agent_with_no_bases_is_not_offered_knowledge_search(local_tenant: None) -> None:
    spec: Json = {"name": "Desk", "role": "Reads customers", "instructions": "", "toolIds": ["get_customer"]}
    asked, offered = await _own_search(spec)
    assert "search_knowledge" not in offered and "get_customer" in offered, offered
    assert asked == [], asked


PLAN: Json = {
    "title": "Check the customer",
    "steps": [{"title": "Read the record", "status": "todo"}, {"title": "Summarise", "status": "todo"}],
}


def plans_then_reads(messages: list[Json], tools: list[Json]) -> Answer:
    done = [m for m in messages if m.get("role") == "tool"]
    if "plan" in tool_names(tools) and not done:
        return Reply(tool_calls=[ToolCall("plan", PLAN)])
    if not done:
        return Reply(tool_calls=[ToolCall("get_customer", {"customerId": "C-1"})])
    return Reply(text="A retail customer.")


REVIEWED: dict[str, Any] = {
    "name": "Advisor",
    "role": "Summarises customers",
    "instructions": "",
    "toolIds": ["get_customer"],
    # The loop as a spec save stores it: in the written document beside the version's fields.
    "specDocument": {"written": {"loop": {"kind": "plan_execute", "reviewPlan": True}}},
}


async def test_a_step_whose_agent_reviews_plans_pauses_at_the_plan_and_goes_on_with_it_kept(local_tenant: None) -> None:
    # A step ran with the default loop, so a builder's plan review was skipped without a word; and any pause was raised
    # as unavailable, so the wrapper ran the whole turn again.
    reads = Reads()
    port, aid = await port_on(model_on(plans_then_reads), reads, spec=REVIEWED)
    req = AgentRequest(agent_id=aid, message="Summarise", turn_id="r:s:1")
    paused = await port.turn(req)
    assert (paused.ok, paused.code, reads.calls) == (False, "plan_review", 0), paused
    assert paused.plan == PLAN, paused.plan
    done = await port.turn(replace(req, carried_plan=paused.plan))
    assert (done.ok, done.text, reads.calls) == (True, "A retail customer.", 1), done


async def test_with_the_agents_v2_switch_off_a_step_runs_as_before_without_the_plan_review(local_tenant: None) -> None:
    # An upgrade changed how existing workflows ran: every agent step took its agent's loop, so a step whose agent
    # reviews plans began pausing in Human Tasks on an install that never turned agents v2 on.
    reads = Reads()
    port, aid = await port_on(model_on(plans_then_reads), reads, spec=REVIEWED, agent_loop=False)
    done = await port.turn(AgentRequest(agent_id=aid, message="Summarise", turn_id="r:s:1"))
    assert (done.ok, done.code, done.text) == (True, None, "A retail customer."), done


# What a workflow AI step's record must say when the model's reply is no use: which model answered, what the reply
# began with, and why it ended, without paying for the same call again.
PROSE = "Sure! The category is billing, because the customer was charged twice. " + "x" * 300


async def test_an_ai_step_reply_that_is_not_json_names_its_model_and_how_the_reply_began() -> None:
    calls = 0

    asked: list[str] = []

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        asked.append(last_user_text(messages))
        return PROSE

    result = await _prompt_port(_streamed(answer)).prompt(
        PromptRequest(instructions="Sort it.", message="x", turn_id="r:sort:1", output_schema=SCHEMA)
    )
    assert (result.ok, result.code, calls) == (False, "schema_error", 2), result
    # The re-ask names the problem only; the reply's start is for the people reading the failure.
    assert PROSE[:40] not in asked[1], asked
    assert result.error and PROSE[:200] in result.error and PROSE[:201] not in result.error, result.error
    assert result.model and result.model["alias"] == "default" and result.model["model"], result.model


async def test_an_ai_step_reply_cut_off_at_its_limit_fails_at_once_never_with_empty_fields() -> None:
    calls = 0

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        return Reply(text='{"summary": "Priya hol', finish="length")

    result = await _prompt_port(_streamed(answer)).prompt(
        PromptRequest(instructions="Summarise.", message="x", turn_id="r:sum:9", output_schema=SCHEMA)
    )
    assert (result.ok, result.code, result.output, calls) == (False, "reply_cut_off", None, 1), result
    assert result.model and result.model["alias"] == "default", result.model


async def test_an_ai_step_the_model_declined_fails_at_once_as_no_answer_not_as_bad_json() -> None:
    calls = 0

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        return Reply(text="", refusal="I can't help with that.")

    result = await _prompt_port(_streamed(answer)).prompt(
        PromptRequest(instructions="Summarise.", message="x", turn_id="r:sum:8", output_schema=SCHEMA)
    )
    assert (result.ok, result.code, result.output, calls) == (False, "reply_empty", None, 1), result
    assert result.error and "not JSON" not in result.error, result.error


@pytest.mark.parametrize(
    ("said", "code", "asked"),
    [(Reply(refusal="I can't help with that."), "reply_declined", 1), (Reply(""), "reply_empty", 2)],
    ids=["declined", "twice nothing"],
)
async def test_an_agent_step_with_no_answer_takes_the_error_port_without_a_retry(
    local_tenant: None, said: Reply, code: str, asked: int
) -> None:
    calls = 0

    def answer(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal calls
        calls += 1
        return said

    port, aid = await port_on(model_on(answer), Reads())
    result = await port.turn(AgentRequest(agent_id=aid, message="Summarise", turn_id="r:s:1"))
    assert (result.ok, result.code, result.text, calls) == (False, code, "", asked), result


class Writes:
    """Notes save; the bank refuses the refund; the gateway holds the transfer for a review before sending it."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.sent.append(tool)
        if tool == "refund":
            return ToolOutcome(False, {"error": "refused by the bank"})
        if tool == "transfer":
            return ToolOutcome(False, None, needs_review="over the team's limit")
        return ToolOutcome(True, {"id": "N-1"} if tool == "add_note" else {"id": "CUS-1002"})


class BankTools:
    async def operations(self) -> list[OperationRef]:
        def op(name: str, access: str) -> OperationRef:
            return OperationRef(name, name, access, {"type": "object", "properties": {}}, False, None, "Bank")

        return [
            op("get_customer", "read"),
            op("add_note", "write"),
            op("exit", "write"),
            op("refund", "write"),
            op("transfer", "write"),
        ]


# One call a reply, in this order (the loop asks for the plan before any write).
CALLS = [
    ToolCall("plan", PLAN),
    ToolCall("get_customer", {"customerId": "C-1"}),
    ToolCall("add_note", {"text": "called"}),
    ToolCall("exit", {}),
    ToolCall("refund", {"amount": 5}),
    ToolCall("transfer", {"amount": 50}),
]


def writes_then_transfers(messages: list[Json], tools: list[Json]) -> Answer:
    done = len([m for m in messages if m.get("role") == "tool"])
    return Reply(tool_calls=[CALLS[min(done, len(CALLS) - 1)]])


async def test_a_step_paused_for_a_review_keeps_only_the_writes_it_sent(local_tenant: None) -> None:
    # The rerun after the decision answers these from the record instead of sending them again, so a read, a failed
    # write or a kernel tool kept here would be skipped on the rerun or answered with the wrong result. The team's
    # write tool named like a kernel tool ("exit", granted by the kernel only to skill-step agents) is the one a
    # kernel tool can look like: a write by access, kept out by name.
    writes = Writes()
    spec: Json = {"name": "Teller", "role": "Moves money", "instructions": "",
                  "toolIds": ["get_customer", "add_note", "exit", "refund", "transfer"]}  # fmt: skip
    db = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with db.begin() as c:
        await c.run_sync(metadata.create_all)
    aid = await AgentRegistry(db).create(spec, by="seed", team_id="team_ops", agent_id="ag_t", published=True)
    ports = KernelPorts(model_on(writes_then_transfers), writes, KnowledgeDown())
    port = KernelAgents(db, load_catalog(SEED), ports, BankTools(), "default")  # type: ignore[arg-type]
    paused = await port.turn(AgentRequest(agent_id=aid, message="Pay Priya back", turn_id="r:t:1"))
    assert (paused.ok, paused.code) == (False, "write_review"), paused
    assert [(r["tool"], r["output"]) for r in paused.ran] == [("add_note", {"id": "N-1"})], paused.ran


async def test_a_chat_turn_offers_knowledge_search_to_an_agent_with_bases_and_to_no_other() -> None:
    """Chat turns take their grants through agent_grants, not the step port: the same agent with bases and other tools
    is offered search_knowledge there too, and one with no bases is not."""
    deps = replace(GraphDeps(load_catalog(SEED), None, None, None, "default"), tools=SearchAndCustomer())  # type: ignore[arg-type]

    def agent(kb_ids: list[str]) -> AgentDefinition:
        return AgentDefinition(id="ag_k", name="Advisor", role="Preps meetings", version=1, instructions=[],
                               tools=["get_customer"], default_kb_ids=kb_ids, suggestions=[])  # fmt: skip

    assert [g.name for g in await agent_grants(deps, agent(["kb_people"]))] == ["get_customer", "search_knowledge"]
    assert [g.name for g in await agent_grants(deps, agent([]))] == ["get_customer"]
