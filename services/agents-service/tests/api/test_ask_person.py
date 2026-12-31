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
PAID = ["Fit-out", "Ovens", "Stock"]
# One field of each kind the card draws besides a single line of text.
MANY = {
    "question": "What does the loan pay for?",
    "fields": [
        {"key": "items", "label": "Items", "type": "multi", "options": PAID, "required": True},
        {"key": "insured", "label": "Insured", "type": "boolean"},
        {"key": "total", "label": "Total", "type": "number"},
        {"key": "due", "label": "Due", "type": "date"},
        {"key": "why", "label": "Why", "type": "textarea"},
    ],
}
# The three types a card could hold before.
OLD = {
    "question": "Which visit?",
    "fields": [
        {"key": "who", "label": "Who", "type": "text"},
        {"key": "why", "label": "Why", "type": "textarea"},
        {"key": "day", "label": "Day", "type": "select", "options": ["Thursday", "Friday"]},
    ],
}


async def _asked(c: Any, question: dict[str, Any] = QUESTION) -> tuple[str, dict[str, Any], str]:
    """A test chat whose agent asked the person `question`: the thread, the open card and the card's action route."""
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, f"call ask_person {json.dumps(question)}", VIEWER)
    [card] = [e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "form"]
    assert card["state"] == "open" and card["description"] == question["question"], card
    assert events[-1]["type"] == "done", "the turn ends at the question, waiting for the answer"
    return thread, card, f"/v1/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{card['id']}/actions"


ANSWER = {"type": "submit", "values": {"day": "Thursday"}}


async def test_only_the_person_asked_answers_the_question(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c)
    assert (await c.post(url, json=ANSWER, headers=ADMIN)).status_code == 404, "someone else answered it"
    done = await c.post(url, json=ANSWER, headers=VIEWER)
    assert done.status_code == 200, done.text
    # The line is the person's next message: it names nobody, and one field needs no label.
    assert done.json()["data"]["state"] == "submitted" and done.json()["data"]["result"] == "Thursday", done.text


async def test_a_second_answer_is_refused_and_the_card_stays_answered(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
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
    # The reply said nothing beside its card, and the person's next message is the one word: the agent is told what it
    # had asked, before the reply.
    assert messages[-1]["content"] == "" and kept["result"] == "Thursday", messages[-1]
    await say(c, thread, str(kept["result"]), VIEWER)
    assert rt.graph_store is not None
    given = cast(dict[str, Any], (await rt.graph_store.runs(thread))[-1].input)["input"]
    assert [(e["role"], e["content"]) for e in given["history"][-2:]] == [
        ("assistant", f"On a card I asked: {QUESTION['question']} Day: Thursday or Friday. Answered: Day: Thursday."),
        ("assistant", ""),
    ], given["history"]


async def _answered(c: Any, url: str, values: dict[str, str]) -> Any:
    return await c.post(url, json={"type": "submit", "values": values}, headers=VIEWER)


async def test_an_answer_the_card_does_not_offer_is_refused_by_the_fields_name(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c, MANY)
    wrong = {"items": "Ovens\nRent", "insured": "maybe", "total": "540,000", "due": "2026-02-30"}
    for (key, value), label in zip(wrong.items(), ("Items", "Insured", "Total", "Due"), strict=True):
        said = await _answered(c, url, {"items": "Ovens", key: value})
        assert said.status_code == 400 and label in said.json()["error"]["message"], (key, said.text)
    _, _, url = await _asked(c)
    said = await _answered(c, url, {"day": "Sunday"})
    assert said.status_code == 400 and "Day" in said.json()["error"]["message"], said.text


async def test_picked_options_and_typed_values_are_kept_and_read_by_label(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c, MANY)
    values = {"items": "Ovens\nStock", "insured": "No", "total": "540000.50", "due": "2027-01-29"}
    done = (await _answered(c, url, values)).json()["data"]
    assert done["values"] == values, done
    assert done["result"] == "Items: Ovens, Stock, Insured: No, Total: 540000.50, Due: 2027-01-29", done


async def test_an_optional_answer_left_empty_reads_as_not_known_yet(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c, OLD)
    done = await _answered(c, url, {"who": " ", "day": ""})
    assert done.status_code == 200 and done.json()["data"]["result"] == "I don't know yet", done.text


async def test_a_card_of_the_earlier_types_still_opens_and_is_answered(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    thread, card, url = await _asked(c, OLD)
    # Word for word what a card saved before this change holds, so those read the same way.
    shown = [{k: v for k, v in f.items() if v is not None} for f in cast(list[dict[str, Any]], card["fields"])]
    assert shown == [{"required": False, **f} for f in cast(list[dict[str, Any]], OLD["fields"])], card
    assert (await _answered(c, url, {"who": "Ana", "day": "Friday"})).status_code == 200
    read = await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)
    messages: list[dict[str, Any]] = read.json()["data"]["messages"]
    widgets = [w for m in messages for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    [kept] = [w for w in widgets if w["id"] == card["id"]]
    assert kept["result"] == "Who: Ana, Day: Friday", kept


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
