"""Chat on agents-service's documented thread routes: a conversation is a thread started with `chat`, a turn is a
`message` on POST /v1/threads/{id}/runs/stream, and an approval card is decided as the task it holds
(POST /reviews/{id}/decision). Every call is the generated layer's operation of the same name, sent through the
same transport.

A reply streams as `chat.<type>` envelopes; each frame yielded here is the envelope's `data`, a JSON object with a
`type` (`start` naming its `runId`, `status`, `text`, `replace`, `tool_end`, `widget`, `error`, `done` with the stored
message), plus the envelope's `seq`: `resume` picks a dropped reply up after it. A tool call refused with
`CONNECTION_NOT_LINKED` is the Connect card the screen shows, and one refused with `APP_OFF_FOR_TEAM` the card that
asks an admin to turn the app on, and one refused with `ACCOUNT_CHOICE_NEEDED` the card that asks which account;
`connect_card` reads all three."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Iterator
from typing import Any, cast

from ._generated.agents.models import RunTrace
from ._generated.agents.operations import OPERATIONS as GENERATED
from ._transport import PAGE_MAX, Operation, iter_rows, iter_rows_async, page_items

SERVICE = "agents"
LINKED = "CONNECTION_NOT_LINKED"
# An app the team has off: the same card, whose action asks a team admin to turn it on.
APP_OFF = "APP_OFF_FOR_TEAM"
# Two of the person's accounts fit and none is their default: the card asks which.
CHOICE = "ACCOUNT_CHOICE_NEEDED"
REASONS = {APP_OFF: "app_off", CHOICE: "account_choice"}
ACTIONS = ("approve", "reject")

# Each chat verb and the documented operation it sends.
OPERATIONS: dict[str, Operation] = {
    name: GENERATED[op]
    for name, op in {
        "agents": "agents_chat_options",
        "default_agent": "agents_get_default",
        "threads": "threads_list",
        "create": "threads_create",
        "get": "threads_get",
        "update": "threads_update",
        "delete": "threads_delete",
        "send": "threads_stream_run",
        "reattach": "threads_reattach",
        "feedback": "threads_messages_update",
        "decide": "tasks_decide",
        "stop": "threads_cancel_run",
        "connectors": "threads_connectors_list",
        "set_connectors": "threads_connectors_update",
        "trace": "threads_run_trace",
    }.items()
}


def thread_body(
    agent: str | None = None, *, kb_ids: list[str] | None = None, test: bool = False, title: str | None = None
) -> dict[str, Any]:
    """New chat's body: no agent starts on the team's default; `test` is an agent page's Test panel, which runs the
    agent's newest version, published or not. A `title` given here is kept; without one the first message names it."""
    body: dict[str, Any] = {"kbIds": list(kb_ids or [])}
    if title:
        body["title"] = title
    if agent:
        body["agentId"] = agent
    if test:
        body["test"] = True
    return body


def send_body(
    text: str, *, skill: str | None = None, part: str | None = None, inputs: dict[str, str] | None = None
) -> dict[str, Any]:
    """A message, with the skill (and one of its parts) picked for this reply and its inputs, as the / menu sends it."""
    pick = {"skillId": skill, **({"part": part} if part else {}), **({"inputs": inputs} if inputs else {})}
    return {"content": text, **({"skill": pick} if skill else {})}


def action_body(
    action: str, *, reason: str | None = None, for_chat: bool = False, step_up: str | None = None
) -> dict[str, Any]:
    """An approval card's button as its task's decision: approve (`for_chat` is "Allow for this chat"), or reject
    with a reason."""
    if action == "approve":
        return {"decision": "approved", **({"forChat": True} if for_chat else {}), **_step_up(step_up)}
    if action == "reject":
        if not reason:
            raise ValueError("a reject needs a reason, as the card asks for one")
        return {"decision": "rejected", "reason": reason}
    raise ValueError(f"a card's action is one of {', '.join(ACTIONS)}, not {action}")


def _step_up(token: str | None) -> dict[str, Any]:
    return {"stepUpToken": token} if token else {}


