"""The change a helper agent asks approval for, as the card and the Human Task of the turn that waits on it say it.

A turn that asked a helper pauses on its own call, the question to the helper. What a person approves is the helper's
call, so that one is shown: what it does in words, its app, every input by its label, and which agent asked for whom.
The inputs are part of the helper's steps, so only a reader who may open those (`may_open_helper`) is shown them, and
only they approve the change (`require_sight`)."""

from __future__ import annotations

from typing import TypedDict, cast

from ops_access import can
from ops_contracts.chat import ApprovalWidget, LabelValue, Risk
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object

from .auth import Principal, caller_of

# Where a drawn step (hitl_facade.drawn_step) holds the change, in its payload. Added as it is read, never stored.
CHANGE = "helperChange"
# On a task, the team whose agents.view opens the helper's steps. hitl_facade.as_seen_by takes it off.
HELPER_TEAM = "helperTeam"

NOT_SHOWN = "The values are not shown to you, because you may not open that agent's steps."
HIDDEN = "Some values are hidden from you."
NEEDS_SIGHT = "An approval needs sight of what it sends."
WHO_APPROVES = (
    f"{NEEDS_SIGHT} It can be approved by a person who may decide it and may view agents in the helper agent's "
    "team; an admin of that team can give that right."
)
# What a task holds of the change's inputs, as a reader without sight of them is sent it.
NO_VALUES: Json = {
    "actionFields": [],
    "amount": None,
    "currency": None,
    "options": None,
    "calls": None,
    "error": None,
    "proposal": "",
    "reasoning": [],
}


class HelperChange(TypedDict):
    by: str
    # The agent that asked the helper.
    asker: str
    team: str | None
    app: str
    risk: Risk
    # What the change does, without its inputs' values: every reader of the conversation is shown it.
    label: str
    consequence: str | None
    # Each input by its label; None where the reader is not known yet (`without_values`).
    fields: list[dict[str, str]] | None


def _open_helper(me: Principal, team: str | None) -> None:
    can(caller_of(me), "agents", "view", team=team, what="this agent's steps")


def may_open_helper(me: Principal, team: str | None) -> bool:
    """A helper's own steps: agents.view in the helper's team, on top of reading the thread that asked it. The trace
    route, the helper block's link and the values of a helper's change all ask this."""
    try:
        _open_helper(me, team)
    except Forbidden:
        return False
    return True


def helper_team(row: Json) -> tuple[bool, str | None]:
    """Whether the thread `row` is a helper agent's, and the team whose agents.view opens its steps."""
    meta = json_object(row.get("meta") or {})
    return bool(meta.get("calledBy")), cast(str | None, meta.get("agentTeamId") or row.get("team_id"))


def require_sight(me: Principal, row: Json) -> None:
    """Refuses an approval of a step of the thread `row` to someone who may not see what it sends: a helper agent's
    change, to who may not open the helper's steps. A rejection sends nothing and asks nothing here."""
    helper, team = helper_team(row)
    if not helper:
        return
    try:
        _open_helper(me, team)
    except Forbidden as refused:
        # The refusal of can() says who may view agents and names the helper's team; the reader is told who may approve.
        refused.message, refused.code, refused.details = WHO_APPROVES, Forbidden.code, None
        raise


def change_in(step: Json) -> HelperChange | None:
    """The change a drawn step holds; None for a turn's own call."""
    payload = step.get("payload")
    return cast("HelperChange | None", payload.get(CHANGE)) if isinstance(payload, dict) else None


def without_values(step: Json) -> Json:
    """A drawn step for a frame that is logged once and sent to several readers: each is shown the values as they read
    it (chat_frames.seen)."""
    change = change_in(step)
    if change is None:
        return step
    return {**step, "payload": {**cast(Json, step["payload"]), CHANGE: cast(Json, {**change, "fields": None})}}


def asked_for(change: HelperChange) -> str:
    return f"{change['by']} asks for this, for {change['asker']}."


def on_card(card: ApprovalWidget, change: HelperChange, *, opens: bool | None) -> ApprovalWidget:
    """`card`, drawn for the question to the helper, saying the helper's change. `opens`: whether the reader may open
    the helper's steps, None with no reader."""
    said = asked_for(change)
    if opens is False:
        said = f"{said} {NOT_SHOWN}"
        if card.state in ("pending", "awaiting_second"):
            said = f"{said} {WHO_APPROVES}"
    return card.model_copy(
        update={
            "title": change["label"],
            "app": change["app"],
            "tool_label": change["label"],
            "action": change["label"],
            "summary": said,
            "fields": [LabelValue(**row) for row in (change["fields"] or [])] if opens else [],
            "risk": change["risk"],
            "consequence": change["consequence"],
        }
    )


def on_task(change: HelperChange, agent_name: str) -> Json:
    """What a Human Task says of the helper's change in place of the question to the helper. The title is searched for
    every reader, so it holds no value. `agent_name`: the agent it is asked for, "" where the pause does not hold it."""
    label = change["label"]
    whom = f" for {agent_name}" if agent_name else ""
    return {
        "title": f"{label}{whom}, asked by {change['by']}",
        "actionTool": label,
        "actionLabel": label,
        "risk": change["risk"],
        "consequence": change["consequence"] or f"{label}.",
        "actionFields": [cast(Json, row) for row in change["fields"] or []],
        "evidence": [{"kind": "tool", "label": label, "detail": asked_for(change)}],
        HELPER_TEAM: change["team"],
    }
