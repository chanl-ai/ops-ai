"""A plan step that waits, as a person reads it: who it waits for, and how the wait ended.

The kernel draws the step waiting and says what for (`ops_agent_kernel.plan`); it does not know who is asked. The one
who may decide a held call is known here, by the rule the decision route checks (`hitl_facade.check_thread_decider`):
the person who asked, or a reviewer of the conversation's team, narrowed to a role or to a helper's own reviewers. A
step names the team only when that is the whole rule, the card says no other name, and the reader may read the task,
which names it too; in every other case it says "a reviewer"."""

from __future__ import annotations

from typing import cast

from ops_access.check import DEFAULT as ACCESS
from ops_agent_kernel import plan as planner
from ops_contracts.chat import ChatMessage, WidgetPart
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import json_list, json_object

from ..store.graphs import StoredThread
from .auth import Principal, caller_of
from .chat_history import PLAN_PART
from .chat_threads import owned_by
from .deps import Runtime
from .team_names import deciding_team

A_REVIEWER = "a reviewer"
NEXT_REPLY = "continued in the next reply"


def _waits(row: Json) -> bool:
    return row.get(planner.ROW_WAITS) in planner.WAITS


async def _words(rt: Runtime, me: Principal, row: StoredThread, step: Json, asked: bool) -> str:
    if step[planner.ROW_WAITS] == planner.ANSWER:
        return "waiting for you" if asked else "waiting for the person who asked"
    decider = json_object(step.get(planner.ROW_DECIDER))
    if decider.get("asker"):
        return "waiting for your approval" if asked else "waiting for the person who asked to approve"
    name = None
    if "team" in decider and ACCESS.may(caller_of(me), "reviews", "view", team=row.team_id):
        name = (await deciding_team(rt, row.team_id) or {}).get("name")
        said = str(decider["team"] or "")
        name = name if name and said.casefold() in ("", name.casefold()) else None
    return f"waiting for {name or A_REVIEWER} to approve"


async def part_as_seen_by(
    rt: Runtime, me: Principal, row: StoredThread, part: WidgetPart, *, followed: bool = False
) -> WidgetPart:
    """The plan part as `me` reads it. `followed`: a later message exists, so a question it waited on was answered."""
    steps = [json_object(s) for s in json_list(part.data)] if part.id == PLAN_PART else []
    if not any(_waits(s) for s in steps):
        return part
    asked = owned_by(json_object(row.meta), me)
    rows: JsonList = []
    for step in steps:
        if not _waits(step):
            rows.append(step)
        elif followed and step[planner.ROW_WAITS] == planner.ANSWER:
            rows.append(planner.waited_row(step, "done", NEXT_REPLY))
        else:
            words = await _words(rt, me, row, step, asked)
            shown = planner.waiting_row(step, str(step[planner.ROW_WAITS]), words)
            rows.append({k: v for k, v in shown.items() if k != planner.ROW_DECIDER})
    return part.model_copy(update={"data": cast(JsonValue, rows)})


async def message_as_seen_by[M: ChatMessage](
    rt: Runtime, me: Principal, row: StoredThread, message: M, *, followed: bool = False
) -> M:
    """`message` with its plan as `me` reads it (`part_as_seen_by`)."""
    if not any(p.id == PLAN_PART for p in message.parts or []):
        return message
    parts = [await part_as_seen_by(rt, me, row, p, followed=followed) for p in message.parts or []]
    return message.model_copy(update={"parts": parts})