def budget_body(action: str, *, max_calls: int | None = None, max_cost: float | None = None) -> dict[str, Any]:
    """The turn that answers a spent budget: `continue` (the conversation's owner) adds one more allotment; `raise`
    (who holds chat.manage in its team) sets new caps for this conversation."""
    if action not in ("continue", "raise"):
        raise ValueError(f"a spent budget is continued or raised, not {action}")
    caps = {k: v for k, v in (("maxCalls", max_calls), ("maxCost", max_cost)) if v is not None}
    if action == "raise" and not caps:
        raise ValueError("a raise names a new call or cost cap")
    return {"resume": {"decision": "approved", **({"budget": caps} if action == "raise" else {})}}


def connect_card(call: dict[str, Any]) -> dict[str, Any] | None:
    """The card a failed tool call shows: the app to connect, why, and the sign-in link; with reason app_off, the app
    the team has off; with reason account_choice, the accounts to choose from."""
    out = call.get("output")
    error = out.get("error") if isinstance(out, dict) else None
    if isinstance(error, dict) and isinstance(error.get("error"), dict):
        error = error["error"]
    if call.get("status") != "failed" or not isinstance(error, dict) or error.get("code") not in (LINKED, *REASONS):
        return None
    reason = {"reason": REASONS[str(error["code"])]} if error.get("code") in REASONS else {}
    return {**(error.get("details") or {}), **reason, "message": error.get("message", "")}


def _frame(e: Any) -> dict[str, Any] | None:
    """One envelope's frame with its seq, or None for a ping or a frame of another kind."""
    env = cast(dict[str, Any], e).get("data") if isinstance(e, dict) else None
    if not isinstance(env, dict):
        return None
    env = cast(dict[str, Any], env)
    data = env.get("data")
    if not isinstance(data, dict):
        return None
    return {**cast(dict[str, Any], data), "seq": env.get("seq")}


def _frames(events: Iterable[Any]) -> Iterator[dict[str, Any]]:
    for e in events:
        if (frame := _frame(e)) is not None:
            yield frame


def _thread(made: Any) -> str:
    return str(cast(dict[str, Any], made).get("id") or cast(dict[str, Any], made).get("threadId"))


