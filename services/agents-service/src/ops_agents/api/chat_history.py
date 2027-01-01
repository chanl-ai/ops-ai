"""A stored message as the next turn reads it: the text, and for a reply the skills it loaded, the tool calls it made
with their results, or how they ended without one, and the sources it cited, so a follow-up knows what was looked up
and answers from it instead of loading and reading again. A document it wrote is passed on as the call it made, so the
next reply makes its own and does not only say so. A question the reply put on a card is an entry of its own."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, cast

from ops_agent_kernel.ask import NAME as ASK_TOOL
from ops_agent_kernel.ask import SERVER as KERNEL
from ops_agent_kernel.contract import DECLINED, MAY_BE_MADE, NOT_MADE, NOT_SENT, RESULT_LEFT_OUT
from ops_agent_kernel.kernel import SEARCH_KNOWLEDGE
from ops_agent_kernel.plan import from_part as plan_from_part
from ops_agent_kernel.tool_runner import MASKED_VALUE
from ops_agent_kernel.turn_state import UNGRANTED
from ops_agents.activities.gateway import REFUSED_UNSENT
from ops_agents.graphs.handovers import SERVER as HANDOVERS
from ops_contracts.chat import ChatMessage, FormWidget, FormWidgetField, ToolCall
from ops_contracts.skill_run import hands_to_agent
from ops_engine.journal import definitely_not_done, error_of, never_sent
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import json_object

from .error_words import app_name, refused, words_of

if TYPE_CHECKING:
    from .chat_threads import MessageDraft

# The kernel's own tools and the question of graphs/which_one.py: what they did reaches the next turn another way (the
# text, the skills, the plan) or not at all.
KERNEL_TOOLS = frozenset(
    {"present", "load_skill", "search_tools", "plan", "step_done", "exit", "switch_skill", "ask_which_one"}
)
# The id of a reply's plan part (chat_threads.PLAN_PART).
PLAN_PART = "wp_plan"
# The names of the built-in tools that write a document: a chat is also about the documents these calls left.
WRITES_DOCUMENT = ("create_document", "edit_document")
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


# What refuses a call before it reaches a system: such a call, when it failed, did nothing a later message could deny.
NO_SYSTEM = frozenset({KERNEL, UNGRANTED, HANDOVERS})
# The end of the line of a call held back for a hidden value; its start names the inputs.
HIDDEN_VALUE = MASKED_VALUE.partition("{names}")[2]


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
    """The result in `room` characters: one with passages keeps the first of them, or the start of the first, so they
    can still be cited and are not read as a system's record; any other result keeps the start of its text."""
    if len(_text(output)) <= room:
        return output
    found = output.get("passages") if isinstance(output, dict) else None
    if isinstance(output, dict) and isinstance(found, list) and found:
        kept: JsonList = []
        for p in found:
            if len(_text({**output, "passages": [*kept, p]})) > room:
                break
            kept.append(p)
        if kept:
            return {**output, "passages": kept}
        if isinstance(first := found[0], dict) and isinstance(whole := first.get("text"), str):
            over = len(_text({**output, "passages": [first]})) - room
            if len(whole) > over:
                return {**output, "passages": [{**first, "text": _cut(whole, len(whole) - over)}]}
        return RESULT_LEFT_OUT
    return _cut(_text(output), room)


def _declined_there(name: str, output: JsonValue) -> Json | None:
    """What a call of another agent says of a change a person declined there (agent_calls.DECLINED_THERE)."""
    said = output.get("declined") if hands_to_agent(name) and isinstance(output, dict) else None
    return {"declined": said} if said else None


