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
DONE = "done"
FINISHED = (DONE, "skipped")
MIN_STEPS, MAX_STEPS = 1, 7
MAX_REPLANS = 2
TITLE_CHARS = 120
# The steps shape's states (console lib/types/widgets.ts StepState).
SHOWN = {"todo": "pending", "doing": "running", "done": "done", "blocked": "failed", "skipped": "done"}
SKIPPED = " (skipped)"
# What a paused step waits for (PlanStep.waits), and the state it is drawn in: a person has to act, nothing failed. An
# account is a sign-in to an app, or which of two accounts to use: the next message does not give it, as it answers a
# question.
APPROVAL, ANSWER, ACCOUNT = "approval", "answer", "account"
WAITING = "waiting"
# The words drawn after the title of a step that waits. Who is asked is known to the caller, which names them.
WAITS = {APPROVAL: "waiting for approval", ANSWER: "waiting for you", ACCOUNT: "waiting for you"}
# How a plan stored before `waits` said it; read, never written. The second was also written on a step whose call had
# failed, so it is a wait only beside the card that asks for the account (drawn_now).
OLD_APPROVAL, OLD_PERSON = "waiting for your approval", "waiting for you"
# Why the kernel blocks a step that waits for nobody, drawn after its title.
RUN_FAILED, RUN_CANCELLED = "its run failed", "its run was cancelled"
RUN_ENDINGS = (RUN_FAILED, RUN_CANCELLED)
NOT_FINISHED, NOT_APPROVED = "not finished", "not approved"
ENDINGS = (*RUN_ENDINGS, NOT_FINISHED, NOT_APPROVED)
# The endings the next message does not go on from.
OVER = (NOT_FINISHED, NOT_APPROVED)
# What a step says that waits for another decision of a reply already decided on once, and once that one is made too:
# the changes may end apart, so the step reads as neither done nor failed.
AGAIN, BY_CARD = "waiting for another approval", "see the card of each change"
# The steps shape's row keys: the runs a step started, by the ids of rows the tool's owner keeps (a workflow's runs),
# what the step waits for, and the words drawn after its title, so they are read back as the note and not the title.
RUN_IDS, ROW_WAITS, ROW_NOTE = "runIds", "waits", "note"
# Who decides an approval a step waits for, as the caller puts it on the stored row; never sent to a reader.
ROW_DECIDER = "decider"
# The app whose account a step waits for; never sent to a reader.
ROW_APP = "app"
# The state a row is drawn in while a run of its step goes on, and what a row says once its approval was given.
RUNNING, APPROVED = SHOWN["doing"], "approved"
SERVER_KEYS = (ROW_DECIDER, ROW_APP)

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
    """The title of the step being worked (`_live`)."""
    live = _live(plan["steps"])
    return str(live["title"]) if live else None


def answer(plan: Plan) -> Json:
    """What the model is told after a call: the step it is on and how many are left."""
    left = sum(s["status"] not in FINISHED for s in plan["steps"])
    return {"ok": True, "current": current(plan), "left": left}


def part(plan: Plan) -> Json:
    """The plan as the steps shape: a skipped step reads done with "(skipped)", a blocked one waiting when it waits for
    a person and failed otherwise, with its note, and a step still being worked shows its note too (it waits for an
    approval while its run goes on). A row names the runs its step started (`RUN_IDS`) and what it waits for
    (`ROW_WAITS`), so the step is read back with them."""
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
        if app := s.get("app"):
            row[ROW_APP] = app
        rows.append(waiting_row(row, waits, note or "") if note and (waits := s.get("waits")) else row)
    title = f"Did {len(steps)} steps" if finished(plan) else plan["title"]
    return {"type": "widget", "id": "", "shape": "steps", "data": rows, "hint": {"title": title}}


def waiting_row(row: Json, waits: str, words: str) -> Json:
    """A drawn step that waits, with `words` said after its title: a paused step is drawn waiting, one whose run goes
    on still being worked."""
    title = str(row.get("title") or "")
    for said in (str(row.get(ROW_NOTE) or ""), words):
        title = title.removesuffix(f": {said}") if said else title
    state = row["state"] if row.get("state") == RUNNING else WAITING
    return {**row, "title": f"{title}: {words}", "state": state, ROW_WAITS: waits, ROW_NOTE: words}


def bare_title(row: Json) -> str:
    """A drawn step's title without the words that say what it waits for, or how it stands or its approval ended."""
    title, note = str(row.get("title") or ""), str(row.get(ROW_NOTE) or "")
    said = next((w for w in ((note,) if note else (APPROVED, *ENDINGS)) if title.endswith(f": {w}")), None)
    return title.removesuffix(f": {said}") if said else title


