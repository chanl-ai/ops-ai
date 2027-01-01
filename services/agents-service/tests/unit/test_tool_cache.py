"""A chat reusing what it already read, by failure mode: a follow-up that reads the same record again, a stale read
after a save, in the same reply or a later one and however the save ended, a knowledge search answered from what an
earlier one found, another person or chat given someone's read,
a read kept past its expiry, the model told the raw result in place of the masked one it saw first, a reused read the
call log shows as a fresh one, a reply that ends on its first repeat or goes round in a circle, and a lookup that keeps
failing sent again and again."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names
from ops_agent_kernel.tool_cache import EARLIER, ToolCache
from ops_agent_kernel.types import AgentSettings, LoopSettings, PromptFragment, ToolGrant, TurnRequest, TurnResult
from ops_agents.activities.catalog import load_catalog
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.error_words import WordedTools
from ops_agents.api.read_caches import ChatReads
from ops_agents.api.run_person import RUN_PERSON, RunPerson
from ops_service_kit.http import Json
from tests.conftest import SEED, model_on, model_steps, returned

SETTINGS = replace(
    AgentSettings("ag_ops", 1, [PromptFragment("You help the sales team.")], "test-model"), max_tool_calls=5
)
ACCOUNT = {"accountId": "001A"}
READ = ToolGrant("get_account", "salesforce", "Read an account", "read", {"type": "object", "properties": {}})
SAVE = replace(
    ToolGrant("save_records", "salesforce", "Save records", "write", {"type": "object", "properties": {}}),
    requires_approval=False,
)
SEARCH = ToolGrant("search_knowledge", "kb", "Search knowledge", "read", {"type": "object", "properties": {}})


# A save whose answer was lost, as the gateway records it: it may have been made.
LOST = ToolOutcome(False, {"error": {"code": "CALL_LOST", "message": "it may have run"}})


class Tools:
    def __init__(self, for_model: Any = None, save: ToolOutcome | Exception | None = None) -> None:
        self.calls: list[str] = []
        self.for_model = for_model
        # How a save ends; None saves like any call.
        self.save = save

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append(tool)
        if tool == "save_records" and self.save is not None:
            if isinstance(self.save, Exception):
                raise self.save
            return self.save
        return ToolOutcome(True, {"name": "Acme Corp", "phone": "555-0100"}, for_model=self.for_model)


class OneChat:
    """The cache of one chat and person, as ChatReads gives it for every call of that chat."""

    def __init__(self, cache: ToolCache | None = None) -> None:
        self.cache = cache or ToolCache()

    async def current(self) -> ToolCache | None:
        return self.cache


def calling(*calls: tuple[str, dict[str, Any]], told: list[Any] | None = None) -> ModelEndpoint:
    """A model that makes `calls` one per step, then answers; what each call returned is added to `told`."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if told is not None:
            told.extend(returned(messages))
        n = model_steps(messages)
        if n < len(calls):
            return Reply(tool_calls=[ToolCall(calls[n][0], calls[n][1], id=f"c{n}")])
        return "Acme's phone is 555-0100."

    return model_on(script)


async def turn(
    model: ModelEndpoint, tools: Tools, chat: OneChat, ask: str = "What is Acme's phone?", *bases: str
) -> TurnResult:
    # Single-step: these turns are about what a read keeps, so a save runs without a plan step before it.
    req = TurnRequest(
        "t", "r", SETTINGS, [READ, SAVE, SEARCH], user_turn=ask, kb_ids=[*bases], loop=LoopSettings("single")
    )
    ports = KernelPorts(model=model, tools=WordedTools(tools), knowledge=Empty(), tool_caches=chat)
    events = [e async for e in run_turn(req, ports)]
    assert isinstance(events[-1], TurnFinished)
    return events[-1].result


class Empty:
    async def search(self, query: str, kb_ids: list[str]) -> list[Any]:
        return []


async def test_a_follow_up_that_makes_the_same_read_does_not_reach_the_app_and_says_it_is_from_earlier() -> None:
    tools, chat, told = Tools(), OneChat(), list[Any]()
    await turn(calling(("get_account", ACCOUNT)), tools, chat)
    result = await turn(calling(("get_account", ACCOUNT), told=told), tools, chat, "And its owner?")
    assert tools.calls == ["get_account"], tools.calls
    assert told and told[0]["note"] == EARLIER, told
    assert [r.cached for r in result.tool_calls] == [True], result.tool_calls


