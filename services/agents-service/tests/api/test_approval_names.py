"""A decision names the approval it is for (`approvalId`, the paused step), through the real routes, by failure mode:

- a decision naming a step that was decided is refused, and a repeat of the same decision still answers 200;
- a decision that names no step decides the one that waits;
- a step that declares no inputs takes none;
- a bulk decision skips the row whose step has changed and decides the others;
- a helper that stops a second time is decided under the step it waits on now;
- a late decision, overtaken between its read and its write, is answered as already decided;
- the approval route and the card's own route take the name too;
- "Allow for this chat" is kept when the approval it came with is a repeat;
- a process that stops between a decision and its step leaves the step to be run, once, by the recovery;
- a resume that fails or is cancelled before its run starts leaves the thread free for the next one.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, cast

import pytest
from httpx import AsyncClient

from ops_agent_kernel import types
from ops_agents.api import hitl_facade, sweeper
from ops_agents.api.deps import Runtime
from ops_agents.api.runs import config, pending, resolve
from ops_agents.graphs import agent_wrapper
from ops_agents.store.reviews import ReviewStore
from ops_agents.store.tenancy import tenant_scope
from tests import conftest
from tests.api.test_action_roles import ADMIN, REVIEWER, VIEWER
from tests.api.test_ask_first_chat import (
    _ask,  # pyright: ignore[reportPrivateUsage]
    _calls,  # pyright: ignore[reportPrivateUsage]
    _parts,  # pyright: ignore[reportPrivateUsage]
    chat,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)
from tests.api.test_write_approval_policy import person

JAMES = person("usr_james", ["team_ops"], role="approver")
HOLD = "Place a 24-hour hold on wire W-88213"


def _twice(monkeypatch: pytest.MonkeyPatch, tool: str, changed: str) -> None:
    """The scripted model makes its write through `tool` a second time, with another `changed` input, once the first
    has its result, so the same turn stops twice."""
    once = conftest.scripted
    first: dict[str, Any] = {}
    again_sent: list[bool] = []

    def scripted(messages: list[Any], tools: list[Any]) -> Any:
        if tool in conftest.tool_names(tools):
            last = messages[-1]
            if first and not again_sent and last.get("role") == "tool" and "reference" in str(last.get("content")):
                again_sent.append(True)
                # Other inputs, so it is a new write and not the one already approved.
                again = {k: f"{v} (again)" if k == changed else v for k, v in first["args"].items()}
                return conftest.Reply(tool_calls=[conftest.ToolCall(tool, again)])
        answer = once(messages, tools)
        for call in cast("list[conftest.ToolCall]", getattr(answer, "tool_calls", None) or []):
            if call.name == tool:
                first.setdefault("args", call.arguments)
        return answer

    monkeypatch.setattr(conftest, "scripted", scripted)


async def _states(client: AsyncClient, who: dict[str, str], thread: str) -> list[str]:
    return [str(w["state"]) for w in await _parts(client, who, thread, "widgets") if w["kind"] == "approval"]


async def _named(client: AsyncClient, who: dict[str, str], thread: str) -> str:
    found = await client.get(f"/reviews/{thread}", headers=who)
    assert found.status_code == 200, found.text
    return str(found.json()["data"].get("approvalId"))


async def _decide(client: AsyncClient, who: dict[str, str], thread: str, name: str | None, **body: Any) -> Any:
    sent = {"decision": "approved", **({"approvalId": name} if name else {}), **body}
    return await client.post(f"/reviews/{thread}/decision", json=sent, headers=who)


async def test_a_decision_naming_a_decided_step_is_refused(chat: AsyncClient) -> None:  # noqa: F811
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    first = str(card["approvalId"])
    assert first == await _named(chat, JAMES, thread)
    assert (await _decide(chat, JAMES, thread, first)).status_code == 200
    _, second, _ = await _ask(chat, JAMES, thread)
    assert second is not None and second["approvalId"] != first, (first, second)

    other = await _decide(chat, JAMES, thread, first, decision="rejected")
    assert other.status_code == 409, other.text
    repeat = await _decide(chat, JAMES, thread, first)
    assert repeat.status_code == 200, repeat.text
    assert await _states(chat, JAMES, thread) == ["approved", "pending"]
    unknown = await _decide(chat, JAMES, thread, "0" * 32)
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (409, "approval_changed"), unknown.text
    # 409 comes before 403: someone who may not answer this card hears that it changed, not who may answer.
    nadia = person("usr_nadia", ["team_ops"], role="approver")
    assert (await _decide(chat, nadia, thread, "0" * 32)).status_code == 409

    thread, card, _ = await _ask(chat, JAMES)  # A caller that names no step.
    assert card is not None
    assert (await _decide(chat, JAMES, thread, None)).status_code == 200
    _, second, _ = await _ask(chat, JAMES, thread)
    assert second is not None
    sent = await _decide(chat, JAMES, thread, None, decision="rejected")
    assert sent.status_code == 200, sent.text
    assert await _states(chat, JAMES, thread) == ["approved", "rejected"]


async def test_inputs_on_a_step_that_declares_none_are_refused(chat: AsyncClient) -> None:  # noqa: F811
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    for extra in ({"inputs": {"day": "Thursday"}}, {"amount": 5.0}):
        sent = await _decide(chat, JAMES, thread, None, **extra)
        assert sent.status_code == 422, f"{extra}: {sent.status_code} {sent.text}"
    assert await _states(chat, JAMES, thread) == ["pending"]
    assert "success" not in await _calls(chat, JAMES, thread)


async def test_a_bulk_decision_skips_a_row_whose_step_has_changed(chat: AsyncClient) -> None:  # noqa: F811
    moved, card, _ = await _ask(chat, JAMES)
    still, other, _ = await _ask(chat, JAMES)
    assert card is not None and other is not None
    seen = {moved: card["approvalId"], still: other["approvalId"]}
    assert (await _decide(chat, JAMES, moved, str(seen[moved]))).status_code == 200
    _, second, _ = await _ask(chat, JAMES, moved)
    assert second is not None
    body = {"ids": [moved, still], "decision": "approved", "approvalIds": seen}
    sent = await chat.post("/reviews/bulk-decision", json=body, headers=JAMES)
    assert sent.status_code == 200, sent.text
    out = sent.json()["data"]
    assert out["updated"] == [still], out
    assert out["skipped"] == [{"id": moved, "reason": "This approval was already decided."}], out
    assert await _states(chat, JAMES, moved) == ["approved", "pending"], out
    assert await _states(chat, JAMES, still) == ["approved"], out


@pytest.mark.parametrize("overtaken", ["record", "resume"])
async def test_a_late_decision_is_answered_as_already_decided(
    chat: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    overtaken: str,
) -> None:
    """The first call is held after its read, before it records the decision or takes the thread for the resume; a
    second call decides the same step meanwhile and the turn stops again."""
    _twice(monkeypatch, "request_document", "reason")
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    name = str(card["approvalId"])
    held, go = asyncio.Event(), asyncio.Event()
    calls: list[None] = []

    async def hold() -> None:
        calls.append(None)
        if len(calls) == 1:
            held.set()
            await go.wait()

    if overtaken == "record":
        record = ReviewStore.record_decision

        async def recording(self: Any, *args: Any, **kwargs: Any) -> bool:
            await hold()
            return await record(self, *args, **kwargs)

        monkeypatch.setattr(ReviewStore, "record_decision", recording)
    else:
        resume = hitl_facade._resume  # pyright: ignore[reportPrivateUsage]

        async def resuming(*args: Any) -> None:
            await hold()
            await resume(*args)

        monkeypatch.setattr(hitl_facade, "_resume", resuming)

    slow = asyncio.create_task(_decide(chat, JAMES, thread, name))
    await asyncio.wait_for(held.wait(), 30)
    fast = await _decide(chat, JAMES, thread, name)
    assert fast.status_code == 200, fast.text
    second = await _named(chat, JAMES, thread)
    assert second != name, "the turn stopped again"
    go.set()
    late = await asyncio.wait_for(slow, 30)

    assert late.status_code == (409 if overtaken == "record" else 200), late.text
    assert await _named(chat, JAMES, thread) == second
    assert (await _calls(chat, JAMES, thread))[-1] == "waiting", "the second write waits for its own approval"


async def test_a_helper_that_stops_again_is_decided_under_the_step_it_waits_on_now(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _twice(monkeypatch, "place_wire_hold", "reason")

    class SecondStop(types.Interrupt):
        """The second stop asks in other words, as a stop on another tool would."""

        def __init__(self, **kw: Any) -> None:
            if "(again)" in str(kw["pending_call"].input):
                kw["needed"] = "Approval to run freeze_account"
            super().__init__(**kw)

    monkeypatch.setattr("ops_agent_kernel.kernel.Interrupt", SecondStop)
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = str((await start(c, VIEWER))["id"])
    await say(c, thread, ask("ag_fraud", HOLD), VIEWER)

    async def waits(on: str) -> list[dict[str, Any]]:
        _, graph = await resolve(rt, on)
        return pending(await graph.aget_state(config(on)))

    helper = str(cast(dict[str, Any], (await waits(thread))[0]["payload"])["nested"]["threadId"])
    up = await c.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=REVIEWER)
    token = up.json()["data"]["token"]
    first = await _named(c, REVIEWER, thread)
    assert first == str((await waits(helper))[0]["id"])
    # The card is read with no model set up.
    graphs, error = rt.graphs, rt.model_error
    rt.graphs, rt.model_error = {}, "No model is configured."
    read = await c.get(f"/chat/threads/{thread}", headers=VIEWER)
    assert read.status_code == 200, read.text
    messages = cast(list[dict[str, Any]], read.json()["data"]["messages"])
    drawn = [w for m in messages for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    assert [w["approvalId"] for w in drawn if w["kind"] == "approval"] == [first], drawn
    rt.graphs, rt.model_error = graphs, error
    # The approval route counts the helper's step on the helper.
    counted: list[str] = []
    approve = ReviewStore.approve

    async def recording(self: Any, thread_id: str, *args: Any, **kwargs: Any) -> list[str] | None:
        counted.append(thread_id)
        return await approve(self, thread_id, *args, **kwargs)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(ReviewStore, "approve", recording)
        body = {"approvalId": first, "stepUpToken": token}
        sent = await c.post(f"/v1/threads/{thread}/approvals", json=body, headers=REVIEWER)
    assert sent.status_code == 200, sent.text
    assert counted == [helper] and len(sent.json()["data"]["approvers"]) == 1, (counted, sent.text)
    ran = await _decide(c, REVIEWER, thread, first, stepUpToken=token)
    assert ran.status_code == 200, ran.text
    second = str((await waits(helper))[0]["id"])
    assert second != first, "the helper stopped again"

    assert await _named(c, REVIEWER, thread) == second
    cards = [w for w in await _parts(c, VIEWER, thread, "widgets") if w["kind"] == "approval"]
    assert [w["approvalId"] for w in cards if w["state"] == "pending"] == [second], cards
    # The card says what the step it names would do.
    sentence = "Approval to run agent__ag_fraud: Wire Fraud Sentinel: Approval to run freeze_account"
    assert [(w["action"], w["summary"]) for w in cards if w["state"] == "pending"] == [(sentence, sentence)], cards
    old = await _decide(c, REVIEWER, thread, first, stepUpToken=token)
    assert old.status_code == 200 and str((await waits(helper))[0]["id"]) == second, old.text
    now = await _decide(c, REVIEWER, thread, second, stepUpToken=token)
    assert now.status_code == 200, now.text
    assert not await waits(helper) and not await waits(thread)
    decided = [w for w in await _parts(c, VIEWER, thread, "widgets") if w["approvalId"] == second]
    assert [w["action"] for w in decided] == [sentence], decided


async def test_the_approval_and_card_routes_take_the_step_the_caller_holds(chat: AsyncClient) -> None:  # noqa: F811
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    url = f"/v1/threads/{thread}/approvals"
    stale = await chat.post(url, json={"approvalId": "0" * 32}, headers=JAMES)
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "approval_changed", stale.text
    named = await chat.post(url, json={"approvalId": card["approvalId"]}, headers=JAMES)
    assert named.status_code == 200, named.text

    thread, card, _ = await _ask(chat, JAMES)  # The card's own route.
    assert card is not None
    first = str(card["approvalId"])
    assert (await _decide(chat, JAMES, thread, first)).status_code == 200
    _, second, message = await _ask(chat, JAMES, thread)
    assert second is not None
    url = f"/chat/threads/{thread}/messages/{message}/widgets/{second['id']}/actions"
    unknown = await chat.post(url, json={"type": "approve", "approvalId": "0" * 32}, headers=JAMES)
    assert unknown.status_code == 409, unknown.text
    assert unknown.json()["error"]["code"] == "approval_changed", unknown.text
    repeat = await chat.post(url, json={"type": "approve", "approvalId": first}, headers=JAMES)
    assert repeat.status_code == 200, repeat.text
    assert await _states(chat, JAMES, thread) == ["approved", "pending"]


async def test_allow_for_this_chat_is_kept_on_a_repeated_approval(chat: AsyncClient) -> None:  # noqa: F811
    """The agent's side of the choice: no tools service runs here to judge the second write."""
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    first = str(card["approvalId"])
    assert (await _decide(chat, JAMES, thread, first)).status_code == 200
    repeat = await _decide(chat, JAMES, thread, first, forChat=True)
    assert repeat.status_code == 200, repeat.text
    _, again, _ = await _ask(chat, JAMES, thread)
    assert again is None, again
    assert (await _calls(chat, JAMES, thread)).count("success") == 2


