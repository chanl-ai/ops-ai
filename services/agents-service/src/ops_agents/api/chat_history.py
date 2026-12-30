"""A stored message as the next turn reads it: the text, and for a reply the skills it loaded, the tool calls it made
with their results and the sources it cited, so a follow-up knows what was looked up and answers from it instead of
loading and reading again."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, cast

from ops_agent_kernel.kernel import SEARCH_KNOWLEDGE
from ops_agent_kernel.plan import from_part as plan_from_part
from ops_contracts.chat import ChatMessage, ToolCall
from ops_service_kit.http import Json, JsonList, JsonValue

if TYPE_CHECKING:
    from .chat_threads import MessageDraft

# The kernel's own tools: what they did reaches the next turn another way (the text, the skills, the plan) or not at
# all.
KERNEL_TOOLS = frozenset({"present", "load_skill", "search_tools", "plan", "step_done", "exit", "switch_skill"})
# The id of a reply's plan part (chat_threads.PLAN_PART).
PLAN_PART = "wp_plan"
# What is kept of a source a reply cited, for the next turn to number it, show it and cite it again.
SOURCE = {"n", "document_id", "title", "section", "page", "piece_number", "version", "snippet", "file_id"}
# What a call that waits for a person holds in place of a result (chat_threads.py). Once decided, the reply that goes on
# holds the call with what it returned, so this one is not sent again.
AWAITING_APPROVAL: Json = {"status": "awaiting_approval"}
# The most a turn is sent of earlier calls, in characters of their inputs and results together: of one call, of all the
# conversation's newest calls, kept whole, and again of the shortened ones before them. The passages found beside the
# earlier questions share the second.
CALL_CHARS = 4_000
CALLS_CHARS = 12_000
# In a shortened call a text value of the input is cut here, and the whole input is held to INPUT_CHARS.
VALUE_CHARS = 200
INPUT_CHARS = 1_000
LEFT_OUT = (
    "This call ran earlier in the conversation; its result is left out here. Look the data up again if you need it, "
    "and never repeat a change."
)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _size(call: Json) -> int:
    return len(_text(call["input"])) + len(_text(call["output"]))


def _short_value(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return _cut(value, VALUE_CHARS)
    if isinstance(value, list):
        return [_short_value(v) for v in value]
    return {k: _short_value(v) for k, v in value.items()} if isinstance(value, dict) else value


def _short_input(given: Json) -> Json:
    """The input with its long texts cut, and only the first of its fields that fit: still an object, as a call's input
    has to be."""
    kept: Json = {}
    for name, value in given.items():
        if len(_text(kept | {name: _short_value(value)})) > INPUT_CHARS:
            break
        kept[name] = _short_value(value)
    return kept


def _short_output(output: JsonValue, room: int) -> JsonValue:
    """The result in `room` characters: a search keeps its first passages, so they can still be cited, and any other
    result the start of its text."""
    if len(_text(output)) <= room:
        return output
    found = output.get("passages") if isinstance(output, dict) else None
    if isinstance(output, dict) and isinstance(found, list):
        kept: JsonList = []
        for p in found:
            if len(_text({**output, "passages": [*kept, p]})) > room:
                break
            kept.append(p)
        if kept:
            return {**output, "passages": kept}
    return _cut(_text(output), room)


def _shortened(call: Json, room: int) -> Json:
    """The one place that says what is kept of a call too long to send whole: its name, its input cut, and `room`
    characters of its result, or with no room a line saying the result is left out."""
    given = _short_input(cast(Json, call["input"]))
    left = room - len(_text(given))
    return {**call, "input": given, "output": _short_output(call["output"], left) if left > 0 else LEFT_OUT}


def _replayed(c: ToolCall, approved: frozenset[str] = frozenset()) -> Json | None:
    """A stored call as later turns are sent it, or None for one they are not: a kernel tool's, one that did not succeed
    or has no result (refused, failed, waiting, stopped), the wait of one decided since, and a repeat answered from the
    call before it. One whose id is in `approved` says so (`approved`), so the model is told with its result."""
    if c.status != "success" or c.name in KERNEL_TOOLS or c.output is None:
        return None
    if c.output == AWAITING_APPROVAL or (isinstance(c.output, dict) and "repeatOf" in c.output):
        return None
    call: Json = {"name": c.name, "input": c.input, "output": c.output}
    if c.id in approved:
        call["approved"] = True
    return call if _size(call) <= CALL_CHARS else _shortened(call, CALL_CHARS)


def approved_calls(transcript: Sequence[ChatMessage]) -> frozenset[str]:
    """The ids of the calls a person approved: each waited in one reply, where the wait reads as run once it is
    approved (chat_threads), and ran under the same id in the reply that went on. A call whose wait is not among the
    messages is not in it: nothing is said of a review that is not on record."""
    return frozenset(
        c.id for m in transcript for c in m.tool_calls or [] if c.output == AWAITING_APPROVAL and c.status == "success"
    )


def within_limit(history: list[Json]) -> list[Json]:
    """The history with its newest calls whole and, once CALLS_CHARS are used, the older ones shortened, so a long
    conversation still says what was looked up; once those use as much again, the calls before them are left out. The
    passages found beside a question are sent whole or, once CALLS_CHARS are used, not at all."""
    left = short = CALLS_CHARS
    out: list[Json] = []
    for entry in reversed(history):
        calls: JsonList = []
        for call in reversed(cast(list[Json], entry.get("calls") or [])):
            if _size(call) <= left:
                left -= _size(call)
                calls.append(call)
                continue
            left = 0
            brief = min(call, _shortened(call, 0), key=_size)
            short -= _size(brief)
            if short >= 0:
                calls.append(brief)
        # An entry goes out with the calls kept here and no others: with none kept, it has none.
        kept: Json = {k: v for k, v in entry.items() if k != "calls"}
        if calls:
            kept["calls"] = calls[::-1]
        if "knowledgeBaseIds" in kept:
            left = max(0, left - len(_text(kept["sources"])))
            if not left:
                del kept["knowledgeBaseIds"]
        out.append(kept)
    return out[::-1]


def _searched(c: ToolCall) -> bool:
    return c.name == SEARCH_KNOWLEDGE or (isinstance(c.output, dict) and bool(c.output.get("passages")))


def history_entry(m: ChatMessage, bases: Sequence[str] = (), approved: frozenset[str] = frozenset()) -> Json:
    """`bases`: those the turn that wrote `m` could search beside its question. `approved`: the conversation's
    `approved_calls`."""
    # `at`: when it was sent, so the next turn reads the runs that ended since the message before.
    entry: Json = {"role": m.role, "content": m.content, "at": m.at}
    if m.role != "assistant":
        return entry
    if m.skills:
        skills: JsonList = []
        for s in m.skills:
            skill: Json = {"skillId": s.skill_id, "version": s.version, "name": s.name, "matched": s.matched}
            if s.part:
                skill["part"] = s.part
            if s.how:
                skill["how"] = s.how
            if s.inputs:
                skill["inputs"] = {**s.inputs}
            skills.append(skill)
        entry["skills"] = skills
    if calls := [call for c in m.tool_calls or [] if (call := _replayed(c, approved)) is not None]:
        entry["calls"] = [*calls]
    if m.citations:
        entry["sources"] = [
            c.model_dump(mode="json", by_alias=True, include=SOURCE, exclude_none=True) for c in m.citations
        ]
        # A source does not say what found it, so a reply that also searched by a call names no bases: that search may
        # have run on others, and its own call carries what it found. The key is one a person who may not read
        # knowledge is never shown (chat_threads.KB_KEYS).
        if bases and not any(_searched(c) for c in m.tool_calls or []):
            entry["knowledgeBaseIds"] = [*bases]
    drawn = next((p for p in m.parts or [] if p.id == PLAN_PART), None)
    if drawn is not None and (left := plan_from_part(drawn.wire())) is not None:
        # A plan is a TypedDict of JSON values, stored on the history as it is.
        entry["plan"] = cast(Json, left)
    if m.skill_run is not None:
        entry["skillRun"] = m.skill_run.model_dump(mode="json", by_alias=True)
    return entry


def history_for(agent_id: str, transcript: Sequence[MessageDraft]) -> list[Json]:
    """The conversation as `agent_id` is sent it. Up to the last reply another agent wrote, only what was said: what
    was looked up before a switch was found with another agent's tools and bases. A reply that goes on after a review
    names the agent of the reply that paused (chat_threads)."""
    switched = max((i for i, m in enumerate(transcript) if m.agent_id and m.agent_id != agent_id), default=-1)
    approved = approved_calls(transcript)
    out: list[Json] = []
    for i, m in enumerate(transcript):
        entry = history_entry(m, m.searched_bases, approved)
        if i <= switched:
            # Its sources stay: they take the numbers out of a text whose passages are not sent.
            entry.pop("calls", None)
            entry.pop("knowledgeBaseIds", None)
        out.append(entry)
    return out


# History compaction: past COMPACT_AFTER messages, the oldest whole tens are summarised into one first message and the
# rest are sent as they are; the summary is kept on the thread and made again only when ten more messages pass.
COMPACT_AFTER = 20
COMPACT_STEP = 10
SUMMARY_LEAD = "Summary of the earlier conversation:"
SUMMARY_TOOLS = "Tools the assistant used in it:"
SUMMARY_PROMPT = (
    "Summarise this conversation for the assistant that continues it: who asked what, what was found and decided, "
    "and what is still open, in at most 200 words of plain sentences. Keep names and figures; leave out ids, links "
    "and anything about how the tools were called."
)


async def compacted(
    history: list[Json],
    held: Json | None,
    summarize: Callable[[str], Awaitable[str]],
) -> tuple[list[Json], Json | None]:
    """The history the turn reads, and the summary to keep on the thread when a new one was made (None otherwise). The
    summary is built from the messages' text only, never their calls, skills or plans; the names of the tools used in
    that part are added to it as they are stored, so a later question about them is not denied."""
    if len(history) <= COMPACT_AFTER:
        return history, None
    upto = (len(history) - COMPACT_STEP) // COMPACT_STEP * COMPACT_STEP
    made: Json | None = None
    if held is not None and held.get("upto") == upto and held.get("text"):
        text = str(held["text"])
    else:
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in history[:upto] if m.get("content"))
        text = (await summarize(transcript)).strip()
        made = {"upto": upto, "text": text}
    calls = [c for m in history[:upto] for c in cast(list[Json], m.get("calls") or [])]
    used = ", ".join(dict.fromkeys(str(c["name"]) for c in calls))
    summary = f"{SUMMARY_LEAD} {text}" + (f"\n{SUMMARY_TOOLS} {used}." if used else "")
    return [{"role": "assistant", "content": summary}, *history[upto:]], made