async def test_a_follow_up_that_makes_the_same_knowledge_search_searches_again() -> None:
    tools, chat = Tools(), OneChat()
    search = ("search_knowledge", {"query": "wire limits"})
    await turn(calling(search), tools, chat, "What is the wire limit?", "kb_policies")
    result = await turn(calling(search), tools, chat, "And since when?", "kb_policies")
    assert tools.calls == ["search_knowledge"] * 2, tools.calls
    assert [r.cached for r in result.tool_calls] == [False], result.tool_calls


async def test_a_save_to_the_app_makes_the_next_read_read_again() -> None:
    tools, chat = Tools(), OneChat()
    await turn(calling(("get_account", ACCOUNT)), tools, chat)
    await turn(calling(("save_records", {"records": [{"Id": "001A", "Phone": "555-0199"}]})), tools, chat, "Save it")
    result = await turn(calling(("get_account", ACCOUNT)), tools, chat, "What is the phone now?")
    assert tools.calls == ["get_account", "save_records", "get_account"], tools.calls
    assert [r.cached for r in result.tool_calls] == [False]


@pytest.mark.parametrize("save", [None, LOST, RuntimeError("broke off")], ids=["saved", "answer-lost", "broke-off"])
async def test_a_read_made_again_after_a_save_reads_again(save: ToolOutcome | Exception | None) -> None:
    """The model checks the app after a save, so the check must reach the app and not the copy from before it. A save
    that broke off ends its reply, so the check is the next reply's."""
    tools, chat = Tools(save=save), OneChat()
    check: list[tuple[str, dict[str, Any]]] = [
        ("get_account", ACCOUNT),
        ("save_records", {"records": []}),
        ("get_account", ACCOUNT),
    ]
    result = await turn(calling(*check), tools, chat)
    if isinstance(save, Exception):
        assert result.status == "failed" and tools.calls == ["get_account", "save_records"], result
        result = await turn(calling(("get_account", ACCOUNT)), tools, chat, "Did it save?")
    assert tools.calls == ["get_account", "save_records", "get_account"], tools.calls
    assert result.tool_calls[-1].output == {"name": "Acme Corp", "phone": "555-0100"}, result.tool_calls[-1]


Call = tuple[str, dict[str, Any]]
ACME: Call = ("get_account", ACCOUNT)
ZENITH: Call = ("get_account", {"accountId": "001Z"})
SAVED: Call = ("save_records", {"records": []})
BUSY = ToolOutcome(False, {"error": {"code": "CALL_UNANSWERED", "status": 503}})
TOO_SLOW = ToolOutcome(False, {"error": {"code": "UPSTREAM_ERROR", "status": 408, "side": "upstream"}})
NO_SUCH = ToolOutcome(False, {"error": {"code": "UPSTREAM_ERROR", "status": 404, "side": "upstream"}})
SIGNED_OUT = ToolOutcome(False, {"error": {"code": "NOT_SIGNED_IN", "status": 401}})


class Ending(Tools):
    """Each call that reaches the app ends as the next of `ends`, then well."""

    def __init__(self, ends: list[ToolOutcome]) -> None:
        super().__init__()
        self.ends = ends
        self.reached: list[Call] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.reached.append((tool, arguments))
        if self.ends:
            return self.ends.pop(0)
        return await super().execute(tool, arguments, key=key, approval_token=approval_token)


