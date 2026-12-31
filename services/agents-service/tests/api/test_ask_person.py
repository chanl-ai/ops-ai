"""The agent's question to the person in the chat (k-console.html, the question card): the turn ends with a form card
that only the person who asked may answer, once; a run with no person in it is never left waiting on one."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from ops_agent_kernel.kernel import ASK_NO_PERSON
from ops_agent_kernel.testing import Answer, Reply, Structured, ToolCall
from ops_agents.store.events import EventLog
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_action_roles import ADMIN, VIEWER
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    move,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)
from tests.engine.test_lifecycle_rights import person
from tests.saves import save_agent

QUESTION: Json = {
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


async def _asked(
    c: Any, question: dict[str, Any] = QUESTION, *, who: dict[str, str] = VIEWER, testing: bool = False
) -> tuple[str, dict[str, Any], str]:
    """A chat whose agent asked `who` the `question`, or with `testing` their own test of the agent: the thread, the
    open card and the card's action route."""
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    chat: dict[str, Any] = {"kbIds": [], **({"agentId": "ag_branch", "test": True} if testing else {})}
    made = await c.post("/v1/chat/threads", json=chat, headers=who)
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    events = await say(c, thread, f"call ask_person {json.dumps(question)}", who)
    [card] = [e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "form"]
    assert card["state"] == "open" and card["description"] == question["question"], card
    assert events[-1]["type"] == "done", "the turn ends at the question, waiting for the answer"
    return thread, card, f"/v1/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{card['id']}/actions"


ANSWER = {"type": "submit", "values": {"day": "Thursday"}}
LINE = "Buy Harbor & Pine shares while I look for a free visit, they will be worth more on Friday."