def waited_row(row: Json, state: str, words: str) -> Json:
    """A drawn step whose wait is over, in `state` and with how it ended said after its title. While a run of the step
    goes on it is still being worked, however the wait ended."""
    kept = {k: v for k, v in row.items() if k not in (ROW_WAITS, ROW_NOTE, *SERVER_KEYS)}
    going = row.get("state") == RUNNING
    return {**kept, "title": f"{bare_title(row)}: {words}", "state": RUNNING if going else state}


def drawn_now(part: Json, app: str | None) -> Json:
    """A stored plan part as it is drawn now, for a step stored as failed with the words of a wait: waiting for its
    approval, or for an account when the same message asks for one of `app`, else failed and not finished."""
    rows: JsonList = []
    for raw in json_list(part.get("data")):
        row = json_object(raw)
        title = str(row.get("title") or "")
        if ROW_WAITS in row or row.get("state") not in (SHOWN["blocked"], RUNNING):
            rows.append(row)
        elif title.endswith(f": {OLD_APPROVAL}"):
            rows.append(waiting_row(row, APPROVAL, OLD_APPROVAL))
        elif title.endswith(f": {OLD_PERSON}") and app is not None:
            rows.append(waiting_row({**row, ROW_APP: app}, ACCOUNT, OLD_PERSON))
        elif title.endswith(f": {OLD_PERSON}"):
            rows.append({**row, "title": f"{title.removesuffix(f': {OLD_PERSON}')}: {NOT_FINISHED}"})
        else:
            rows.append(row)
    return {**part, "data": rows}


def _worked(step: PlanStep) -> None:
    """The step waits for nobody any more."""
    step.pop("note", None)
    step.pop("waits", None)
    step.pop("app", None)


def _paused_for(step: PlanStep, waits: str, app: str | None) -> None:
    """The step waits for a person: with `app` when it is an account of that app."""
    _worked(step)
    step["note"], step["waits"] = WAITS[waits], waits
    if waits == ACCOUNT and app:
        step["app"] = app


def _over(step: PlanStep) -> bool:
    """Whether the step ended without being done (`OVER`)."""
    return step["status"] == "blocked" and step.get("note") in OVER


def _live(steps: list[PlanStep]) -> PlanStep | None:
    """The step being worked: the one doing or blocked, else the first not finished."""
    live = next((s for s in steps if s["status"] in ("doing", "blocked")), None)
    return live or next((s for s in steps if s["status"] not in FINISHED), None)


def waits_for_approval(plan: Plan) -> bool:
    """Whether the step being worked waits for an approval. A plan stored before `waits` says it in its note."""
    live = _live(plan["steps"])
    if live is None or _over(live):
        return False
    return live.get("waits") == APPROVAL or (live["status"] == "blocked" and "waits" not in live)


def waits_again(plan: Plan) -> bool:
    """Whether the step being worked waits for a decision that is not the reply's first (`again`)."""
    live = _live(plan["steps"])
    return live is not None and live.get("note") == AGAIN


def again(plan: Plan, runs: list[str]) -> Plan:
    """The plan of a reply that paused once (`plan`, as it stood then) and now pauses for its next approval: the step
    that waited still waits, as nothing says which step the next change is for. It names the `runs` that go on."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        _paused_for(live, APPROVAL, None)
        live["status"], live["note"] = "blocked", AGAIN
        if runs:
            live["runs"] = [*runs]
    return {"title": plan["title"], "steps": steps}


def settled(plan: Plan) -> Plan:
    """The plan of a reply cut short once its approved change ran: that step done, and the next one not begun."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        _worked(live)
        live["status"] = "done"
    return {"title": plan["title"], "steps": steps}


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
            _worked(live)
    return {"title": plan["title"], "steps": steps}


def run_did_not_finish(plan: Plan) -> bool:
    """Whether the step being worked is blocked because a run of it failed or was cancelled."""
    live = _live(plan["steps"])
    return live is not None and live["status"] == "blocked" and live.get("note") in RUN_ENDINGS


def over(plan: Plan) -> str | None:
    """How a change of the step being worked ended that was not made (`OVER`), also while a run of the step goes on."""
    live = _live(plan["steps"])
    return note if live is not None and (note := live.get("note")) in OVER else None


def account_of(plan: Plan) -> str | None:
    """The app whose account the step being worked waits for."""
    live = _live(plan["steps"])
    return live.get("app") if live is not None and live.get("waits") == ACCOUNT else None


