"""The built-in `plan` tool: the model's checklist for an ask that takes more than one lookup, kept current as it works.

Each call sends the whole list (title, one to seven steps, each todo, doing, done, blocked or skipped). The checks
keep it honest: one step doing or blocked at most, a step never moves back, a done step's title never changes, and the
plan is replaced (`replan`) at most twice a turn. A refused call returns the rule and leaves the plan on screen as it
was. The plan is drawn in the existing `steps` shape, one part per turn that each call redraws; once every step is done
or skipped its title reads "Did N steps". Titles and notes are masked as reply text is.
"""

from __future__ import annotations

from typing import Any, TypeGuard

from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import json_list, json_object

from .pii import mask
from .types import Plan, PlanStep, ToolGrant

NAME = "plan"
SERVER = "kernel"
STATUSES = ("todo", "doing", "done", "blocked", "skipped")
# The order a step moves in; blocked sits beside doing, as a paused step goes on from where it stopped.
RANK = {"todo": 0, "doing": 1, "blocked": 1, "done": 2, "skipped": 2}
FINISHED = ("done", "skipped")
MIN_STEPS, MAX_STEPS = 1, 7
MAX_REPLANS = 2
TITLE_CHARS = 120
# The steps shape's states (console lib/types/widgets.ts StepState).
SHOWN = {"todo": "pending", "doing": "running", "done": "done", "blocked": "failed", "skipped": "done"}
SKIPPED = " (skipped)"
# Why the kernel blocks a step, drawn after its title: the turn stopped for the person, or the step's run failed.
FOR_YOU, FOR_APPROVAL = "waiting for you", "waiting for your approval"
RUN_FAILED, RUN_CANCELLED = "its run failed", "its run was cancelled"
RUN_ENDINGS = (RUN_FAILED, RUN_CANCELLED)
PAUSES = (FOR_YOU, FOR_APPROVAL, *RUN_ENDINGS)
# The steps shape's row key for the runs a step started: the ids of rows the tool's owner keeps (a workflow's runs).
RUN_IDS = "runIds"

GRANT = ToolGrant(
    NAME,
    SERVER,
    "Keep a short checklist the person sees while you work, for an ask that needs a chain of lookups (a later one "
    "depends on an earlier result), more than one app, or a change. Never for one lookup or reads that answer one "
    "question together. A change always needs one: no tool that changes data runs before it. Send the whole list "
    "every time: a title, why, and 1 to 7 steps, each {title, status, note?} with "
    "status todo, doing, done, blocked or skipped, the first one doing. Send it once, in the same step as the "
    "first step's reads, never alone: it then ticks itself as each step's reads come back and your answer finishes "
    "it, so you never call plan again.",
    "read",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "steps": {
                "type": "array",
                "minItems": MIN_STEPS,
                "maxItems": MAX_STEPS,
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "note": {"type": "string"},
                    },
                    "required": ["title", "status"],
                },
            },
            "replan": {"type": "boolean"},
            # Names the turn's plan mode (modes.py); the person sees it in the trace, the model never reads it back.
            "why": {"type": "string", "maxLength": 200, "description": "In one sentence, why this ask needs a plan"},
        },
        "required": ["title", "steps", "why"],
    },
)


def _text(value: Any) -> str:
    return mask(str(value or "").strip())[:TITLE_CHARS]


def given(arguments: Json) -> tuple[Plan | None, str | None]:
    """The plan the call sends, cleaned and masked, or why its shape is refused."""
    raw = arguments.get("steps")
    if not isinstance(raw, list) or not MIN_STEPS <= len(raw) <= MAX_STEPS:
        return None, f"A plan has {MIN_STEPS} to {MAX_STEPS} steps."
    steps: list[PlanStep] = []
    for s in raw:
        step = json_object(s)
        status = str(step.get("status") or "")
        if not step.get("title") or status not in STATUSES:
            return None, f"Each step is {{title, status}} with status one of {', '.join(STATUSES)}."
        clean: PlanStep = {"title": _text(step["title"]), "status": status}
        if step.get("note"):
            clean["note"] = _text(step["note"])
        steps.append(clean)
    return {"title": _text(arguments.get("title")) or "Plan", "steps": steps}, None


