"""A plan step or an approval card that waits, as a person reads it: who it waits for, and how a wait ended.
The wait ends as what it waits for does: an approval when it is decided, a question at the person's next message, and
an account (a sign-in, or which account to use) only once a later reply finished the step.

The kernel draws the step waiting and says what for (`ops_agent_kernel.plan`); it does not know who is asked. The one
who may decide a held call is known here, by the rule the decision route checks (`hitl_facade.check_thread_decider`):
the person who asked, or a reviewer of the conversation's team, narrowed to a role or to a helper's own reviewers. The
step and the card name the team only when that is the whole rule and the reader may read the task, which names it too;
in every other case they say "a reviewer"."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from ops_access.check import DEFAULT as ACCESS
from ops_agent_kernel import plan as planner
from ops_contracts.chat import ApprovalWidget, ChatMessage, WidgetPart
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import json_list, json_object

from ..store.graphs import StoredThread
from .auth import Principal, caller_of
from .chat_history import PLAN_PART
from .chat_threads import A_REVIEWER, THE_TEAM, owned_by
from .deps import Runtime
from .team_names import deciding_team

NEXT_REPLY = "continued in the next reply"


def _waits(row: Json) -> bool:
    return row.get(planner.ROW_WAITS) in planner.WAITS


async def _team(rt: Runtime, me: Principal, row: StoredThread) -> str:
    """The conversation's team by its name, to a reader who may read its tasks; `A_REVIEWER` to any other reader, and
    while the name cannot be read."""
    if not ACCESS.may(caller_of(me), "reviews", "view", team=row.team_id):
        return A_REVIEWER
    return (await deciding_team(rt, row.team_id) or {}).get("name") or A_REVIEWER


async def card_as_seen_by(rt: Runtime, me: Principal, row: StoredThread, card: ApprovalWidget) -> ApprovalWidget:
    """`card` with whom it waits for as `me` may read it."""
    if card.waiting_on != THE_TEAM:
        return card
    return card.model_copy(update={"waiting_on": await _team(rt, me, row)})


async def _words(rt: Runtime, me: Principal, row: StoredThread, step: Json, asked: bool) -> str:
    if step[planner.ROW_WAITS] != planner.APPROVAL:
        return "waiting for you" if asked else "waiting for the person who asked"
    decider = json_object(step.get(planner.ROW_DECIDER))
    if decider.get("asker"):
        return "waiting for your approval" if asked else "waiting for the person who asked to approve"
    who = await _team(rt, me, row) if "team" in decider else A_REVIEWER
    return f"waiting for {who} to approve"


def _rows(part: WidgetPart) -> list[Json]:
    return [json_object(s) for s in json_list(part.data)] if part.id == PLAN_PART else []


def _drawn_later(step: Json, later: Sequence[ChatMessage]) -> list[str]:
    """The states the replies after this one drew the same step in, in order."""
    rows = [r for m in later for p in m.parts or [] for r in _rows(p)]
    return [str(r.get("state")) for r in rows if planner.bare_title(r) == planner.bare_title(step)]


def _wait_over(step: Json, later: Sequence[ChatMessage]) -> bool:
    """Whether what the step waited for came after its message. An approval says so itself, on the stored step."""
    if step[planner.ROW_WAITS] == planner.ANSWER:
        return any(m.role == "user" for m in later)
    return step[planner.ROW_WAITS] == planner.ACCOUNT and planner.SHOWN["done"] in _drawn_later(step, later)


async def part_as_seen_by(
    rt: Runtime, me: Principal, row: StoredThread, part: WidgetPart, *, later: Sequence[ChatMessage] = ()
) -> WidgetPart:
    """The plan part as `me` reads it, with the messages after its own (`later`), which tell how a wait ended."""
    steps = _rows(part)
    approved = f": {planner.APPROVED}"
    # The approved call runs in the next reply: when the step failed there, its earlier message does not say done.
    failed = [
        s
        for s in steps
        if str(s.get("title") or "").endswith(approved)
        and s.get("state") == planner.SHOWN["done"]
        and _drawn_later(s, later)[:1] == [planner.SHOWN["blocked"]]
    ]
    if not failed and not any(_waits(s) for s in steps):
        return part
    asked = owned_by(json_object(row.meta), me)
    rows: JsonList = []
    for step in steps:
        if step in failed:
            rows.append({**step, "state": planner.SHOWN["blocked"]})
        elif not _waits(step):
            rows.append(step)
        elif _wait_over(step, later):
            rows.append(planner.waited_row(step, planner.SHOWN["done"], NEXT_REPLY))
        else:
            words = await _words(rt, me, row, step, asked)
            shown = planner.waiting_row(step, str(step[planner.ROW_WAITS]), words)
            rows.append({k: v for k, v in shown.items() if k not in planner.SERVER_KEYS})
    return part.model_copy(update={"data": cast(JsonValue, rows)})


async def message_as_seen_by[M: ChatMessage](
    rt: Runtime, me: Principal, row: StoredThread, message: M, *, later: Sequence[ChatMessage] = ()
) -> M:
    """`message` with its approval cards (`card_as_seen_by`) and its plan (`part_as_seen_by`) as `me` reads them."""
    if message.widgets:
        widgets = [
            await card_as_seen_by(rt, me, row, w) if isinstance(w, ApprovalWidget) else w for w in message.widgets
        ]
        message = message.model_copy(update={"widgets": widgets})
    if not any(p.id == PLAN_PART for p in message.parts or []):
        return message
    parts = [await part_as_seen_by(rt, me, row, p, later=later) for p in message.parts or []]
    return message.model_copy(update={"parts": parts})