@pytest.mark.parametrize(
    ("asks", "ends", "reached", "asked"),
    [
        pytest.param([ACME, ACME, ACME, ZENITH], [], [ACME], 3, id="the third closes the tools"),
        pytest.param([SAVED, SAVED, ACME], [], [SAVED, ACME], 3, id="a change is sent once"),
        pytest.param([SAVED, SAVED, ACME], [BUSY], [SAVED, ACME], 3, id="a change with no answer is sent once"),
        pytest.param([*[ACME] * 4, ZENITH], [BUSY] * 5, [ACME] * 3, 4, id="a read that keeps failing ends"),
        pytest.param([ACME, ACME, ACME, ZENITH], [SIGNED_OUT] * 4, [ACME], 3, id="a missing sign-in is final"),
        pytest.param([ACME, ACME, ACME, ZENITH], [NO_SUCH] * 4, [ACME], 3, id="an app that says no is final"),
        pytest.param([ACME, ACME, ZENITH], [TOO_SLOW], [ACME, ACME, ZENITH], 3, id="an app too slow is not"),
        pytest.param([[ACME, ACME], ZENITH], [BUSY], [ACME, ZENITH], 3, id="one step sends a failed read once"),
    ],
)
async def test_the_same_call_may_be_made_twice_and_the_third_closes_the_tools(
    asks: list[Call | list[Call]], ends: list[ToolOutcome], reached: list[Call], asked: int
) -> None:
    """The model makes the calls of `asks`, one or a list per step, for as long as it is offered the tool, then
    answers. It never reads a failure's code, also not from a call answered from an earlier one."""
    steps = [a if isinstance(a, list) else [a] for a in asks]
    told: list[Any] = []

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        n = model_steps(messages)
        told.extend(returned(messages))
        if n < len(steps) and steps[n][0][0] in tool_names(tools):
            return Reply(tool_calls=[ToolCall(*c, id=f"c{n}_{i}") for i, c in enumerate(steps[n])])
        return "Both accounts are read."

    app = Ending(list(ends))
    settings = replace(SETTINGS, max_tool_calls=None, tool_rules=True)
    req = TurnRequest("t", "r", settings, [READ, SAVE], user_turn="Compare both", loop=LoopSettings("single"))
    ports = KernelPorts(model=model_on(script), tools=WordedTools(app), knowledge=Empty())
    last = [e async for e in run_turn(req, ports)][-1]
    assert isinstance(last, TurnFinished)
    assert app.reached == reached, app.reached
    assert (len(last.result.tool_calls), last.result.stop_reason) == (asked, "final"), last.result
    assert '"code"' not in json.dumps(told), told


async def test_a_reused_read_tells_the_model_what_it_was_told_first_not_the_raw_result() -> None:
    masked = {"name": "Acme Corp", "phone": "[phone]"}
    tools, chat, told = Tools(for_model=masked), OneChat(), list[Any]()
    await turn(calling(("get_account", ACCOUNT)), tools, chat)
    await turn(calling(("get_account", ACCOUNT), told=told), tools, chat, "And its owner?")
    assert told[0]["result"] == masked, told


async def test_a_read_older_than_the_expiry_is_read_again() -> None:
    now = [0.0]
    tools, chat = Tools(), OneChat(ToolCache(keep_s=300, clock=lambda: now[0]))
    await turn(calling(("get_account", ACCOUNT)), tools, chat)
    now[0] = 301
    await turn(calling(("get_account", ACCOUNT)), tools, chat, "And its owner?")
    assert tools.calls == ["get_account", "get_account"], tools.calls


async def test_another_person_or_another_chat_never_gets_a_read_and_a_run_with_no_chat_person_keeps_none() -> None:
    reads = ChatReads()

    async def cache_of(person: RunPerson | None) -> ToolCache | None:
        token = RUN_PERSON.set(person)
        try:
            return await reads.current()
        finally:
            RUN_PERSON.reset(token)

    james = await cache_of(RunPerson("james@example.com", "th_1"))
    assert james is not None
    james.put("salesforce", "get_account", "h", {"name": "Acme Corp"})
    assert (await cache_of(RunPerson("james@example.com", "th_1"))) is james
    farah = await cache_of(RunPerson("farah@example.com", "th_1"))
    other_chat = await cache_of(RunPerson("james@example.com", "th_2"))
    assert farah is not None and farah.get("salesforce", "get_account", "h") is None
    assert other_chat is not None and other_chat.get("salesforce", "get_account", "h") is None
    assert await cache_of(None) is None, "a workflow run reads every time"
    assert await cache_of(RunPerson(None, "th_1")) is None, "a chat whose person is not known keeps nothing"


def test_the_call_log_says_a_reused_read_came_from_earlier_in_the_chat() -> None:
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    call: dict[str, Any] = {"id": "c1", "tool": "get_account", "server": "salesforce", "input": ACCOUNT, "status": "ok"}
    builder.apply("tool_call", {**call, "output": {"name": "Acme Corp"}, "cached": True})
    builder.apply("tool_call", {**call, "id": "c2", "output": {"name": "Acme Corp"}})
    labels = [c.label or "" for c in builder.message.tool_calls or []]
    assert labels[0].endswith("from earlier in this chat") and not labels[1].endswith("from earlier in this chat")
