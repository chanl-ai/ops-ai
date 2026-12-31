"""A stored message as the next turn reads it: the text, and for a reply the skills it loaded and a line for each read
it made, so a follow-up keeps the skill and answers from the records already read instead of loading and reading again.
A document it wrote is passed on as the call it made, so the next reply makes its own and does not only say so.
A question the reply put on a card is an entry of its own.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

from ops_agent_kernel.ask import NAME as ASK_TOOL
from ops_agent_kernel.plan import from_part as plan_from_part
from ops_contracts.chat import ChatMessage, FormWidget, FormWidgetField
from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import json_object

# The kernel's own tools: presenting, loading a skill and searching are not reads of a system.
KERNEL_TOOLS = frozenset(
    {"present", "load_skill", "search_tools", "search_knowledge", "plan", "step_done", "exit", "switch_skill"}
    | {"ask_which_one"}
)
# The id of a reply's plan part (chat_threads.PLAN_PART).
PLAN_PART = "wp_plan"
# The names of the built-in tools that write a document: a chat is also about the documents these calls left.
WRITES_DOCUMENT = ("create_document", "edit_document")
# A document's call longer than this is sent again without its text, and so are the older ones once the calls sent
# whole reach the total: every later message would resend the documents' text.
EDIT_CHARS = 4_000
EDITS_CHARS = 12_000
# A read's line is cut here: enough for the ids and names a follow-up needs, never a whole result set.
READ_CHARS = 700
# The input keeps what the output leaves free of that, and at least this much. The output starts inside the line however
# long the input is: for a workflow whose run had not ended, that it is not to be started again and the run's id.
INPUT_CHARS = 200


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def read_line(name: str, given: Json, output: Any) -> str:
    answered = f" answered {json.dumps(output, ensure_ascii=False)}"
    left = max(READ_CHARS - len(name) - 1 - len(answered), INPUT_CHARS)
    return _cut(f"{name} {_cut(json.dumps(given, ensure_ascii=False), left)}{answered}", READ_CHARS)


def _short(call: Json) -> Json:
    """The call without what it wrote: which document and revision it left, and that the text is not here."""
    left = cast(Json, call["output"])
    return {**call, "input": {**left, "textLeftOut": "The text this call wrote was left out of this history."}}


def _size(call: Json) -> int:
    return len(json.dumps(call["input"], ensure_ascii=False))


def _edits(m: ChatMessage) -> list[Json]:
    """The calls that wrote a document. Of the result only which document and revision it left: its text is told with
    each message as it reads now."""
    calls: list[Json] = [
        {"name": c.name, "input": c.input, "output": {k: v for k, v in output.items() if k in ("id", "revision")}}
        for c in m.tool_calls or []
        if c.writes_document and c.status == "success" and (output := json_object(c.output))
    ]
    return [c if _size(c) <= EDIT_CHARS else _short(c) for c in calls]


def within_total(history: list[Json]) -> list[Json]:
    """`history` with its replayed calls held to EDITS_CHARS, the newest kept whole."""
    spent = 0
    held: list[Json] = []
    for entry in reversed(history):
        if not (edits := cast(list[Json], entry.get("edits") or [])):
            held.append(entry)
            continue
        calls: list[Json] = []
        for call in reversed(edits):
            spent += _size(call)
            calls.append(call if spent <= EDITS_CHARS else _short(call))
        held.append({**entry, "edits": [*reversed(calls)]})
    return held[::-1]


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
    return f"{_cut(asked, READ_CHARS)} {_cut(ended, READ_CHARS)}"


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


def history_entry(m: ChatMessage) -> Json:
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
    reads: JsonList = [
        read_line(c.name, c.input, c.output)
        for c in m.tool_calls or []
        if c.status == "success" and c.name not in KERNEL_TOOLS and not c.writes_document and c.output is not None
    ]
    if edits := _edits(m):
        entry["edits"] = [*edits]
    if reads:
        entry["reads"] = reads
    drawn = next((p for p in m.parts or [] if p.id == PLAN_PART), None)
    if drawn is not None and (left := plan_from_part(drawn.wire())) is not None:
        # A plan is a TypedDict of JSON values, stored on the history as it is.
        entry["plan"] = cast(Json, left)
    if m.skill_run is not None:
        entry["skillRun"] = m.skill_run.model_dump(mode="json", by_alias=True)
    return entry


# History compaction: past COMPACT_AFTER messages, the oldest whole tens are summarised into one first message and the
# rest are sent as they are; the summary is kept on the thread and made again only when ten more messages pass.
COMPACT_AFTER = 20
COMPACT_STEP = 10
SUMMARY_LEAD = "Summary of the earlier conversation:"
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
    summary is built from the messages' text only, never their reads, skills or plans."""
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
    return [{"role": "assistant", "content": f"{SUMMARY_LEAD} {text}"}, *history[upto:]], made
