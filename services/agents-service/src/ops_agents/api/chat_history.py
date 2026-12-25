"""A stored message as the next turn reads it: the text, and for a reply the skills it loaded and a line for each read
it made, so a follow-up keeps the skill and answers from the records already read instead of loading and reading again;
and the calls whose run had not ended that its plan or its skill waits on, so the follow-up reads those runs again.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

from ops_agent_kernel.plan import from_part as plan_from_part
from ops_contracts.chat import ChatMessage
from ops_service_kit.http import Json, JsonList

# The kernel's own tools: presenting, loading a skill and searching are not reads of a system.
KERNEL_TOOLS = frozenset(
    {"present", "load_skill", "search_tools", "search_knowledge", "plan", "step_done", "exit", "switch_skill"}
)
# The id of a reply's plan part (chat_threads.PLAN_PART).
PLAN_PART = "wp_plan"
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


def history_entry(m: ChatMessage) -> Json:
    entry: Json = {"role": m.role, "content": m.content}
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
    reads: JsonList = [
        read_line(c.name, c.input, c.output)
        for c in m.tool_calls or []
        if c.status == "success" and c.name not in KERNEL_TOOLS and c.output is not None
    ]
    if reads:
        entry["reads"] = reads
    drawn = next((p for p in m.parts or [] if p.id == PLAN_PART), None)
    if drawn is not None and (left := plan_from_part(drawn.wire())) is not None:
        # A plan is a TypedDict of JSON values, stored on the history as it is.
        entry["plan"] = cast(Json, left)
    if m.skill_run is not None:
        entry["skillRun"] = m.skill_run.model_dump(mode="json", by_alias=True)
    if runs := held_calls(entry):
        entry["runs"] = runs
    return entry


def held_calls(entry: Json) -> JsonList:
    """The calls a reply's open plan and its running skill wait on (each a `HeldCall` as stored), once each: the runs
    the next turn reads again before it goes on."""
    plan = cast(Json, entry.get("plan") or {})
    running = cast(Json, cast(Json, entry.get("skillRun") or {}).get("running") or {})
    held = [h for h in (plan.get("held"), running.get("held")) if isinstance(h, dict)]
    return list({str(h.get("callId")): h for h in held}.values())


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
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in history[:upto] if m.get("content"))
        text = (await summarize(transcript)).strip()
        made = {"upto": upto, "text": text}
    return [{"role": "assistant", "content": f"{SUMMARY_LEAD} {text}"}, *history[upto:]], made