def _card(thread: dict[str, Any], widget: str) -> dict[str, Any]:
    messages = cast(list[dict[str, Any]], thread.get("messages") or [])
    widgets = [w for m in messages for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    for w in widgets:
        if w.get("id") == widget:
            return w
    return {}


def _named(thread: dict[str, Any], widget: str, action: dict[str, Any]) -> dict[str, Any]:
    """`action` with the step it is for: the one it names, else the one the card `widget` stands for. A card that
    is gone names itself, which no step is called, and the service refuses it; a service that gives cards no name is
    sent none."""
    if action.get("approvalId"):
        return action
    card = _card(thread, widget)
    name = card.get("approvalId") if card else widget
    return {**action, "approvalId": name} if name else action


def _listed(query: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A conversation list's query: the chat list's rows unless the caller asks otherwise."""
    return {"conversation": True, **more, **query}


class Chat:
    def __init__(self, raw: Any) -> None:
        self._t = raw.agents._t

    def _call(self, name: str, path: dict[str, Any] | None = None, body: Any = None, **query: Any) -> Any:
        return self._t.call(SERVICE, OPERATIONS[name], path or {}, query, {}, body)

    def _page(self, **query: Any) -> Any:
        return self._call("threads", None, None, **query)

    def agents(self) -> list[dict[str, Any]]:
        """The agents New chat offers this person (the first page; `search` narrows it)."""
        return page_items(self._call("agents"))[0]

    def default_agent(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._call("default_agent"))

    def threads(self, **query: Any) -> list[dict[str, Any]]:
        """One page of the person's conversations, newest first (page, pageSize, search; test=True lists the agent
        Test panel's threads, which the chat list leaves out)."""
        return page_items(self._call("threads", None, None, **_listed(query)))[0]

    def every_thread(self, **query: Any) -> list[dict[str, Any]]:
        """Every conversation `threads` would list, page after page (50 rows a page)."""
        return list(
            iter_rows(
                self._page,
                **_listed(query, pageSize=PAGE_MAX),
            )
        )

    def start(
        self, agent: str | None = None, *, kb_ids: list[str] | None = None, test: bool = False, title: str | None = None
    ) -> dict[str, Any]:
        made = self._call("create", body={"chat": thread_body(agent, kb_ids=kb_ids, test=test, title=title)})
        return self.get(_thread(made))

    def get(self, thread: str) -> dict[str, Any]:
        """The conversation as the chat reads it: its messages, each with its tool calls and widgets."""
        return cast(dict[str, Any], self._call("get", {"thread_id": thread}))

    def rename(self, thread: str, title: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._call("update", {"thread_id": thread}, {"title": title}))

    def say(
        self,
        thread: str,
        text: str,
        *,
        skill: str | None = None,
        part: str | None = None,
        inputs: dict[str, str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Sends a message and yields the reply's frames as they stream. `skill` (a published skill's id), `part` and
        `inputs` pick a skill for this reply only."""
        body = {"message": send_body(text, skill=skill, part=part, inputs=inputs)}
        return _frames(self._call("send", {"thread_id": thread}, body))

    def resume(self, thread: str, run: str, *, after: int = 0) -> Iterator[dict[str, Any]]:
        """The frames of reply `run` after the one whose seq is `after`, each once, live until its done or error."""
        return _frames(self._call("reattach", {"thread_id": thread, "run_id": run}, after=after, follow=True))

    def act(self, thread: str, message: str, widget: str, action: dict[str, Any]) -> dict[str, Any]:
        """Decides an approval card (`action_body`) as the task it holds; answers the card in its new state. The
        resumed reply streams on `resume` with the run the card's task names. 409 `approval_changed` when the card's
        approval is no longer the latest, 409 `already_decided` when the latest was decided otherwise; the same
        decision again answers 200."""
        del message  # the card's task is the conversation's waiting task
        self._call("decide", {"thread_id": thread}, _named(self.get(thread), widget, action))
        return _card(self.get(thread), widget)

    def stop(self, thread: str, run: str) -> dict[str, Any]:
        """Stops the reply `run` (the `runId` of its start frame) while it runs: no further model or tool call."""
        return cast(dict[str, Any], self._call("stop", {"thread_id": thread, "run_id": run}))

    def budget(
        self, thread: str, action: str, *, max_calls: int | None = None, max_cost: float | None = None
    ) -> dict[str, Any]:
        """Answers a conversation paused on its budget (`budget_body`); the paused turn runs to its end and the
        conversation comes back with its reply. 403 for someone else's chat, 409 when it is not paused."""
        body = budget_body(action, max_calls=max_calls, max_cost=max_cost)
        for _ in _frames(self._call("send", {"thread_id": thread}, body)):
            pass
        return self.get(thread)

    def feedback(self, thread: str, message: str, feedback: dict[str, Any] | None) -> Any:
        """Rates a reply (`{"rating": "up"}`, or down with a reason); None clears it."""
        return self._call("feedback", {"thread_id": thread, "message_id": message}, {"feedback": feedback})

    def connectors(self, thread: str) -> list[dict[str, Any]]:
        """The chat's connectors as its composer picker lists them: each app the agent holds tools of, whether this
        chat uses it and its state for the person, then the apps the team has off."""
        return list(cast(dict[str, Any], self._call("connectors", {"thread_id": thread}))["connectors"])

    def trace(self, thread: str, run: str, *, kind: str | None = None) -> RunTrace:
        """One reply's run, step by step (a reply's `runId`): its loop, version, usage and budget, and each step's
        time, usage, input and output, masked where the agent masks personal data. `kind` keeps one kind of step."""
        path = {"thread_id": thread, "run_id": run}
        return cast(RunTrace, self._call("trace", path, **({"kind": kind} if kind else {})))

    def set_connectors(self, thread: str, *, off: list[str]) -> list[dict[str, Any]]:
        """Leaves these apps (by id) out of this chat; every other connector stays on. It only narrows."""
        made = self._call("set_connectors", {"thread_id": thread}, {"off": list(off)})
        return list(cast(dict[str, Any], made)["connectors"])

    def remove(self, thread: str) -> Any:
        return self._call("delete", {"thread_id": thread})


class AsyncChat:
    def __init__(self, raw: Any) -> None:
        self._t = raw.agents._t

    async def _call(self, name: str, path: dict[str, Any] | None = None, body: Any = None, **query: Any) -> Any:
        return await self._t.call(SERVICE, OPERATIONS[name], path or {}, query, {}, body)

    async def _page(self, **query: Any) -> Any:
        return await self._call("threads", None, None, **query)

    async def _frames(self, events: AsyncIterator[Any]) -> AsyncIterator[dict[str, Any]]:
        async for e in events:
            if (frame := _frame(e)) is not None:
                yield frame

    async def agents(self) -> list[dict[str, Any]]:
        return page_items(await self._call("agents"))[0]

    async def default_agent(self) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("default_agent"))

    async def threads(self, **query: Any) -> list[dict[str, Any]]:
        return page_items(await self._call("threads", None, None, **_listed(query)))[0]

    async def every_thread(self, **query: Any) -> list[dict[str, Any]]:
        q = _listed(query, pageSize=PAGE_MAX)
        return [row async for row in iter_rows_async(self._page, **q)]

    async def start(
        self, agent: str | None = None, *, kb_ids: list[str] | None = None, test: bool = False, title: str | None = None
    ) -> dict[str, Any]:
        made = await self._call("create", body={"chat": thread_body(agent, kb_ids=kb_ids, test=test, title=title)})
        return await self.get(_thread(made))

    async def get(self, thread: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("get", {"thread_id": thread}))

    async def rename(self, thread: str, title: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("update", {"thread_id": thread}, {"title": title}))

    async def say(
        self,
        thread: str,
        text: str,
        *,
        skill: str | None = None,
        part: str | None = None,
        inputs: dict[str, str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        body = {"message": send_body(text, skill=skill, part=part, inputs=inputs)}
        async for frame in self._frames(await self._call("send", {"thread_id": thread}, body)):
            yield frame

    async def resume(self, thread: str, run: str, *, after: int = 0) -> AsyncIterator[dict[str, Any]]:
        path = {"thread_id": thread, "run_id": run}
        async for frame in self._frames(await self._call("reattach", path, after=after, follow=True)):
            yield frame

    async def act(self, thread: str, message: str, widget: str, action: dict[str, Any]) -> dict[str, Any]:
        del message
        await self._call("decide", {"thread_id": thread}, _named(await self.get(thread), widget, action))
        return _card(await self.get(thread), widget)

    async def stop(self, thread: str, run: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("stop", {"thread_id": thread, "run_id": run}))

    async def budget(
        self, thread: str, action: str, *, max_calls: int | None = None, max_cost: float | None = None
    ) -> dict[str, Any]:
        body = budget_body(action, max_calls=max_calls, max_cost=max_cost)
        async for _ in self._frames(await self._call("send", {"thread_id": thread}, body)):
            pass
        return await self.get(thread)

    async def feedback(self, thread: str, message: str, feedback: dict[str, Any] | None) -> Any:
        return await self._call("feedback", {"thread_id": thread, "message_id": message}, {"feedback": feedback})

    async def connectors(self, thread: str) -> list[dict[str, Any]]:
        return list(cast(dict[str, Any], await self._call("connectors", {"thread_id": thread}))["connectors"])

    async def trace(self, thread: str, run: str, *, kind: str | None = None) -> RunTrace:
        path = {"thread_id": thread, "run_id": run}
        return cast(RunTrace, await self._call("trace", path, **({"kind": kind} if kind else {})))

    async def set_connectors(self, thread: str, *, off: list[str]) -> list[dict[str, Any]]:
        made = await self._call("set_connectors", {"thread_id": thread}, {"off": list(off)})
        return list(cast(dict[str, Any], made)["connectors"])

    async def remove(self, thread: str) -> Any:
        return await self._call("delete", {"thread_id": thread})
