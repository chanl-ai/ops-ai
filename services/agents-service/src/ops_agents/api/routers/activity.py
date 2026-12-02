"""GET /v1/activity: everything that happened in the caller's teams on one list, filtered by kind, team,
status and source, with counts per kind and status for the "View activity" buttons on the channel, agent and workflow
pages. The rows are joined by the store (store/activity.py); this router decides which teams each kind is read in.
The list reads this service's rows in one transaction, then names the people and keys (platform-service) and words the
tool calls (tools-service) with none open."""

from __future__ import annotations

from typing import Annotated, Literal, TypeAlias

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ops_access import can
from ops_agent_kernel.pii import masked
from ops_engine.store import RunStore
from ops_service_kit.errors import Forbidden, NotFound, Unprocessable
from ops_service_kit.http import Envelope, Json, ListResult, Out, paged
from ops_store import isolation

from ...case_wording import entry
from ...store.activity import KINDS, Activity, ActivityEntry, Filters, Scope
from ...store.cases import CaseNotFound, CaseStore
from ...store.engine import EngineTransactions
from ...store.tenancy import current_team
from ...store.trigger_events import SET_ASIDE_AFTER
from .. import ai_steps_gate, hitl_facade
from ..actors import ActorView, NamedActors, actor_reads, named_actors
from ..auth import Principal, caller_in, caller_of
from ..deps import Runtime, runtime
from ..envelope import ok
from ..review_text import describe_calls
from ..run_story import outcome_texts, words

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(caller_in("workflows"))]  # noqa: UP040

router = APIRouter(prefix="/v1/activity")

# The area each kind is read under; a chat is read under the chat rule (`_chat_teams`).
KindName = Literal[
    "workflow_run",
    "agent_run",
    "chat",
    "email",
    "form",
    "decision",
    "tool_call",
    "case",
    "system_workflow",
    "reminder",
    "background",
]
StatusName = Literal["running", "waiting", "done", "failed", "skipped"]
AREA = {
    "workflow_run": "workflows",
    "email": "workflows",
    "form": "workflows",
    "agent_run": "agents",
    "decision": "reviews",
    "case": "cases",
    # A shipped system workflow belongs to no team: read where the caller may view workflows in a team asked about.
    "system_workflow": "workflows",
    # A reminder on a waiting review: read where the caller may view the run team's reviews.
    "reminder": "reviews",
    # A background process's job for the team: read where the caller may view workflows.
    "background": "workflows",
}
SOURCE_TYPES = ("workflow", "agent", "channel", "case")


class Source(Out):
    type: Literal["workflow", "agent", "channel", "case", "process", "form"]
    id: str
    name: str


class Ref(Out):
    # run: a workflow run; thread: an agent run; chat: a chat thread; review: a Human Task; email: a received email
    # that started no run; case: a case; workflow: a workflow definition.
    # process: a background process's job, which opens nothing.
    kind: Literal["run", "thread", "chat", "review", "email", "case", "workflow", "process"]
    id: str


class ActivityRow(Out):
    # `<kind>:<the source record's id>`; unique across kinds.
    id: str
    kind: KindName
    title: str
    status: StatusName
    # The source's own word: succeeded, cancelled, duplicate, filtered, daily_cap, approved, rejected...
    outcome: str | None
    # The outcome as people read it ("Daily cap"), run_story.words over `outcome`; `outcome` stays the key.
    outcome_text: str | None = None
    # Why, in a sentence, when the row has a reason of its own: an email skipped, set aside or over its cap.
    detail: str | None = None
    team_id: str | None
    source: Source
    actor: ActorView
    at: str
    ref: Ref


class ActivityQuery(BaseModel):
    kind: list[KindName] = Field(default_factory=list[KindName])
    status: list[StatusName] = Field(default_factory=list[StatusName])
    # `type:id`, e.g. workflow:levy_case or channel:levy@harborpine.example; repeat to keep several.
    source: list[str] = Field(default_factory=list)
    # The selected team when left out; `all` for every team the caller is in; or one of those teams by id.
    team: str | None = None
    since: str | None = None
    until: str | None = None
    # One case: its own entries and everything about the runs and chats linked to it.
    case: str | None = None
    page: int = Field(default=1, ge=1)
    pageSize: int = Field(default=25, ge=1, le=100)  # noqa: N815 - the console's query parameter


