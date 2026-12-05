"""The agent's question to the person in the chat (k-console.html, the question card): the turn ends with a form card
that only the person who asked may answer, once; a run with no person in it is never left waiting on one."""

from __future__ import annotations

import json
from typing import Any, cast

from ops_agent_kernel.kernel import ASK_NO_PERSON
from ops_agents.store.events import EventLog
from tests.api.test_action_roles import ADMIN, VIEWER
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)

QUESTION = {
    "question": "Mr Alvarez missed his 9:30 visit. Which day suits him?",
    "fields": [{"key": "day", "label": "Day", "type": "select", "options": ["Thursday", "Friday"], "required": True}],
}
ASK = f"call ask_person {json.dumps(QUESTION)}"


async def _asked(c: Any) -> tuple[str, dict[str, Any], str]:
    """A test chat whose agent asked the person QUESTION: the thread, the open card and the card's action route."""
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, ASK, VIEWER)
    [card] = [e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "form"]
    assert card["state"] == "open" and card["description"] == QUESTION["question"], card
    assert events[-1]["type"] == "done", "the turn ends at the question, waiting for the answer"
    return thread, card, f"/v1/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{card['id']}/actions"


ANSWER = {"type": "submit", "values": {"day": "Thursday"}}


async def test_only_the_person_asked_answers_the_question(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c)
    assert (await c.post(url, json=ANSWER, headers=ADMIN)).status_code == 404, "someone else answered it"
    done = await c.post(url, json=ANSWER, headers=VIEWER)
    assert done.status_code == 200, done.text
    assert done.json()["data"]["state"] == "submitted" and "Thursday" in done.json()["data"]["result"], done.text


async def test_a_second_answer_is_refused_and_the_card_stays_answered(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    thread, card, url = await _asked(c)
    assert (await c.post(url, json=ANSWER, headers=VIEWER)).status_code == 200
    again = await c.post(url, json={"type": "submit", "values": {"day": "Friday"}}, headers=VIEWER)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_answered"), again.text
    messages: list[dict[str, Any]] = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"][
        "messages"
    ]
    widgets = [w for m in messages for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    [kept] = [w for w in widgets if w["id"] == card["id"]]
    assert (kept["state"], kept["values"]) == ("submitted", {"day": "Thursday"}), kept


async def test_a_helper_with_no_person_to_ask_fails_with_the_reason_and_never_waits(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, ask("ag_dispute", ASK.replace("call ", "guess ", 1)), VIEWER)
    assert events[-1]["type"] == "done", events[-1]
    asked = [e for e in events if e["type"] == "agent_asked"]
    assert asked and asked[-1]["status"] == "finished", asked
    assert rt.graph_store is not None
    [helper] = [r for r in await rt.graph_store.thread_rows("agent_wrapper") if r.meta_object().get("calledBy")]
    [run] = await rt.graph_store.runs(helper.id)
    logged = await EventLog(rt.graph_store.engine).run_events(helper.id, run.id, 0)
    [turn] = [cast(dict[str, Any], e.data) for e in logged if e.type == "turn"]
    assert (turn["status"], turn["error"]) == ("failed", ASK_NO_PERSON), turn