def stored(value: object) -> TypeGuard[Plan]:
    """Whether a plan read back from a stored reply has the plan's shape (a title, and steps each with a title and a
    status). Checked in place, never copied, so the plan goes on exactly as it was written."""
    plan = json_object(value)
    steps = plan.get("steps")
    return (
        isinstance(value, dict)
        and isinstance(plan.get("title"), str)
        and isinstance(steps, list)
        and all(
            isinstance(s, dict)
            and isinstance(json_object(s).get("title"), str)
            and isinstance(json_object(s).get("status"), str)
            for s in steps
        )
    )


def check(before: Plan | None, plan: Plan, *, replan: bool, replans: int) -> str | None:
    """Why `plan` cannot follow `before`, or None. A replan replaces the open steps and keeps the finished ones."""
    steps = plan["steps"]
    if sum(s["status"] in ("doing", "blocked") for s in steps) > 1:
        return "One step is doing (or blocked) at a time; mark it done before the next one starts."
    if before is None:
        return None
    old = before["steps"]
    if replan:
        if replans >= MAX_REPLANS:
            return f"The plan was replaced {MAX_REPLANS} times this reply; finish with what you have."
        kept = [s for s in old if s["status"] in FINISHED]
        if [(s["title"], s["status"]) for s in steps[: len(kept)]] != [(s["title"], s["status"]) for s in kept]:
            return "A new plan keeps the finished steps first, as they were."
        return None
    if len(steps) != len(old):
        return "Send every step of the plan; to change the steps, set replan true."
    for was, now in zip(old, steps, strict=True):
        if was["status"] in FINISHED and now["title"] != was["title"]:
            return f'The finished step "{was["title"]}" keeps its title.'
        if RANK[now["status"]] < RANK[was["status"]]:
            return f'"{was["title"]}" is {was["status"]} and cannot go back to {now["status"]}.'
    return None


def finished(plan: Plan) -> bool:
    return all(s["status"] in FINISHED for s in plan["steps"])


def current(plan: Plan) -> str | None:
    """The step being worked: the one doing or blocked, else the first not finished."""
    steps = plan["steps"]
    live = next((s for s in steps if s["status"] in ("doing", "blocked")), None)
    nxt = live or next((s for s in steps if s["status"] not in FINISHED), None)
    return str(nxt["title"]) if nxt else None


def answer(plan: Plan) -> Json:
    """What the model is told after a call: the step it is on and how many are left."""
    left = sum(s["status"] not in FINISHED for s in plan["steps"])
    return {"ok": True, "current": current(plan), "left": left}


def part(plan: Plan) -> Json:
    """The plan as the steps shape: a skipped step reads done with "(skipped)", a blocked one failed with its note,
    and a step still being worked shows its note too (it waits for an approval while its run goes on). A row names
    the runs its step started (`RUN_IDS`), so the step is read back with them."""
    steps = plan["steps"]
    rows: JsonList = []
    for s in steps:
        note = s.get("note") if s["status"] in ("blocked", "doing") else None
        row: Json = {
            "title": s["title"] + (SKIPPED if s["status"] == "skipped" else "") + (f": {note}" if note else ""),
            "state": SHOWN[s["status"]],
        }
        if runs := s.get("runs"):
            row[RUN_IDS] = [*runs]
        rows.append(row)
    title = f"Did {len(steps)} steps" if finished(plan) else plan["title"]
    return {"type": "widget", "id": "", "shape": "steps", "data": rows, "hint": {"title": title}}


def _live(steps: list[PlanStep]) -> PlanStep | None:
    """The step being worked: the one doing or blocked, else the first not finished."""
    live = next((s for s in steps if s["status"] in ("doing", "blocked")), None)
    return live or next((s for s in steps if s["status"] not in FINISHED), None)


def step_runs(plan: Plan) -> list[str]:
    """The runs the step being worked started."""
    live = _live(plan["steps"])
    return [*live.get("runs", [])] if live is not None else []