@pytest.mark.parametrize(("decision", "ran"), [("approved", "sent to C-1042"), ("rejected", "rejected this action")])
async def test_a_process_that_stops_before_the_decided_step_leaves_it_to_run_once(
    chat: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    decision: str,
    ran: str,
) -> None:
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    name = str(card["approvalId"])
    rt = cast(Runtime, cast(Any, chat)._transport.app.state.runtime)
    _, graph = await resolve(rt, thread)
    saver = cast("type[Any]", type(graph.checkpointer))

    class Stopped(BaseException):
        pass

    with monkeypatch.context() as m:
        ask: Any = vars(agent_wrapper)["interrupt"]
        saved: Any = saver.aput_writes
        stopped: list[bool] = []

        def stops(value: Any) -> Any:
            ask(value)
            stopped.append(True)
            raise Stopped

        async def writes(self: Any, *args: Any, **kwargs: Any) -> None:
            if not stopped:  # A stopped process saves nothing more.
                await saved(self, *args, **kwargs)

        m.setattr(agent_wrapper, "interrupt", stops)
        m.setattr(saver, "aput_writes", writes)
        with pytest.raises(BaseException):  # noqa: B017 - however the stop surfaces through the app
            await _decide(chat, JAMES, thread, name, decision=decision)
        assert stopped

    with tenant_scope("local"):
        assert await sweeper.recover(rt, thread, "run_stopped")

    async def results() -> list[str]:
        values = cast("dict[str, Any]", (await graph.aget_state(config(thread))).values)
        done = cast("list[dict[str, Any]]", values.get("tool_results") or [])
        return [str(r["output"]) for r in done if r["tool"] == "request_document"]

    first = await results()
    assert len(first) == 1 and ran in first[0], first
    assert set(await _states(chat, JAMES, thread)) == {decision}
    again = await _decide(chat, JAMES, thread, name, decision=decision)
    assert again.status_code == 200, again.text
    assert await results() == first


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_a_resume_that_ends_before_its_run_frees_the_thread(
    chat: AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    thread, card, _ = await _ask(chat, JAMES)
    assert card is not None
    rt = cast(Runtime, cast(Any, chat)._transport.app.state.runtime)

    failed: list[None] = []

    async def fails(*_: Any, **__: Any) -> None:
        failed.append(None)
        raise error

    with monkeypatch.context() as m:
        m.setattr(ReviewStore, "update_decision", fails)
        # An error is answered and a cancel is raised: either way the thread is read after.
        with suppress(asyncio.CancelledError):
            await _decide(chat, JAMES, thread, str(card["approvalId"]))
    assert failed
    assert rt.leases is not None
    with tenant_scope("local"):
        assert await rt.leases.held(thread) is None
    again = await _decide(chat, JAMES, thread, str(card["approvalId"]))
    assert again.status_code == 200, again.text
    assert await _states(chat, JAMES, thread) == ["approved"]