def _shortened(call: Json, room: int) -> Json:
    """The one place that says what is kept of a call too long to send whole: its name, its input cut, and `room`
    characters of its result, or with no room a line saying the result is left out."""
    if call.get("wroteDocument"):
        # Which document and revision it left stays, and that its text is not here.
        left_out = "The text this call wrote was left out of this history."
        return {**call, "input": {**cast(Json, call["output"]), "textLeftOut": left_out}}
    given = _short_input(cast(Json, call["input"]))
    if isinstance(said := call["output"], str) and said.startswith((DECLINED, NOT_MADE, NOT_SENT, MAY_BE_MADE)):
        # Without these words it would read as a call that ran.
        return {**call, "input": given, "output": _cut(said, INPUT_CHARS)}
    left = room - len(_text(given))
    left_out = _declined_there(str(call["name"]), call["output"]) or RESULT_LEFT_OUT
    return {**call, "input": given, "output": _short_output(call["output"], left) if left > 0 else left_out}


def _no_result(c: ToolCall) -> str:
    """What stands for the result of a call that failed or was left running: whether it surely did nothing, and why, in
    our own words. The other system's words are never in it. An end nobody can tell counts as a change that may have
    been made."""
    stored = json_object(c.output)
    err = json_object(error_of(stored))
    err = {**err, "code": str(err.get("code") or "").upper()}
    if definitely_not_done(err):
        words, app = words_of(c.output), c.server or app_name(c.name, json_object(err.get("details")))
        why = f"{app} refused it" if refused(err) or words is None else words.what.format(app=app)
        # The gateway names a side only for a call it went on to make, once it had found no earlier send of it. An error
        # with none may be its own check of the call, which comes before that.
        looked = refused(err) or never_sent(err) or err.get("side") is not None
        return f"{NOT_MADE if looked else NOT_SENT} Why: {why}."
    # The words "Not run" prove nothing: they also close a call that was out when its reply ended, and one whose
    # workflow had already started. The kernel's own line for a hidden value does: such a call is never sent.
    if str(stored.get("error")).endswith(HIDDEN_VALUE):
        return NOT_MADE
    return NOT_SENT if str(stored.get("code") or "").upper() in REFUSED_UNSENT else MAY_BE_MADE


def _replayed(c: ToolCall, approved: frozenset[str] = frozenset()) -> Json | None:
    """A stored call as later turns are sent it, or None for one they are not: a kernel tool's, one that waits, the wait
    of one decided since, a repeat answered from the call before it, and a search or a call of no system that failed.
    Any other that failed says how it ended (`_no_result`), but one of an agent that had a change declined is sent as it
    is stored. One whose id is in `approved` says so (`approved`), so the model is told with its result; that agent's
    does not, since an approval there was of another change."""
    if c.status == "waiting" or c.name in KERNEL_TOOLS or c.output == AWAITING_APPROVAL:
        return None
    if isinstance(c.output, dict) and "repeatOf" in c.output:
        return None
    declined = c.status == "failed" and _declined_there(c.name, c.output) is not None
    wrote = bool(c.writes_document) and c.status == "success"
    if wrote:
        # Only which document and revision it left: its text is told with each message as it reads now.
        output = {k: v for k, v in json_object(c.output).items() if k in ("id", "revision")} or None
    elif c.status == "success" or declined:
        output = c.output
    else:
        output = None if c.server in NO_SYSTEM or c.name == SEARCH_KNOWLEDGE else _no_result(c)
    if output is None:
        return None
    call: Json = {"name": c.name, "input": c.input, "output": output}
    if c.id in approved and not declined:
        call["approved"] = True
    if wrote:
        call["wroteDocument"] = True
    return call if _size(call) <= CALL_CHARS else _shortened(call, CALL_CHARS)


def approved_calls(transcript: Sequence[ChatMessage]) -> list[frozenset[str]]:
    """For each message, the ids of its calls a person approved: each waited in a reply before it, where the wait reads
    as run once it is approved (chat_threads), and ran under the same id in a reply that went on from there. The
    person's next message ends that, since a later call may have the same id. A call whose wait is not among the
    messages is not in it: nothing is said of a review that is not on record."""
    out: list[frozenset[str]] = []
    waited: frozenset[str] = frozenset()
    for m in transcript:
        if m.role == "user":
            waited = frozenset()
        out.append(waited)
        waited |= {c.id for c in m.tool_calls or [] if c.output == AWAITING_APPROVAL and c.status == "success"}
    return out


