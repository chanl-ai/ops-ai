"""What a follow-up turn is given from the reply before it, by failure mode: the skill it loaded is lost, so it loads
again; the records it read are lost, so it searches again; a failed call or the kernel's own tools are passed on as
reads; a large result is passed whole; a long input hides the answer, or is cut with room left for it."""

from __future__ import annotations

from typing import Any

from ops_agents.api.chat_history import READ_CHARS, compacted, history_entry, read_line
from ops_agents.api.child_runs import run_outcome
from ops_agents.graphs.agent_wrapper import _earlier  # pyright: ignore[reportPrivateUsage]
from ops_contracts.chat import ChatMessage, LoadedSkill, ToolCall
from ops_engine.store import RunRow


def call(name: str, output: Any, status: str = "success") -> ToolCall:
    return ToolCall(id=name, name=name, server="s", input={"q": "x"}, output=output, status=status, duration_ms=1)  # type: ignore[arg-type]


def test_a_reply_passes_on_its_skill_and_its_successful_reads_only() -> None:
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
            call("salesforce_get_record", {"Description": "x" * 5000}),
        ],
    )
    history = [{"role": "user", "content": "Log my meeting"}, history_entry(reply)]
    carried, reads = _earlier(history)
    assert carried == [{"skillId": "sk_opp", "version": 2, "name": "Salesforce opportunities", "matched": "log"}]
    assert len(reads) == 2 and "006EDU" in reads[0] and reads[0].startswith("salesforce_query")
    assert len(reads[1]) == READ_CHARS
    asked = ChatMessage(id="m1", role="user", content="hi", at="t", tool_calls=[call("salesforce_query", {"n": 1})])
    assert history_entry(asked) == {"role": "user", "content": "hi", "at": "t"}


def test_an_entry_carries_when_its_message_was_sent() -> None:
    # Without it the next turn cannot tell which workflow runs ended since the message before.
    asked = ChatMessage(id="m1", role="user", content="Start the report", at="2026-01-05T09:00:00Z")
    reply = ChatMessage(id="m2", role="assistant", content="Started.", at="2026-01-05T09:00:07Z")
    assert history_entry(asked)["at"] == asked.at
    assert history_entry(reply)["at"] == reply.at


def test_a_long_input_leaves_room_for_the_run_and_fills_the_line_when_the_answer_is_short() -> None:
    waiting = {"payload": {"kind": "approval", "step_id": "review_1"}}
    run = RunRow.model_construct(id="wfrun_1", workflow_id="monthly_report", status="waiting", waiting=waiting)
    started = read_line("workflow__monthly_report", {"letter": "x" * 5000}, run_outcome(run).output)
    assert "Do not start it again" in started and "wfrun_1" in started and len(started) <= READ_CHARS, started
    saved = read_line("save_note", {"text": "x" * 5000}, {"ok": True})
    assert saved.endswith('answered {"ok": true}') and len(saved) == READ_CHARS, saved


async def test_a_long_thread_reads_older_turns_as_one_summary_made_once_per_ten_messages() -> None:
    # Every turn of a long chat sent the whole thread, so long chats grew slower and costlier with each message.
    asked: list[str] = []

    async def summarize(text: str) -> str:
        asked.append(text)
        return f"summary of {text.count(chr(10)) + 1} messages"

    def thread(n: int) -> list[dict[str, Any]]:
        return [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i}", "reads": ["secret_key=abc"]}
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
