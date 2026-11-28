"""Chat as the chat screen calls it: agents-service's `/v1/chat/*` routes. They are left out of the OpenAPI document,
so the generated layer has none of them; each is declared here as an operation and sent through the same transport.

A reply streams as server-sent events, each a JSON object with a `type`: `status` (a phase), `text` (a delta),
`replace` (the whole text so far), `tool_end` (a finished tool call), `widget`, `error` and `done` (the stored
message). A tool call refused with `CONNECTION_NOT_LINKED` is the Connect card the screen shows, and one refused with
`APP_OFF_FOR_TEAM` the card that asks an admin to turn the app on, and one refused with `ACCOUNT_CHOICE_NEEDED` the
card that asks which account; `connect_card` reads all three."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

from ._generated.agents.models import RunTrace
from ._transport import PAGE_MAX, Operation, iter_rows, iter_rows_async, page_items

SERVICE = "agents"
LINKED = "CONNECTION_NOT_LINKED"
# An app the team has off: the same card, whose action asks a team admin to turn it on.
APP_OFF = "APP_OFF_FOR_TEAM"
# Two of the person's accounts fit and none is their default: the card asks which.
CHOICE = "ACCOUNT_CHOICE_NEEDED"
REASONS = {APP_OFF: "app_off", CHOICE: "account_choice"}
ACTIONS = ("approve", "reject", "submit")


def _op(method: str, path: str, *params: str, stream: bool = False) -> Operation:
    body = "json" if method in ("POST", "PUT", "PATCH") else None
    return {
        "method": method,
        "path": path,
        "pathParams": list(params),
        "query": [],
        "headers": [],
        "body": body,
        "stream": stream,
    }


OPERATIONS: dict[str, Operation] = {
    "agents": _op("GET", "/v1/chat/agents"),
    "default_agent": _op("GET", "/v1/chat/default-agent"),
    "threads": _op("GET", "/v1/chat/threads"),
    "create": _op("POST", "/v1/chat/threads"),
    "get": _op("GET", "/v1/chat/threads/{thread_id}", "thread_id"),
    "update": _op("PATCH", "/v1/chat/threads/{thread_id}", "thread_id"),
    "delete": _op("DELETE", "/v1/chat/threads/{thread_id}", "thread_id"),
    "send": _op("POST", "/v1/chat/threads/{thread_id}/messages", "thread_id", stream=True),
    "feedback": _op("PUT", "/v1/chat/threads/{thread_id}/messages/{message_id}/feedback", "thread_id", "message_id"),
    "widget_action": _op(
        "POST",
        "/v1/chat/threads/{thread_id}/messages/{message_id}/widgets/{widget_id}/actions",
        "thread_id",
        "message_id",
        "widget_id",
    ),
    "budget": _op("POST", "/v1/chat/threads/{thread_id}/budget", "thread_id"),
    "stop": _op("POST", "/v1/threads/{thread_id}/runs/{run_id}/cancel", "thread_id", "run_id"),
    "connectors": _op("GET", "/v1/chat/threads/{thread_id}/connectors", "thread_id"),
    "set_connectors": _op("PUT", "/v1/chat/threads/{thread_id}/connectors", "thread_id"),
    "trace": {**_op("GET", "/v1/threads/{thread_id}/runs/{run_id}/trace", "thread_id", "run_id"), "query": ["kind"]},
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


def action_body(action: str, *, reason: str | None = None, values: dict[str, str] | None = None) -> dict[str, Any]:
    """A widget's action as its buttons send it: approve, reject with a reason, or submit the form's values."""
    if action == "approve":
        return {"type": "approve"}
    if action == "reject":
        if not reason:
            raise ValueError("a reject needs a reason, as the widget asks for one")
        return {"type": "reject", "reason": reason}
    if action == "submit":
        return {"type": "submit", "values": dict(values or {})}
    raise ValueError(f"a widget action is one of {', '.join(ACTIONS)}, not {action}")


def budget_body(
    action: str, *, pause: str | None = None, max_calls: int | None = None, max_cost: float | None = None
) -> dict[str, Any]:
    """A budget answer's body: `continue` (the conversation's owner) adds one more allotment; `raise` (who holds
    chat.manage in its team) sets new caps for this conversation. `pause` names the pause it answers."""
    body: dict[str, Any] = {"action": action}
    for key, value in (("pauseId", pause), ("maxCalls", max_calls), ("maxCost", max_cost)):
        if value is not None:
            body[key] = value
    return body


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


def _data(events: Any) -> Iterator[dict[str, Any]]:
    for e in events:
        if isinstance(e.get("data"), dict):
            yield cast(dict[str, Any], e["data"])


class Chat:
    def __init__(self, raw: Any) -> None:
        self._t = raw.agents._t

    def _call(self, name: str, path: dict[str, Any] | None = None, body: Any = None, **query: Any) -> Any:
        return self._t.call(SERVICE, OPERATIONS[name], path or {}, query, {}, body)

    def agents(self) -> list[dict[str, Any]]:
        """The agents New chat offers this person."""
        return page_items(self._call("agents"))[0]

    def default_agent(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._call("default_agent"))

    def threads(self, **query: Any) -> list[dict[str, Any]]:
        """One page of the person's conversations, newest first (page, pageSize, search, cursor; test=True lists the
        agent Test panel's threads, which the chat list leaves out)."""
        return page_items(self._call("threads", **query))[0]

    def every_thread(self, **query: Any) -> list[dict[str, Any]]:
        """Every conversation `threads` would list, page after page (50 rows a page)."""
        return list(iter_rows(lambda **q: self._call("threads", **q), **{"pageSize": PAGE_MAX, **query}))

    def start(
        self, agent: str | None = None, *, kb_ids: list[str] | None = None, test: bool = False, title: str | None = None
    ) -> dict[str, Any]:
        body = thread_body(agent, kb_ids=kb_ids, test=test, title=title)
        return cast(dict[str, Any], self._call("create", body=body))

    def get(self, thread: str) -> dict[str, Any]:
        """The conversation as the chat reads it: its messages, each with its tool calls and widgets."""
        return cast(dict[str, Any], self._call("get", {"thread_id": thread}))

    def say(
        self,
        thread: str,
        text: str,
        *,
        skill: str | None = None,
        part: str | None = None,
        inputs: dict[str, str] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Sends a message and yields the reply's events as they stream. `skill` (a published skill's id), `part` and
        `inputs` pick a skill for this reply only."""
        body = send_body(text, skill=skill, part=part, inputs=inputs)
        return _data(self._call("send", {"thread_id": thread}, body))

    def act(self, thread: str, message: str, widget: str, action: dict[str, Any]) -> dict[str, Any]:
        """A widget's action (`action_body`); answers the widget in its new state."""
        path = {"thread_id": thread, "message_id": message, "widget_id": widget}
        return cast(dict[str, Any], self._call("widget_action", path, action))

    def stop(self, thread: str, run: str) -> dict[str, Any]:
        """Stops the reply `run` (the `runId` of its start frame) while it runs: no further model or tool call."""
        return cast(dict[str, Any], self._call("stop", {"thread_id": thread, "run_id": run}))

    def budget(
        self,
        thread: str,
        action: str,
        *,
        pause: str | None = None,
        max_calls: int | None = None,
        max_cost: float | None = None,
    ) -> dict[str, Any]:
        """Answers a conversation paused on its budget (`budget_body`); the paused turn runs and the conversation
        comes back with its reply. 403 for someone else's chat, 409 when it is not paused."""
        body = budget_body(action, pause=pause, max_calls=max_calls, max_cost=max_cost)
        return cast(dict[str, Any], self._call("budget", {"thread_id": thread}, body))

    def feedback(self, thread: str, message: str, feedback: str | None) -> Any:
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

    async def agents(self) -> list[dict[str, Any]]:
        return page_items(await self._call("agents"))[0]

    async def default_agent(self) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("default_agent"))

    async def threads(self, **query: Any) -> list[dict[str, Any]]:
        return page_items(await self._call("threads", **query))[0]

    async def every_thread(self, **query: Any) -> list[dict[str, Any]]:
        return [
            row async for row in iter_rows_async(lambda **q: self._call("threads", **q), pageSize=PAGE_MAX, **query)
        ]

    async def start(
        self, agent: str | None = None, *, kb_ids: list[str] | None = None, test: bool = False, title: str | None = None
    ) -> dict[str, Any]:
        body = thread_body(agent, kb_ids=kb_ids, test=test, title=title)
        return cast(dict[str, Any], await self._call("create", body=body))

    async def get(self, thread: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("get", {"thread_id": thread}))

    async def say(
        self,
        thread: str,
        text: str,
        *,
        skill: str | None = None,
        part: str | None = None,
        inputs: dict[str, str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        body = send_body(text, skill=skill, part=part, inputs=inputs)
        async for e in await self._call("send", {"thread_id": thread}, body):
            if isinstance(e.get("data"), dict):
                yield cast(dict[str, Any], e["data"])

    async def act(self, thread: str, message: str, widget: str, action: dict[str, Any]) -> dict[str, Any]:
        path = {"thread_id": thread, "message_id": message, "widget_id": widget}
        return cast(dict[str, Any], await self._call("widget_action", path, action))

    async def stop(self, thread: str, run: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("stop", {"thread_id": thread, "run_id": run}))

    async def budget(
        self,
        thread: str,
        action: str,
        *,
        pause: str | None = None,
        max_calls: int | None = None,
        max_cost: float | None = None,
    ) -> dict[str, Any]:
        body = budget_body(action, pause=pause, max_calls=max_calls, max_cost=max_cost)
        return cast(dict[str, Any], await self._call("budget", {"thread_id": thread}, body))

    async def feedback(self, thread: str, message: str, feedback: str | None) -> Any:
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