def within_limit(history: list[Json]) -> list[Json]:
    """The history with its newest calls whole and, once CALLS_CHARS are used, the older ones shortened, so a long
    conversation still says what was looked up; once those use as much again, the calls before them are left out,
    save one that wrote a document: a reply shown without it reads as if words alone had changed the document. The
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
            if short >= 0 or call.get("wroteDocument"):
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


def _ended(text: str) -> str:
    return text if text.endswith((".", "?", "!")) else f"{text}."


def _named(label: str, said: str) -> str:
    return f"{label} {said}" if label.endswith("?") else f"{label}: {said}"


def _offered(field: FormWidgetField) -> str:
    """A field of a question card with its choices: "Day: Thursday or Friday." """
    *first, last = (["Yes", "No"] if field.type == "boolean" else field.options) or [""]
    choices = f"{', '.join(first)} or {last}" if first else last
    return _ended(_named(field.label, choices) if choices else field.label)


def _question_said(card: FormWidget) -> str:
    """The question with its choices, then the person's answers, each cut on its own so that long choices never hide
    the answers."""
    asked = " ".join([f"On a card I asked: {_ended(card.description)}", *(_offered(f) for f in card.fields)])
    ended = "Not answered on the card."
    if card.state == "submitted":
        given = card.values or {}
        # Several picks are kept one on a line.
        filled = [
            _ended(_named(f.label, ", ".join(given[f.key].split("\n")) if f.type == "multi" else given[f.key]))
            for f in card.fields
            if given.get(f.key)
        ]
        ended = " ".join(["Answered:", *(filled or ["nothing filled in."])])
    return f"{_cut(asked, INPUT_CHARS)} {_cut(ended, INPUT_CHARS)}"


def with_questions(history: list[Json]) -> list[Json]:
    """`history` with each card's question as something the agent said, before the reply that asked it, so the reply
    stays the last thing said. Done after a long chat is summarised: a question is not a message of the chat, and
    counted as one it would have a short interview summarised."""
    out: list[Json] = []
    for entry in history:
        said = {**entry}
        if (asked := said.pop("asked", None)) is not None:
            out.append({"role": "assistant", "content": asked, "at": entry["at"]})
        out.append(said)
    return out


def history_entry(m: ChatMessage, bases: Sequence[str] = (), approved: frozenset[str] = frozenset()) -> Json:
    """`bases`: those the turn that wrote `m` could search beside its question. `approved`: those of `approved_calls`
    for `m`."""
    # `at`: when it was sent, so the next turn reads the runs that ended since the message before.
    entry: Json = {"role": m.role, "content": m.content, "at": m.at}
    if m.role != "assistant":
        return entry
    if m.question is not None:
        # By id and number only: a label is the document's own text, which is not the assistant's words.
        choices = " ".join(
            f"{n}) {c.document_id}" + (f" part {c.piece_id}" if c.piece_id else "")
            for n, c in enumerate(m.question.choices, 1)
        )
        said = f"You asked: {m.question.text} The choices: {choices}"
        entry["content"] = f"{m.content}\n{said}".strip()
    if cards := [w for w in m.widgets or [] if isinstance(w, FormWidget) and w.tool == ASK_TOOL]:
        entry["asked"] = "\n".join(_question_said(c) for c in cards)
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
        entry = history_entry(m, m.searched_bases, approved[i])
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
        said = ((m["role"], m.get(part)) for m in history[:upto] for part in ("asked", "content"))
        transcript = "\n".join(f"{role}: {text}" for role, text in said if text)
        text = (await summarize(transcript)).strip()
        made = {"upto": upto, "text": text}
    calls = [
        c
        for m in history[:upto]
        for c in cast(list[Json], m.get("calls") or [])
        if not str(c["output"]).startswith((DECLINED, NOT_MADE, NOT_SENT, MAY_BE_MADE))
    ]
    used = ", ".join(dict.fromkeys(str(c["name"]) for c in calls))
    summary = f"{SUMMARY_LEAD} {text}" + (f"\n{SUMMARY_TOOLS} {used}." if used else "")
    return [{"role": "assistant", "content": summary}, *history[upto:]], made