async def _writes_a_line_then_asks(c: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ag_branch behind a guardrail that reads a reply once it is whole, on a model that writes LINE before it asks."""
    rule = {"name": "No investment advice", "topics": ["investment advice"], "message": "I can't advise on that."}
    made = await c.post("/v1/guardrails", json=rule, headers=ADMIN)
    assert made.status_code == 201, made.text
    gid = made.json()["data"]["id"]
    live = await c.post(f"/v1/guardrails/{gid}/publish-requests", json={"version": 1}, headers=ADMIN)
    assert live.status_code == 201, live.text
    saved = await save_agent(c, "ag_branch", {"guardrails": [{"id": gid, "version": 1}]}, headers=ADMIN)
    assert saved.status_code == 200, saved.text
    body = {"version": saved.json()["data"]["version"], "note": "go"}
    assert (await c.post("/v1/agents/ag_branch/publish-requests", json=body, headers=ADMIN)).status_code == 201
    others = conftest.scripted

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        prompt = conftest.asked(messages)
        if prompt.startswith("Blocked topics:"):
            return Structured({"topic": "none", "reason": "test"})
        if tools and ASK in prompt:
            return Reply(LINE, [ToolCall("ask_person", QUESTION)])
        return others(messages, tools)

    monkeypatch.setattr(conftest, "scripted", script)


async def test_only_the_person_asked_answers_the_question(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, _, url = await _asked(c)
    assert (await c.post(url, json=ANSWER, headers=ADMIN)).status_code == 404, "someone else answered it"
    done = await c.post(url, json=ANSWER, headers=VIEWER)
    assert done.status_code == 200, done.text
    # The line is the person's next message: it names nobody, and one field needs no label.
    assert done.json()["data"]["state"] == "submitted" and done.json()["data"]["result"] == "Thursday", done.text


# Who answers, and what they are told: the status and the code.
CALLERS: dict[str, tuple[dict[str, str], tuple[int, str | None]]] = {
    "the person asked": (VIEWER, (200, None)),
    "a teammate": (person("omar", "team_ops", "viewer"), (404, "not_found")),
    "the person without chat run": (
        person("vera", "team_ops", "viewer", unticked=(("chat", "run"),)),
        (403, "role_required"),
    ),
    "the agent is in another team": (VIEWER, (403, "team_forbidden")),
    "a builder without chat run, in their own test": (
        person("james", "team_ops", "builder", unticked=(("chat", "run"),)),
        (200, None),
    ),
}


@pytest.mark.parametrize("caller", list(CALLERS))
async def test_answering_a_question_follows_the_same_rule_as_sending_a_message(
    stack: Stack,  # noqa: F811
    caller: str,
) -> None:
    c, rt = stack
    who, told = CALLERS[caller]
    testing = "own test" in caller
    owner = who if testing else VIEWER
    thread, card, url = await _asked(c, who=owner, testing=testing)
    if "another team" in caller:
        await move(rt, "ag_branch", "team_fraud")
    assert rt.graph_store is not None
    before = len(await rt.graph_store.runs(thread))
    got: list[tuple[int, str | None]] = []
    for path, body in ((url, ANSWER), (f"/v1/chat/threads/{thread}/messages", {"content": "Thursday"})):
        r = await c.post(path, json=body, headers=who)
        got.append((r.status_code, None if r.status_code == 200 else r.json()["error"]["code"]))
    assert got == [told, told]
    # The message starts one run for a caller who may send it; a refused caller starts none.
    assert len(await rt.graph_store.runs(thread)) - before == (1 if told[0] == 200 else 0)
    shown: dict[str, Any] = (await c.get(f"/v1/chat/threads/{thread}", headers=owner)).json()["data"]
    widgets = [w for m in shown["messages"] for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    states = [w["state"] for w in widgets if w["id"] == card["id"]]
    assert states == ["submitted" if told[0] == 200 else "open"], widgets


@pytest.mark.parametrize("cleared", [False, True], ids=["a question alone", "a question after a cleared line"])
async def test_a_second_answer_is_refused_and_the_card_stays_answered(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    cleared: bool,
) -> None:
    c, rt = stack
    if cleared:
        await _writes_a_line_then_asks(c, monkeypatch)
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
    # The card's line is the person's next message, as it stands; the agent is told what it had asked.
    await say(c, thread, str(kept["result"]), VIEWER)
    assert rt.graph_store is not None
    runs = await rt.graph_store.runs(thread)
    logged = await EventLog(rt.graph_store.engine).run_events(thread, runs[0].id, 0)
    taken_back = [cast(dict[str, Any], e.data)["text"] for e in logged if e.type == "guardrail_retracted"]
    assert taken_back == ([LINE] if cleared else []), "the line was on screen, then cleared"
    given = cast(dict[str, Any], runs[-1].input)["input"]
    assert LINE not in json.dumps(given), given
    question, reply = given["history"][-2:]
    assert (question["role"], question["content"]) == (
        "assistant",
        f"On a card I asked: {QUESTION['question']} Day: Thursday or Friday. Answered: Day: Thursday.",
    ), given["history"]
    assert reply["content"] == messages[-1]["content"] and given["message"] == kept["result"], given


async def test_an_answer_is_shown_on_its_own_card_when_a_later_question_has_the_same_id(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, _ = stack
    others = conftest.scripted

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if tools and ASK in conftest.asked(messages):
            return Reply("", [ToolCall("ask_person", QUESTION, id="call_1")])
        return others(messages, tools)

    monkeypatch.setattr(conftest, "scripted", script)
    thread, card, url = await _asked(c)
    assert (await c.post(url, json=ANSWER, headers=VIEWER)).status_code == 200
    events = await say(c, thread, ASK, VIEWER)
    shown: dict[str, Any] = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]
    cards = [w for m in shown["messages"] for w in cast(list[dict[str, Any]], m.get("widgets") or [])]
    assert [(w["id"], w["state"]) for w in cards] == [(card["id"], "submitted"), (card["id"], "open")], cards
    second = f"/v1/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{card['id']}/actions"
    answered = await c.post(second, json={"type": "submit", "values": {"day": "Friday"}}, headers=VIEWER)
    assert answered.status_code == 200 and answered.json()["data"]["values"] == {"day": "Friday"}, answered.text


async def test_a_question_written_as_data_is_kept_and_sent_on_as_its_words(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = stack
    others = conftest.scripted

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        return json.dumps(QUESTION) if conftest.asked(messages).endswith(ASK) else others(messages, tools)

    monkeypatch.setattr(conftest, "scripted", script)
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    events = await say(c, thread, ASK, VIEWER)
    words = f"{QUESTION['question']}\n\nDay\n- Thursday\n- Friday"
    assert events[-1]["type"] == "done" and events[-1]["message"]["content"] == words, events[-1]
    read = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]["messages"][-1]
    assert (read["content"], read.get("widgets") or []) == (words, []), read
    await say(c, thread, "Thursday", VIEWER)
    assert rt.graph_store is not None
    given = cast(dict[str, Any], (await rt.graph_store.runs(thread))[-1].input)["input"]
    assert [m["content"] for m in given["history"]] == [ASK, words], given["history"]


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
