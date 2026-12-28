"""What a follow-up turn is given from the reply before it, by failure mode: the skill it loaded is lost, so it loads
again; the records it read are lost, so it searches again; a failed call or the kernel's own tools are passed on as
calls to a system; a large result is passed whole; a long input hides the answer; many calls with long inputs, or
the passages of many answers, fill the request."""

from __future__ import annotations

import json
from typing import Any, cast

from ops_agents.api.chat_history import CALLS_CHARS, compacted, history_entry, within_limit
from ops_agents.api.child_runs import run_outcome
from ops_contracts.chat import ChatMessage, Citation, LoadedSkill, ToolCall
from ops_engine.store import RunRow


def call(name: str, output: Any, status: str = "success") -> ToolCall:
    return ToolCall(id=name, name=name, server="s", input={"q": "x"}, output=output, status=status, duration_ms=1)  # type: ignore[arg-type]


def replayed(*calls: ToolCall) -> list[dict[str, Any]]:
    """The calls a later turn is given of a reply that made `calls`."""
    entry = history_entry(ChatMessage(id="m", role="assistant", content="Done.", at="t", tool_calls=[*calls]))
    return cast(list[dict[str, Any]], entry.get("calls") or [])


def test_a_reply_passes_on_its_skill_and_its_successful_calls_only() -> None:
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
    query, record = replayed(*(reply.tool_calls or []))
    found = {"records": [{"Id": "006EDU", "Name": "Education savings"}]}
    assert query == {"name": "salesforce_query", "input": {"q": "x"}, "output": found}
    assert record["name"] == "salesforce_get_record" and 3_000 < len(json.dumps(record)) < 4_100, record
    asked = ChatMessage(id="m1", role="user", content="hi", at="t", tool_calls=[call("salesforce_query", {"n": 1})])
    assert history_entry(asked) == {"role": "user", "content": "hi", "at": "t"}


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
    # Many replies, each with several calls near the size one call may have: all of them together share that size.
    fields = {f"part_{n}": "x" * 650 for n in range(6)}
    near = [call("save_letter", {"saved": n}).model_copy(update={"input": fields}) for n in range(4)]
    replies = within_limit([{"role": "assistant", "content": "Done.", "calls": [*replayed(*near)]} for _ in range(10)])
    sent = sum(len(json.dumps(e.get("calls") or [])) for e in replies)
    assert sent < 2 * CALLS_CHARS + 2_000, sent


def test_the_passages_of_many_answers_share_the_size_of_the_calls() -> None:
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