def pointing(plan: Plan, run_id: str) -> Plan:
    """The plan with `run_id` among the runs of the step being worked: a call of that step started or met it. A step
    blocked because an earlier run did not finish is being worked again."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None and run_id not in live.get("runs", []):
        live["runs"] = [*live.get("runs", []), run_id]
        if live["status"] == "blocked" and live.get("note") in RUN_ENDINGS:
            live["status"] = "doing"
            live.pop("note", None)
    return {"title": plan["title"], "steps": steps}


def run_did_not_finish(plan: Plan) -> bool:
    """Whether the step being worked is blocked because a run of it failed or was cancelled."""
    live = _live(plan["steps"])
    return live is not None and live["status"] == "blocked" and live.get("note") in RUN_ENDINGS


def held(plan: Plan, why: str | None = None) -> Plan:
    """The plan when the reply stops while a run of the step being worked goes on: the step is still being worked,
    with `why` when the reply waits for something else too (an approval)."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        live["status"] = "doing"
        live.pop("note", None)
        if why:
            live["note"] = why
    return {"title": plan["title"], "steps": steps}


def ended(plan: Plan, why: str) -> Plan:
    """The plan when a run of the step being worked did not finish: the step is blocked with how the run ended, and
    no longer waits on its runs."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        live["status"], live["note"] = "blocked", why
        live.pop("runs", None)
    return {"title": plan["title"], "steps": steps}


def paused(plan: Plan, why: str) -> Plan:
    """The plan when the turn stops before it finished: the step being worked is blocked, with why."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        live["status"], live["note"] = "blocked", why
    return {"title": plan["title"], "steps": steps}


# What a second plan call is told: the plan is kept and ticked by the turn itself.
KEPT = "The plan is kept and ticks itself as your reads come back; go on with the next step's reads, or answer."


def ticked(plan: Plan) -> Plan:
    """The plan once its current step's reads are back: that step done (the first open one when none was started),
    the next open one doing."""
    steps = [s.copy() for s in plan["steps"]]
    live = next((s for s in steps if s["status"] in ("doing", "blocked")), None)
    live = live or next((s for s in steps if s["status"] == "todo"), None)
    if live is not None:
        live["status"] = "done"
        live.pop("note", None)
        nxt = next((s for s in steps if s["status"] == "todo"), None)
        if nxt is not None:
            nxt["status"] = "doing"
    return {"title": plan["title"], "steps": steps}


def closed(plan: Plan) -> Plan:
    """The plan when the answer came with nothing waiting: the step being worked done, steps never started skipped."""
    steps: list[PlanStep] = []
    for s in plan["steps"]:
        status = {"doing": "done", "blocked": "done", "todo": "skipped"}.get(s["status"], s["status"])
        steps.append({**s, "status": status})
    return {"title": plan["title"], "steps": steps}


def from_part(part: Json) -> Plan | None:
    """A plan read back from its drawn part, for the next turn to go on with; None when it was finished."""
    back = {"pending": "todo", "running": "doing", "done": "done", "failed": "blocked"}
    steps: list[PlanStep] = []
    for raw in json_list(part.get("data")):
        row = json_object(raw)
        title, status = str(row.get("title") or ""), back.get(str(row.get("state")), "todo")
        if title.endswith(SKIPPED):
            title, status = title[: -len(SKIPPED)], "skipped"
        step: PlanStep = {"title": title, "status": status}
        waits = status in ("blocked", "doing")
        if waits and (why := next((p for p in PAUSES if title.endswith(f": {p}")), None)) is not None:
            # The kernel's own note is read back as the note, so a step paused again is not drawn with it twice.
            step["title"], step["note"] = title[: -len(why) - 2], why
        if runs := [str(r) for r in json_list(row.get(RUN_IDS))]:
            step["runs"] = runs
        steps.append(step)
    plan: Plan = {"title": str(json_object(part.get("hint")).get("title") or "Plan"), "steps": steps}
    return None if not steps or finished(plan) else plan


def prompt(plan: Plan, waits: bool = False) -> str:
    """The plan an earlier turn left unfinished, for this turn to go on with. With `waits`, the step being worked
    waits on a run that has not ended: nobody answered it, and the run's state is told with the chat's runs."""
    lines = "\n".join(f"- {s['title']}: {s['status']}" for s in plan["steps"])
    if waits:
        how = (
            "The step being worked waits on a run that has not ended (below): do not go on to the next step before "
            "it ends."
        )
    else:
        how = "Go straight to the reads of the first step not done (a blocked step waited for the person or failed)."
    return (
        f"## Plan in progress: {plan['title']}\n\n{lines}\n\n{how} The checklist ticks itself as your reads come "
        "back, so do not call plan."
    )
