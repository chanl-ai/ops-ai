"""What a follow-up turn is given from the reply before it, by failure mode: the skill it loaded is lost, so it loads
again; the records it read are lost, so it searches again; a failed call or the kernel's own tools are passed on as
calls to a system; a large result is passed whole; a long input hides the answer; many calls with long inputs, or
the passages of many answers, fill the request; the question the reply put on a card is lost, so its answer means
nothing, reads badly for a kind with no choices, or counts as a message and has a short chat summarised; a call made
after the person's next message is told as approved because its id is that of a call that was."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from ops_agents.api.chat_history import (
    AWAITING_APPROVAL,
    CALLS_CHARS,
    COMPACT_AFTER,
    INPUT_CHARS,
    PLAN_PART,
    compacted,
    history_entry,
    history_for,
    with_questions,
    within_limit,
)
from ops_agents.api.chat_threads import MessageDraft
from ops_agents.api.child_runs import run_outcome
from ops_contracts.chat import (
    ApprovalWidget,
    ChatMessage,
    Citation,
    FormWidget,
    FormWidgetField,
    GuardrailAudit,
    LoadedSkill,
    ToolCall,
    WidgetPart,
)
from ops_engine.store import RunRow


def call(name: str, output: Any, status: str = "success") -> ToolCall:
    return ToolCall(id=name, name=name, server="s", input={"q": "x"}, output=output, status=status, duration_ms=1)  # type: ignore[arg-type]


def replayed(*calls: ToolCall) -> list[dict[str, Any]]:
    """The calls a later turn is given of a reply that made `calls`."""
    entry = history_entry(ChatMessage(id="m", role="assistant", content="Done.", at="t", tool_calls=[*calls]))
    return cast(list[dict[str, Any]], entry.get("calls") or [])


def test_a_reply_passes_on_its_skill_and_its_calls_with_how_they_ended() -> None:
    reply = ChatMessage(
        id="m2",
        role="assistant",
        content="Update Education savings, or open a new one?",
        at="t",
        skills=[LoadedSkill(skill_id="sk_opp", name="Salesforce opportunities", version=2, matched="log")],
        tool_calls=[
            call("load_skill", {"body": "..."}),
            call("salesforce_query", {"records": [{"Id": "006EDU", "Name": "Education savings"}]}),
            call("salesforce_search", {"error": "down"}, status="failed"),
            call("salesforce_get_record", {"Description": "x" * 9000}),
        ],
    )
    entry = history_entry(reply)
    skill = {"skillId": "sk_opp", "version": 2, "name": "Salesforce opportunities", "matched": "log"}
    assert entry["skills"] == [skill]
    query, failed, record = replayed(*(reply.tool_calls or []))
    # In a long chat, too, it never reads as a call that ran.
    [entry] = within_limit([{"role": "assistant", "content": "", "calls": [failed, *([record] * 7)]}])
    for sent in (failed, cast(list[dict[str, Any]], entry["calls"])[0]):
        assert "may have been made" in sent["output"] and "down" not in sent["output"], sent
    declined = {"declined": "A person declined something."}
    helped = call("agent__disputes", {**declined, "answer": "It is open."}, status="failed")
    [asked_helper] = replayed(helped.model_copy(update={"server": "agents"}))
    [entry] = within_limit([{"role": "assistant", "content": "", "calls": [asked_helper, *([record] * 7)]}])
    assert cast(list[dict[str, Any]], entry["calls"])[0]["output"] == declined, entry["calls"]
    found = {"records": [{"Id": "006EDU", "Name": "Education savings"}]}
    assert query == {"name": "salesforce_query", "input": {"q": "x"}, "output": found}
    assert record["name"] == "salesforce_get_record" and 3_000 < len(json.dumps(record)) < 4_100, record
    asked = ChatMessage(id="m1", role="user", content="hi", at="t", tool_calls=[call("salesforce_query", {"n": 1})])
    assert history_entry(asked) == {"role": "user", "content": "hi", "at": "t"}


DAY = ("Day", ["Thursday", "Friday"])
TIME = ("Time", ["morning", "midday", "afternoon"])


def card(*fields: tuple[str, list[str] | None], answers: dict[str, str] | None = None) -> FormWidget:
    """The agent's question card, open or with the person's answers, by the key of the field."""
    return FormWidget(
        id="wg_1",
        title="A question",
        app="kernel",
        tool="ask_person",
        tool_label="Asked you",
        as_of="t",
        description="Which visit should move?",
        fields=[
            FormWidgetField(key=label.lower(), label=label, type="select" if options else "text", options=options)
            for label, options in fields
        ],
        submit_label="Send answer",
        state="submitted" if answers else "open",
        values=answers,
        result="Answered by Vera: Friday." if answers else None,
    )


APPROVAL = ApprovalWidget(
    id="wg_2",
    title="Move a visit",
    app="crm",
    tool="move_visit",
    tool_label="Move visit",
    as_of="t",
    review_id="rev_1",
    action="Move a visit",
    summary="Move the visit to Friday",
    fields=[],
    risk="medium",
    state="pending",
)
PLAN = {"id": PLAN_PART, "type": "widget", "shape": "steps", "data": [{"title": "Move the visit", "state": "pending"}]}
LONG = [f"{n} " + "x" * 200 for n in range(20)]
FRIDAY = "On a card I asked: Which visit should move? Day: Thursday or Friday. Answered: Day: Friday."

HELD = "Buy the shares before Friday."


def cut(text: str) -> str:
    return text[: INPUT_CHARS - 1] + "…"


# What a reply holds, and the entry its question adds before it; None adds none.
QUESTIONS: dict[str, tuple[dict[str, Any], str | None]] = {
    "answered": ({"content": "I need a day.", "widgets": [card(DAY, answers={"day": "Friday"})]}, FRIDAY),
    "passed over by another message": (
        {"content": "I need a day.", "widgets": [card(DAY)]},
        "On a card I asked: Which visit should move? Day: Thursday or Friday. Not answered on the card.",
    ),
    "three fields, the middle one empty": (
        {
            "content": "",
            "widgets": [card(DAY, ("Reason", None), TIME, answers={"day": "Friday", "reason": "", "time": "midday"})],
        },
        "On a card I asked: Which visit should move? Day: Thursday or Friday. Reason. "
        "Time: morning, midday or afternoon. Answered: Day: Friday. Time: midday.",
    ),
    "with calls": (
        {
            "content": "I need a day.",
            "tool_calls": [call("find_visits", {"open": 2})],
            "widgets": [card(DAY, answers={"day": "Friday"})],
        },
        FRIDAY,
    ),
    "a line held back": (
        {
            "content": "",
            "guardrail_audit": [GuardrailAudit(kind="withheld", text=HELD, at="t")],
            "widgets": [card(DAY, answers={"day": "Friday"})],
        },
        FRIDAY,
    ),
    "asked by another agent": (
        {"content": "I need a day.", "agent_id": "ag_other", "widgets": [card(DAY, answers={"day": "Friday"})]},
        FRIDAY,
    ),
    "a reply that is a short question": (
        {"content": "Which day?", "widgets": [card(DAY, answers={"day": "Friday"})]},
        FRIDAY,
    ),
    "a reply with an open plan": (
        {
            "content": "I need a day.",
            "parts": [WidgetPart.model_validate(PLAN)],
            "widgets": [card(DAY, answers={"day": "Friday"})],
        },
        FRIDAY,
    ),
    "a long list of choices and a long answer": (
        {
            "content": "",
            "widgets": [card(("Day", LONG), ("Note", None), answers={"day": LONG[7], "note": "y" * 5_000})],
        },
        cut(f"On a card I asked: Which visit should move? Day: {', '.join(LONG)}")
        + " "
        + cut(f"Answered: Day: {LONG[7]}. Note: {'y' * 5_000}"),
    ),
    "never asked": ({"content": "Moved."}, None),
    "an approval card": ({"content": "I need a yes.", "widgets": [APPROVAL]}, None),
}


@pytest.mark.parametrize("reply", list(QUESTIONS))
def test_the_question_on_a_card_is_sent_before_the_reply_that_asked_it(reply: str) -> None:
    holds, question = QUESTIONS[reply]
    asked = MessageDraft(id="m1", role="user", content="Move my visit", at="t1")
    replied = MessageDraft.model_validate({"id": "m2", "role": "assistant", "at": "t2", "run_id": "run_1", **holds})
    answered = MessageDraft(id="m3", role="user", content="Answered by Vera: Friday.", at="t3")
    # Every other entry is the message's own: the reply stays the last thing the agent said.
    added = [{"role": "assistant", "content": question, "at": "t2"}] if question else []
    sent = with_questions(history_for("ag_ops", [asked, replied, answered]))
    own = {k: v for k, v in history_entry(replied).items() if k != "asked"}
    assert sent == [history_entry(asked), *added, own, history_entry(answered)]
    assert HELD not in json.dumps(sent), "a line the guardrail held back was sent"


def test_an_approval_is_told_of_the_change_it_was_for_and_not_of_a_later_call_with_its_id() -> None:
    def reply(n: int, name: str, output: Any) -> MessageDraft:
        made = call(name, output).model_copy(update={"id": "call_1"})
        return MessageDraft(id=f"m{n}", role="assistant", content="", at=f"t{n}", tool_calls=[made])

    sent = history_for(
        "ag_ops",
        [
            MessageDraft(id="m1", role="user", content="Move my visit", at="t1"),
            reply(2, "move_visit", AWAITING_APPROVAL),
            reply(3, "move_visit", {"moved": "Friday"}),
            MessageDraft(id="m4", role="user", content="Which visits are open?", at="t4"),
            reply(5, "find_visits", {"open": 2}),
        ],
    )
    calls = [c for entry in sent for c in cast(list[dict[str, Any]], entry.get("calls") or [])]
    assert [(c["name"], c.get("approved")) for c in calls] == [("move_visit", True), ("find_visits", None)], calls


def test_an_entry_carries_when_its_message_was_sent() -> None:
    # Without it the next turn cannot tell which workflow runs ended since the message before.
    asked = ChatMessage(id="m1", role="user", content="Start the report", at="2026-01-05T09:00:00Z")
    reply = ChatMessage(id="m2", role="assistant", content="Started.", at="2026-01-05T09:00:07Z")
    assert history_entry(asked)["at"] == asked.at
    assert history_entry(reply)["at"] == reply.at


def test_a_long_input_leaves_room_for_the_answer() -> None:
    waiting = {"payload": {"kind": "approval", "step_id": "review_1"}}
    run = RunRow.model_construct(id="wfrun_1", workflow_id="monthly_report", status="waiting", waiting=waiting)
    long = {"letter": "x" * 5000}
    [started] = replayed(call("workflow__monthly_report", run_outcome(run).output).model_copy(update={"input": long}))
    said = json.dumps(started["output"])
    assert "Do not start it again" in said and "wfrun_1" in said and len(json.dumps(started)) < 4_100, started


def test_many_calls_with_long_inputs_stay_within_a_fixed_size() -> None:
    parts = {f"part_{n}": "x" * 5_000 for n in range(10)}
    long = [call("save_letter", {"saved": n}).model_copy(update={"input": parts}) for n in range(60)]
    [entry] = within_limit([{"role": "assistant", "content": "Done.", "calls": [*replayed(*long)]}])
    kept = cast(list[dict[str, Any]], entry["calls"])
    assert len(json.dumps(kept)) < 2 * CALLS_CHARS + 2_000, len(json.dumps(kept))
    assert kept[-1]["output"] == {"saved": 59}, "the newest is kept with its result"
    # A short result before long ones is kept: a line saying it is left out would take more room.
    short = call("count_cases", {"open": 3})
    [entry] = within_limit([{"role": "assistant", "content": "Done.", "calls": [*replayed(short, *long[:20])]}])
    assert cast(list[dict[str, Any]], entry["calls"])[0]["output"] == {"open": 3}, entry
    # A document the agent wrote is still named before any number of other calls.
    edit: dict[str, Any] = {"name": "edit_document", "input": {"id": "d1"}, "wroteDocument": True}
    edit["output"] = {"id": "d1", "revision": 4}
    after: list[dict[str, Any]] = [
        {"role": "assistant", "content": "Done.", "calls": [*replayed(*long)]} for _ in range(3)
    ]
    [first, *_] = within_limit([{"role": "assistant", "content": "Done.", "calls": [edit]}, *after])
    assert [c["output"] for c in cast(list[dict[str, Any]], first.get("calls") or [])] == [edit["output"]], first
    # Many replies, each with several calls near the size one call may have: all of them together share that size.
    fields = {f"part_{n}": "x" * 650 for n in range(6)}
    near = [call("save_letter", {"saved": n}).model_copy(update={"input": fields}) for n in range(4)]
    replies = within_limit([{"role": "assistant", "content": "Done.", "calls": [*replayed(*near)]} for _ in range(10)])
    sent = sum(len(json.dumps(e.get("calls") or [])) for e in replies)
    assert sent < 2 * CALLS_CHARS + 2_000, sent
    # The passages of many answers share that size too.
    cited = [
        Citation(n=n, document_id=f"itm_{n}", title="Fees", section="1", version="v1", snippet="x" * 280)
        for n in range(1, 11)
    ]
    reply = ChatMessage(id="m", role="assistant", content="Done [1].", at="t", citations=cited)
    kept = within_limit([history_entry(reply, ["kb_fees"]) for _ in range(10)])
    given = [bool(e.get("knowledgeBaseIds")) for e in kept]
    assert given[-1] and not given[0], given
    assert sum(len(json.dumps(e["sources"])) for e, sent in zip(kept, given, strict=True) if sent) < CALLS_CHARS + 2_000
    assert all(len(cast(list[Any], e["sources"])) == 10 for e in kept), "an old number is still known, to be taken out"


async def test_a_long_thread_reads_older_turns_as_one_summary_made_once_per_ten_messages() -> None:
    # Every turn of a long chat sent the whole thread, so long chats grew slower and costlier with each message.
    asked: list[str] = []
    used: dict[str, Any] = {"name": "find_cases", "input": {}, "output": "secret_key=abc"}

    async def summarize(text: str) -> str:
        asked.append(text)
        return f"summary of {text.count(chr(10)) + 1} messages"

    def thread(n: int) -> list[dict[str, Any]]:
        return [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i}", "calls": [used]}
            for i in range(n)
        ]

    short, made = await compacted(thread(20), None, summarize)
    assert len(short) == 20 and made is None and asked == []
    first: list[dict[str, Any]]
    first, made = await compacted(thread(25), None, summarize)
    assert made == {"upto": 10, "text": "summary of 10 messages"} and len(first) == 16
    assert (
        first[0]["content"].startswith("Summary of the earlier conversation:") and first[1]["content"] == "message 10"
    )
    again, kept = await compacted(thread(29), made, summarize)
    assert kept is None and len(asked) == 1 and len(again) == 20
    later, remade = await compacted(thread(31), made, summarize)
    assert remade is not None and remade["upto"] == 20 and len(asked) == 2 and len(later) == 12
    assert all("secret_key" not in a for a in asked), asked
    # The summary's calls are gone, so it names what was used: else the assistant denies having looked.
    assert "find_cases" in first[0]["content"] and "secret_key" not in first[0]["content"], first[0]


async def test_a_cards_question_reads_well_for_every_kind_and_is_no_message_of_its_own() -> None:
    fields: list[dict[str, Any]] = [
        {"key": "name", "label": "What is the legal name?", "type": "text"},
        {"key": "items", "label": "Items", "type": "multi", "options": ["Fit-out", "Ovens", "Stock"]},
        {"key": "insured", "label": "Insured", "type": "boolean"},
        {"key": "total", "label": "Total", "type": "number"},
        {"key": "due", "label": "Due", "type": "date"},
        {"key": "why", "label": "Why", "type": "textarea"},
    ]
    values = {"name": "Oak Clinic", "items": "Ovens\nStock", "insured": "Yes", "total": "540000", "why": "They move."}
    card = FormWidget.model_validate(
        {"id": "wg_1", "title": "A question", "app": "kernel", "tool": "ask_person", "toolLabel": "Asked you"}
        | {"asOf": "t", "description": "Tell me more", "fields": fields, "submitLabel": "Send answer"}
        | {"state": "submitted", "values": values, "result": "Oak Clinic"}
    )
    asked = history_entry(ChatMessage(id="m2", role="assistant", content="", at="t", widgets=[card]))
    said = (
        "On a card I asked: Tell me more. What is the legal name? Items: Fit-out, Ovens or Stock. Insured: Yes or No. "
        "Total. Due. Why. Answered: What is the legal name? Oak Clinic. Items: Ovens, Stock. Insured: Yes. "
        "Total: 540000. Why: They move."
    )

    async def never(_: str) -> str:
        raise AssertionError("a chat of this many messages is sent as it is")

    # As many messages as are sent whole, half of them with a card.
    user: dict[str, Any] = {"role": "user", "content": "Oak Clinic", "at": "t"}
    history, made = await compacted([asked, user] * (COMPACT_AFTER // 2), None, never)
    sent = with_questions(history)
    reply = {"role": "assistant", "content": "", "at": "t"}
    assert sent[:3] == [{"role": "assistant", "content": said, "at": "t"}, reply, user] and made is None
    assert len(sent) == COMPACT_AFTER + COMPACT_AFTER // 2