def _may(me: Principal, area: str, action: str, team: str) -> str | None:
    """The scope `can` grants in `team`, or None when it grants nothing. Asked of every team the caller is in, not
    only the one the request acts in: `team=all` lists them together."""
    try:
        return can(caller_of(me), area, action, team=team, what="this", from_any_team=True)
    except Forbidden:
        return None


def _teams(me: Principal, team: str | None) -> tuple[str, ...]:
    """The teams asked about: the one named or acted in, or with `all` every team the person belongs to."""
    if team == "all":
        return me.team_ids
    chosen = team or current_team() or me.team_id
    if chosen not in me.team_ids:
        raise NotFound(f"Team {chosen}")
    return (chosen,)


def scope_of(me: Principal, team: str | None) -> Scope:
    asked = _teams(me, team)
    teams: dict[str, tuple[str, ...]] = {
        kind: tuple(t for t in asked if _may(me, area, "view", t)) for kind, area in AREA.items()
    }
    # chat.view is `own` for every built-in role while chatThreadsOwnerOnly is on (its default); `all` only with it off.
    scopes = {t: _may(me, "chat", "view", t) for t in asked}
    teams["chat"] = tuple(t for t, s in scopes.items() if s)
    # A tool call is read where its thread is (store/activity.py); the kind is present when anything could be.
    teams["tool_call"] = asked
    return Scope(teams=teams, owner=me.email, chat_all=tuple(t for t, s in scopes.items() if s == "all"))


def _sources(raw: list[str]) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for s in raw:
        kind, _, sid = s.partition(":")
        if kind not in SOURCE_TYPES or not sid:
            raise Unprocessable(f"A source is type:id with type one of {', '.join(SOURCE_TYPES)}.", code="bad_source")
        out.append((kind, sid))
    return tuple(out)


def _actor(r: ActivityEntry, who: NamedActors) -> Json:
    if r.kind in ("email", "form"):
        return {"kind": "sender", "id": r.actor, "name": r.actor}
    if r.kind == "background":
        # The process did it; named as the Background page names it.
        return {"kind": "event", "id": r.actor, "name": r.source_name or ""}
    return who.get(r.actor or "") or {"kind": "person", "id": "", "name": ""}


def email_detail(outcome: str, d: Json) -> str | None:
    """An email's or a form submission's reason, from the detail its trigger event recorded (api/email_trigger.py,
    routers/forms.py)."""
    reason = str(d.get("reason") or "")
    if outcome == "set_aside":
        return f"Failed to start {SET_ASIDE_AFTER} times: {reason}" if reason else str(d.get("message") or "") or None
    if outcome == "start_failed":
        tried = f"Failed to start (try {d.get('attempt')} of {SET_ASIDE_AFTER})"
        return f"{tried}: {reason}. It is tried again on the next read." if reason else None
    if outcome == "daily_cap" and d.get("dailyCap") is not None:
        return f"Not started: the daily cap of {d['dailyCap']} runs was reached."
    return str(d.get("message") or "") or None


def row_view(
    r: ActivityEntry,
    who: NamedActors,
    titles: dict[str, str] | None = None,
    details: dict[str, Json] | None = None,
    ended: dict[str, str] | None = None,
) -> Json:
    detail = email_detail(r.outcome or "", (details or {}).get(r.row_id) or {}) if r.kind in ("email", "form") else None
    return {
        "id": f"{r.kind}:{r.row_id}",
        "kind": r.kind,
        "title": (titles or {}).get(f"{r.kind}:{r.row_id}") or r.title,
        "status": r.status,
        "outcome": r.outcome,
        # A workflow run says which End it reached, as the Runs list does ("Finished at the Not found end.").
        "outcomeText": (ended or {}).get(r.row_id)
        if r.kind == "workflow_run" and (ended or {}).get(r.row_id)
        else words(r.outcome)
        if r.outcome
        else None,
        "detail": detail,
        "teamId": r.team_id,
        "source": {"type": r.source_type, "id": r.source_id or "", "name": r.source_name or ""},
        "actor": _actor(r, who),
        "at": r.at,
        "ref": {"kind": r.ref_kind, "id": r.ref_id},
    }