def held(plan: Plan, waits: str | None, app: str | None, lost: str | None) -> Plan:
    """The plan when the reply stops while a run of the step being worked goes on: the step is still being worked,
    with what the reply waits for when it waits for a person too (`WAITS`), else with how a change of the step that
    was not made ended (`lost`), as the step ends so once its run does."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        live["status"] = "doing"
        _worked(live)
        if waits:
            _paused_for(live, waits, app)
        elif lost:
            live["note"] = lost
    return {"title": plan["title"], "steps": steps}


def ended(plan: Plan, why: str) -> Plan:
    """The plan when a run of the step being worked did not finish, or a change of it was not made: the step is
    blocked with how that ended, and no longer waits on its runs."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        _worked(live)
        live["status"], live["note"] = "blocked", why
        live.pop("runs", None)
    return {"title": plan["title"], "steps": steps}


def paused(plan: Plan, waits: str | None, app: str | None = None) -> Plan:
    """The plan when the turn stops before it finished: the step being worked is blocked, with what it waits for
    (`WAITS`), or as not finished when it waits for nobody. A step that is over stays as it ended. An account with no
    `app` is not waited for in the next reply (`from_part`)."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None and not _over(live):
        _worked(live)
        live["status"], live["note"] = "blocked", NOT_FINISHED
        if waits:
            _paused_for(live, waits, app)
    return {"title": plan["title"], "steps": steps}


def taken_up(plan: Plan) -> Plan:
    """The plan when the person has acted (the approval given, the question answered): the step that waited is being
    worked again."""
    steps = [s.copy() for s in plan["steps"]]
    for s in steps:
        if "waits" in s:
            s["status"] = "doing"
            _worked(s)
    return {"title": plan["title"], "steps": steps}


# What a second plan call is told: the plan is kept and ticked by the turn itself.
KEPT = "The plan is kept and ticks itself as your reads come back; go on with the next step's reads, or answer."


def ticked(plan: Plan) -> Plan:
    """The plan once its current step's reads are back: that step done (the first open one when none was started),
    the next open one doing."""
    steps = [s.copy() for s in plan["steps"]]
    live = _live(steps)
    if live is not None:
        live["status"] = "done"
        _worked(live)
        nxt = next((s for s in steps if s["status"] == "todo"), None)
        if nxt is not None:
            nxt["status"] = "doing"
    return {"title": plan["title"], "steps": steps}


def closed(plan: Plan) -> Plan:
    """The plan when the answer came with nothing waiting: the step being worked done, steps never started skipped."""
    steps: list[PlanStep] = []
    for s in plan["steps"]:
        status = {"doing": "done", "blocked": "done", "todo": "skipped"}.get(s["status"], s["status"])
        ended_step: PlanStep = {**s, "status": status}
        _worked(ended_step)
        steps.append(ended_step)
    return {"title": plan["title"], "steps": steps}


def from_part(part: Json) -> Plan | None:
    """A plan read back from its drawn part, for the next turn to go on with; None when it was finished, a
    step ended without success (`OVER`) or is told by the cards of its changes, or a step waits for an account and names
    no app, as a reply that answered without that app leaves it: the next ask plans anew."""
    back = {"pending": "todo", "running": "doing", "done": "done", "failed": "blocked", WAITING: "blocked"}
    steps: list[PlanStep] = []
    for raw in json_list(part.get("data")):
        row = json_object(raw)
        title, status = str(row.get("title") or ""), back.get(str(row.get("state")), "todo")
        if title.endswith(SKIPPED):
            title, status = title[: -len(SKIPPED)], "skipped"
        step: PlanStep = {"title": title, "status": status}
        waits = str(row.get(ROW_WAITS) or "")
        said = (str(row.get(ROW_NOTE) or ""),) if waits in WAITS else ENDINGS
        if status in ("blocked", "doing") and (why := next((p for p in said if title.endswith(f": {p}")), None)):
            # The kernel's own note is read back as the note, so a step paused again is not drawn with it twice.
            step["title"], step["note"] = title[: -len(why) - 2], why
        if waits in WAITS:
            _paused_for(step, waits, str(row.get(ROW_APP) or ""))
        if runs := [str(r) for r in json_list(row.get(RUN_IDS))]:
            step["runs"] = runs
        steps.append(step)
    plan: Plan = {"title": str(json_object(part.get("hint")).get("title") or "Plan"), "steps": steps}
    left = any(s.get("waits") == ACCOUNT and "app" not in s for s in steps)
    ended = any(_over(s) or s["title"].endswith(f": {BY_CARD}") for s in steps)
    return None if finished(plan) or ended or left else plan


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