async def case_titles(rt: Runtime, rows: list[ActivityEntry]) -> dict[str, str]:
    """Each case row's title in the words the case page's feed uses (case_wording), its events read in one query."""
    ids = [r.row_id for r in rows if r.kind == "case"]
    events = await CaseStore(rt.db).events_by_id(ids)
    out: dict[str, str] = {}
    for event_id, e in events.items():
        # The Activity table shows who did it in its own column, so the sentence starts with the verb.
        said = entry(e.kind, e.detail)
        if said:
            out[f"case:{event_id}"] = said
    return out


async def _case(rt: Runtime, scope: Scope, case_id: str) -> tuple[str, str]:
    """The case and its team, when the caller may view cases in that team; another team's case is not found."""
    try:
        teams = scope.teams.get("case", ())
        row = await CaseStore(rt.db).get(case_id, list(teams))
    except CaseNotFound:
        raise NotFound(f"Case {case_id}") from None
    return case_id, row.team_id


@router.get("", name="list", tags=["activity"], response_model=Envelope[ListResult[ActivityRow]])
async def list_activity(rt: Rt, me: Me, q: Annotated[ActivityQuery, Query()]) -> JSONResponse:
    """What happened, newest first, a page at a time, in the selected team (`team=all`: every team the caller is in).
    Each kind is read where the caller may view its area, and a chat only where they may read it: their own while the
    workspace keeps chats private. `facets.kind` and `facets.status` count the rows under the other filters. The list
    is activity.view (roles grid: not a viewer). Background jobs repeat the runs they start, so they are listed only
    when the kind filter asks for them; their facet still counts them."""
    can(caller_of(me), "activity", "view", team=current_team() or me.team_id, what="the activity list")
    scope = scope_of(me, q.team)
    # Every local read in one transaction; platform-service names the people and tools-service words the calls after,
    # with nothing open.
    async with isolation.request_transaction():
        case = await _case(rt, scope, q.case) if q.case else None
        filters = Filters(
            kinds=tuple(q.kind) or tuple(k for k in KINDS if k != "background"),
            statuses=tuple(q.status),
            sources=_sources(q.source),
            since=q.since,
            until=q.until,
            case=case,
        )
        found = await Activity(rt.db).page(scope, filters, page=q.page, page_size=q.pageSize)
        reads = await actor_reads(rt, [r.actor or "" for r in found.rows if r.kind not in ("email", "form")])
        case_said = await case_titles(rt, found.rows)
        # calls() still reads rows as dicts: tests/api/test_step_wording.py hands it a partial row.
        calls = await Activity(rt.db).calls([r.model_dump() for r in found.rows])
        details = await Activity(rt.db).email_details(found.rows)
        runs = [r.row_id for r in found.rows if r.kind == "workflow_run" and r.outcome]
        ended = (
            await outcome_texts(rt, [r.model_dump() for r in await RunStore(EngineTransactions(rt.db)).many(runs)])
            if runs
            else {}
        )
    who = await named_actors(rt, reads)
    # A call is worded from what it sent, masked as the run's own page masks it (aiStepsMaskPersonalData).
    call_team = {r.row_id: r.team_id for r in found.rows if r.kind == "tool_call"}
    masks = {t: await ai_steps_gate.people_see_masked(rt, t or None) for t in set(call_team.values())}
    calls = {k: {**v, "input": masked(v.get("input"))} if masks.get(call_team.get(k)) else v for k, v in calls.items()}
    told = await describe_calls(rt, calls)
    titles = case_said | {f"tool_call:{k}": str(v["sentence"]) for k, v in told.items()}
    rows = [row_view(r, who, titles, details, ended) for r in found.rows]
    for r, row in zip(found.rows, rows, strict=True):
        # A decision's or reminder's title is its task's (a reply's address, a write's subject): read as the task is.
        if r.kind in ("decision", "reminder"):
            row["title"] = hitl_facade.as_seen_in(me, r.team_id, row["title"])
    listed = paged(rows, found.total, q.page, q.pageSize)
    return ok(listed | {"facets": {"kind": found.by_kind, "status": found.by_status}})
