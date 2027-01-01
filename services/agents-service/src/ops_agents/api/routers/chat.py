"""Chat routes, exactly as the console's HTTP client calls them (apps/console/src/lib/api/chat-http.ts).

A facade over the graph path (chat_threads.py): a conversation is a thread on the agent wrapper graph, a message
is a leased run on it, and an approval is decided through Reviews. Every JSON route answers in the console's
envelope; POST .../messages streams one `data: <ChatStreamEvent>` frame per event with no envelope.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
from collections.abc import AsyncIterator, Coroutine, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Annotated, Any, TypeAlias, cast

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter
from sse_starlette import EventSourceResponse

from ops_access import can
from ops_access.check import DEFAULT as ACCESS
from ops_agent_kernel import structured
from ops_agent_kernel.ask import NAME as ASK_TOOL
from ops_agent_kernel.context import Tail, build, start_of
from ops_agents.activities.catalog import AgentDefinition
from ops_agents.activities.overrides import CallerClass, limits_for, parse
from ops_agents.activities.overrides import resolve as resolve_settings
from ops_contracts.chat import (
    ApprovalWidget,
    ApproveAction,
    BudgetAnswer,
    BulkDeleteInput,
    BulkResult,
    BulkSkip,
    BulkUpdateInput,
    ChatAgent,
    ChatMessage,
    ChatOverrides,
    ChatStreamEvent,
    ChatThreadInput,
    ChatThreadPatch,
    DocumentSelection,
    DoneEvent,
    EffectiveSettings,
    ErrorEvent,
    FeedbackInput,
    FormWidget,
    FormWidgetField,
    KbRef,
    PaginationMeta,
    QuestionAnswer,
    RejectAction,
    SendInput,
    StartEvent,
    SubmitAction,
    TeamDefaultAgent,
    TeamDefaultAgentInput,
    ThreadList,
    WidgetAction,
)
from ops_contracts.errors import run_error
from ops_contracts.skill_run import AGENT_TOOL_PREFIX
from ops_engine.store import Work, WorkQueue
from ops_identity import ServiceCallError, ServiceUnreachable
from ops_identity.fastapi import Tx
from ops_service_kit.errors import (
    ApiError,
    Conflict,
    Forbidden,
    NotFound,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.errors import ServiceUnavailable as Unavailable
from ops_service_kit.http import Envelope, Json, OptionsPage, options_page, options_window
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object
from ops_store import isolation

from ...activities.gateway import GatewayRefused, acting_as
from ...graphs.common import chosen_part, item_id, known_zone, sent_now
from ...graphs.metering import step_calls
from ...store.chat_list import ChatListQuery, ChatPage, chat_facets, chat_page
from ...store.events import EventLog
from ...store.graphs import QuestionTaken, StoredThread
from ...store.leases import LeaseHeldError
from ...store.outbox import REPORTED
from ...store.team_defaults import TeamDefaults
from ...store.tenancy import current_tenant
from .. import chat_answer, chat_frames, chat_turns, hitl_facade, plan_waits
from ..agent_calls import agent_team, reply_team
from ..agent_registry import definition_of, live_agent, pinned_definition, refuse_new_turns, registry
from ..auth import Principal, caller_of, principal, require_asker, require_chat_change, require_chat_use
from ..chat_attachments import ChatAttachmentReader
from ..chat_budget import ensure_budget, run_answer, start_answer
from ..chat_frames import as_read
from ..chat_history import (
    COMPACT_AFTER,
    SUMMARY_PROMPT,
    WRITES_DOCUMENT,
    compacted,
    history_entry,
    history_for,
    with_questions,
    within_limit,
)
from ..chat_threads import (
    ANSWERED,
    CHAT_GRAPH,
    NEW_TITLE,
    THINK_HARDER,
    AssistantBuilder,
    MessageDraft,
    about_documents,
    assistant_id,
    chat_row,
    documents_of,
    may_open_helper,
    may_read,
    messages_of,
    require_choosing_kbs,
    retry_refusal,
    seen_by,
    store_summary,
    thread_row_view,
    thread_view,
    update_meta,
    with_stored_summaries,
)
from ..child_runs import acting_for
from ..deps import Runtime, runtime
from ..envelope import ok
from ..memory import Extraction, finish_learning, person_of, start_learning
from ..ops_tools import ensure_ops_assistant
from ..review_text import tool_titles
from ..runs import config, execute, graph_store, pending, require_graphs, resolve
from ..skills import skill_turn
from ..sse import event_stream
from .agents import changeable

log = get_logger("ops_agents.chat")
router = APIRouter(prefix="/chat", dependencies=[Depends(principal)])
# A person asking for more thought in the quick reply's words: these two words matched, no reading of intent.
THINK_HARDER_ASK = re.compile(r"\bthink harder\b", re.IGNORECASE)
# The turns still running, held so none is collected mid-run. A turn outlives its request when the reader leaves; it
# belongs on `ops_store.background.start` once this service's lifespan holds `background.supervisor()`.
_TURNS: set[asyncio.Task[None]] = set()
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040

_ACTION = TypeAdapter[ApproveAction | RejectAction | Any](WidgetAction)


class ServiceUnavailable(ApiError):
    status = 503
    code = "model_unavailable"


async def _thread_row(rt: Runtime, me: Principal | None, thread_id: str) -> StoredThread:
    row = await chat_row(rt, thread_id, me)
    if row is None:
        raise NotFound("Conversation")
    return row


async def changeable_thread(rt: Runtime, me: Principal, thread_id: str, action: str) -> StoredThread:
    """A conversation read under chat.view (not found otherwise, so the owner-only cap holds), then the change's own
    cell: chat.edit or chat.delete. Every route that changes a conversation, private or on the thread routes, asks
    here."""
    row = await _thread_row(rt, me, thread_id)
    require_chat_change(me, owner=str(_meta(row).get("ownerEmail") or ""), team_id=row.team_id, action=action)
    return row


def _meta(row: StoredThread) -> Json:
    """A copy of a chat thread's meta. `chat_row` and the list's SQL pass only rows whose meta is an object holding the
    chat flag; any other stored value goes through `dict()` unchanged, so it fails or converts exactly as it did."""
    return dict(cast(Json, row.meta))


def _allowed_kbs(rt: Runtime, agent: AgentDefinition) -> list[str]:
    """The bases a thread may choose from: the agent's limits, the same list the override resolver checks, so the
    chips and the settings panel never disagree (limits_for falls back to the agent's default bases)."""
    return limits_for(agent, rt.settings.model_alias).allowed_knowledge_base_ids


async def _check_kbs(rt: Runtime, agent: AgentDefinition, kb_ids: list[str]) -> list[str]:
    """A thread may narrow the agent's knowledge bases, never widen them (spec 07 CD-8). Returns their names, kept on
    the thread so its list and page name them without asking kb-service again. An agent and thread with no knowledge
    need no knowledge service, so a stack without one serves them."""
    if not kb_ids and not agent.default_kb_ids:
        return []
    allowed = _allowed_kbs(rt, agent)
    names = {k.id: k.name for k in await rt.kbs().bases()}
    unknown = [k for k in kb_ids if k not in names]
    if unknown:
        raise Unprocessable(f"Knowledge base {unknown[0]} does not exist or you cannot read it.")
    outside = [k for k in kb_ids if k not in allowed]
    if outside:
        raise Unprocessable(f"{agent.name} cannot search {names[outside[0]]}.")
    return [names[k] for k in kb_ids]


# ── agents ──


@router.get("/agents")
async def agents(rt: Rt, me: Me) -> JSONResponse:
    """The live agents the caller's team may chat with: the catalogue serves every team's, so it is narrowed to the
    agents the team reads, and another team's agent is not offered. A person needs chat.run in the team, never
    agents.view, so a Chat user still chats; an API key holds no chat cell and is refused (it lists agents with
    agents_list). Off the request transaction: it asks
    kb-service for the bases' names."""
    require_chat_use(me, team_id=me.team_id or None)
    ours = {r.id for r in await registry(rt).rows()}
    try:
        names = {k.id: k.name for k in await rt.kbs().bases()}
    except ApiError:
        # The agent picker still opens when kb-service is down; knowledge bases show by id.
        names = {}
    # A chat user chooses no bases, so their list names none (seen_by).
    listed = [
        ChatAgent(
            id=a.id,
            name=a.name,
            role=a.role,
            version=a.version,
            model=rt.settings.model_alias,
            default_kb_ids=a.default_kb_ids,
            suggestions=a.suggestions,
            kbs=[KbRef(id=k, name=names.get(k, k)) for k in _allowed_kbs(rt, a)],
        ).wire()
        for a in rt.catalog.agents
        if a.id in ours
    ]
    return ok(seen_by(me, listed))


@router.get("/agents/options", response_model=Envelope[OptionsPage])
async def agent_options(  # noqa: PLR0917 - FastAPI reads each query parameter from the signature
    rt: Rt,
    me: Me,
    search: str = "",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ids: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """The composer's `@` list: the team's published agents that are not paused, searched on name and paged in the
    store query as an `/options` source, through the same search the agent pickers use; another team's agent never
    matches, and `ids=` answers only those of them the team sees."""
    require_chat_use(me, team_id=me.team_id or None)
    offset, window = options_window(None if ids else cursor, limit)
    found = await registry(rt).search_published(None, search, offset, window, ids=ids)
    opts: list[Json] = [{"id": i, "label": n, "hint": r or None} for i, n, r in found]
    return ok(options_page(opts, offset, limit))


# ── threads ──


def _cursor(order: str, key: str | int, thread_id: str) -> str:
    """A position in one order: the order it was read in is part of the cursor, so it cannot be replayed in another."""
    return base64.urlsafe_b64encode(json.dumps([order, key, thread_id]).encode()).decode()


def _uncursor(cursor: str, order: str, numeric: bool) -> tuple[str | int, str]:
    """The (key, id) a cursor points after, refused with 400 when it is malformed, from another order, or carries a key
    of the wrong type for this order (which would otherwise fail the comparison as a 500)."""
    try:
        made_in, key, thread_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, TypeError) as e:
        raise ValidationFailed("That cursor is not one this list returned.") from e
    if made_in != order:
        raise ValidationFailed("That cursor belongs to another sort order; start again from the first page.")
    fits = isinstance(key, int) and not isinstance(key, bool) if numeric else isinstance(key, str)
    if not fits or not isinstance(thread_id, str):
        raise ValidationFailed("That cursor is not one this list returned.")
    return key, thread_id


def _sort_key(sort_by: str, row: StoredThread) -> str | int:
    """The value a cursor carries for a thread under an explicit sort; the same value the store orders by."""
    m = _meta(row)
    match sort_by:
        case "title":
            return str(m.get("title") or "").lower()
        case "createdAt":
            return str(row.created_at)
        case "messageCount":
            return int(cast(str | int | float, m.get("messageCount") or 0))
        case _:
            return str(m.get("lastMessageAt") or row.created_at)


@router.get("/threads")
async def list_threads(
    *,
    request: Request,
    rt: Rt,
    me: Me,
    _: Tx,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=200)] = 25,
    search: str | None = None,
    sort_by: Annotated[str | None, Query(alias="sortBy")] = None,
    sort_order: Annotated[str | None, Query(alias="sortOrder")] = None,
    cursor: str | None = None,
    test: bool = False,
    recent: Annotated[int | None, Query(ge=0, le=20)] = None,
) -> JSONResponse:
    """Search runs in SQL over titles, agents, last replies and every question asked; filters, facets and order read
    each thread's meta; only the rows returned are rebuilt from their events. `cursor` pages by position in the order,
    so a thread added meanwhile does not shift the rows, and a thread that changes on a page already read moves to the
    top without repeating. A thread not yet read that moves above the cursor shows at the top of the next first page;
    closing that gap needs a snapshot of the order, which this list does not keep.
    `recent` (default order only) answers the sidebar: the pinned chats, then that many of the newest others, in one
    response, with `hasNext` set when more pinned chats exist than one page holds. `page` serves the conversations
    table. Either read returns `nextCursor` while more rows follow."""
    await with_stored_summaries(rt, me.email, me.name)
    engine = graph_store(rt).engine
    facet_keys = ("agentId", "kbIds", "state")
    # The bases are filtered on and counted for a knowledge reader only, as each row names them (seen_by).
    q = seen_by(
        me,
        ChatListQuery(
            graph=CHAT_GRAPH,
            owner_email=me.email,
            owner_name=me.name,
            test=test,
            states=request.query_params.getlist("state"),
            agents=request.query_params.getlist("agentId"),
            kbs=request.query_params.getlist("kbIds"),
            documents=request.query_params.getlist("documentId"),
            search=search,
            sort_by=sort_by if sort_by in ("title", "createdAt", "messageCount", "lastMessageAt") else "default",
            descending=(sort_order or ("asc" if sort_by == "title" else "desc")) == "desc",
        ),
    )
    # Reads a person's own chats only: an API key holds no chat.view, so it lists none.
    readable = may_read({"ownerEmail": me.email}, me)
    counted: dict[str, dict[str, int]] = await chat_facets(engine, q) if readable else {k: {} for k in facet_keys}
    facets = seen_by(me, counted)
    order = f"{sort_by or 'default'}:{'desc' if q.descending else 'asc'}"

    if recent is not None:
        if sort_by or cursor is not None:
            raise ValidationFailed("The sidebar slice has its own order; leave out sortBy and cursor.")
        # Pinned chats first, then the newest few that are not pinned, so a long pinned list never hides recent chats.
        pins = await chat_page(engine, replace(q, pinned=True), limit=page_size) if readable else None
        rest = await chat_page(engine, replace(q, pinned=False), limit=recent) if readable else None
        chosen_rows = [*(pins.rows if pins else []), *(rest.rows[:recent] if rest else [])]
        total = (pins.total if pins else 0) + (rest.total if rest else 0)
        # Pinned chats beyond the page size are not paged: `hasNext` says they exist, and the table pages them.
        more, next_cursor, start = bool(pins and pins.more), None, 0
    else:
        after = None
        if cursor is not None:
            key, after_id = _uncursor(cursor, order, numeric=sort_by == "messageCount")
            if q.sort_by == "default":
                try:
                    pin, stamp = str(key).split("|", 1)
                    after = ([int(pin), stamp], after_id)
                except ValueError as e:
                    raise ValidationFailed("That cursor is not one this list returned.") from e
            else:
                after = ([key], after_id)
        start = (page - 1) * page_size
        got = (
            await chat_page(engine, q, limit=page_size, offset=start, after=after)
            if readable
            else ChatPage([], 0, False, None)
        )
        chosen_rows, total, more = got.rows, got.total, got.more
        if after is not None:
            start = total - (got.remaining or 0)
        last = chosen_rows[-1] if chosen_rows else None
        next_cursor = None
        if more and last is not None:
            if q.sort_by == "default":
                m = _meta(last)
                key = f"{int(bool(m.get('pinned')))}|{m.get('lastMessageAt') or last.created_at}"
            else:
                key = _sort_key(q.sort_by, last)
            next_cursor = _cursor(order, key, str(last.id))
    page_rows = [r for r in chosen_rows if may_read(_meta(r), me)]
    msgs = await messages_of(rt, [r.id for r in page_rows], reader=person_of(me), me=me)
    result = ThreadList(
        data=[thread_row_view(rt, r, msgs[r.id], me) for r in page_rows],
        pagination=PaginationMeta(
            page=page if cursor is None else start // page_size + 1,
            page_size=page_size,
            total=total,
            total_pages=max(1, math.ceil(total / page_size)),
            has_next=more,
            has_prev=start > 0,
        ),
        facets=facets,
        next_cursor=next_cursor,
    )
    return ok(result.wire())


@router.get("/default-agent", response_model=Envelope[TeamDefaultAgent])
async def get_default_agent(rt: Rt, me: Me, _: Tx) -> JSONResponse:
    """The agent the caller's team starts chats on; its name is absent when that agent is no longer live."""
    require_chat_use(me, team_id=me.team_id or None)
    agent_id = await TeamDefaults(rt.db).agent(me.team_id)
    agent = await live_agent(rt, agent_id) if agent_id else None
    try:
        require_default_agent_changer(me)
        may = True
    except Forbidden:
        may = False
    return ok(TeamDefaultAgent(agent_id=agent_id, agent_name=agent.name if agent else None, can_change=may).wire())


def require_default_agent_changer(me: Principal) -> None:
    """`team.manage` in the caller's team (its Admin by default): the default decides where every member's new chat
    starts, a team setting builders do not change (D59). Raises Forbidden otherwise."""
    can(caller_of(me), "team", "manage", team=me.team_id, what="the team's default agent")


@router.put("/default-agent", response_model=Envelope[TeamDefaultAgent])
async def set_default_agent(rt: Rt, me: Me, body: TeamDefaultAgentInput, _: Tx) -> JSONResponse:
    """`team.manage` (team admins): the default changes where every member's new chat starts. The sample team sets
    a team's first one through this route as its admin; the agent must be live and belong to the team, or to no team."""
    require_default_agent_changer(me)
    team = await agent_team(rt, body.agent_id)
    agent = rt.catalog.agent(body.agent_id)
    if agent is None:
        raise Unprocessable("That agent is not live, so new chats cannot start on it.", code="agent_not_live")
    if team and team != me.team_id:
        raise Unprocessable(f"{agent.name} belongs to another team.", code="other_team_agent")
    await TeamDefaults(rt.db).set_agent(me.team_id, agent.id, by=me.email)
    return ok(TeamDefaultAgent(agent_id=agent.id, agent_name=agent.name, can_change=True).wire())


async def _team_default(rt: Runtime, me: Principal) -> AgentDefinition:
    """The live default agent of the caller's team, for a chat started without naming one. A team that has set none
    gets its own Ops Assistant on this first chat, set as its default, so a first chat is never refused; a team
    admin can change the default afterwards."""
    agent_id = await TeamDefaults(rt.db).agent(me.team_id)
    if agent_id is None:
        return await ensure_ops_assistant(rt, me.team_id)
    agent = await live_agent(rt, agent_id)
    if agent is None:
        why = "default agent is not live"
        raise Conflict(
            f"This team {why}, so pick an agent; a team admin sets the default in General settings.",
            code="no_default_agent",
        )
    return agent


async def _test_agent(rt: Runtime, me: Principal, agent_id: str, version: int | None = None) -> AgentDefinition:
    """The agent a test thread's message runs: its newest version, draft included, as saved now, never from a
    cache keyed by a version number a draft keeps while it changes; or the saved version the thread was started on, for
    a compare. Refused unless the caller may test the agent."""
    row = await changeable(rt, me, agent_id, "test")
    n = version if version is not None else int(row.version)
    try:
        saved = await registry(rt).version(agent_id, n)
    except NotFound:
        raise Unprocessable(f"The agent has no version {n}.", code="unknown_version") from None
    return definition_of(agent_id, n, saved.spec)


async def thread_agent(rt: Runtime, me: Principal, meta: Json) -> AgentDefinition | None:
    """The agent a thread runs: for a test thread the saved agent it tests (a draft is not in the live catalog),
    otherwise the live one; None when it is not live. The one place the settings, connectors and kb routes ask."""
    agent_id = str(meta.get("agentId"))
    if meta.get("test"):
        return await _test_agent(rt, me, agent_id, cast(int | None, meta.get("testVersion")))
    return await live_agent(rt, agent_id)


@router.post("/threads", status_code=201)
async def create_thread(rt: Rt, me: Me, body: ChatThreadInput) -> JSONResponse:
    """Off the request transaction: it asks kb-service which bases the thread may search."""
    if body.test:
        if body.agent_id is None:
            raise Unprocessable("A test names the agent it tests.")
        agent: AgentDefinition | None = await _test_agent(rt, me, body.agent_id, body.test_version)
    elif body.agent_id is None:
        agent = await _team_default(rt, me)
    else:
        await agent_team(rt, body.agent_id)
        agent = rt.catalog.agent(body.agent_id)
        if agent is None:
            await refuse_new_turns(rt, body.agent_id)
            raise Unprocessable("That agent is not live, so it cannot be chatted with.")
    assert agent is not None
    if not body.test:
        require_chat_use(me, team_id=await agent_team(rt, agent.id))
    overrides = parse(body.overrides, "thread")
    require_choosing_kbs(me, body.kb_ids, overrides.knowledge_base_ids if overrides else None)
    # Started on the default without choosing bases, the chat searches the default agent's own.
    kb_ids = body.kb_ids if body.kb_ids or body.agent_id is not None else list(agent.default_kb_ids)
    kb_names = await _check_kbs(rt, agent, kb_ids)
    now = now_iso()
    meta: Json = {
        "chat": True,
        "title": (body.title or "").strip() or NEW_TITLE,
        "agentId": agent.id,
        "agentName": agent.name,
        "agentVersion": agent.version,
        "kbIds": [*kb_ids],
        "kbNames": [*kb_names],
        "pinned": False,
        "archived": False,
        "hidden": False,
        "owner": me.name,
        "ownerEmail": me.email,
        "lastMessageAt": now,
        **({"test": True} if body.test else {}),
        **({"testVersion": body.test_version} if body.test and body.test_version else {}),
    }
    if body.attachments:
        meta["attachments"] = [a.model_dump(mode="json", by_alias=True) for a in body.attachments]
    if overrides is not None:
        # Refused with 422 naming the field before the thread exists, like a settings PATCH.
        resolve_settings(
            limits_for(agent, rt.settings.model_alias),
            agent.default_kb_ids,
            thread=overrides,
            widgets_per_turn=agent.widgets_per_turn,
        )
    thread_id = new_id("th")
    await graph_store(rt).create_thread(thread_id, CHAT_GRAPH, meta, me.team_id, now)
    await ensure_budget(rt, thread_id, agent)
    if overrides is not None and (stored := overrides.model_dump(mode="json", by_alias=True, exclude_none=True)):
        await graph_store(rt).set_overrides(thread_id, stored, updated_at=now)
    await store_summary(rt, thread_id)
    return ok(thread_view(rt, await _thread_row(rt, me, thread_id), [], me).wire(), status=201)


@router.get("/threads/{thread_id}")
async def get_thread(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """The conversation, for whoever may read it. A teammate's conversation that the reader may not read answers
    `{id, readable: false}` and nothing else, so a link to it says it is someone else's instead of failing; a
    conversation that does not exist, or is another team's, is not found. One transaction reads the conversation and
    its messages; the cards it fills then read their own records, each in its own (case pages ask other services for
    their files' names, so none is held while they answer)."""
    messages: list[MessageDraft] = []
    async with isolation.request_transaction():
        row = await chat_row(rt, thread_id, None)
        readable = row is not None and may_read(_meta(row), me)
        if row is not None and readable:
            # Text a guardrail kept or took back from the person is shown to whoever the roles grid lets view the audit.
            audit = ACCESS.may(caller_of(me), "audit", "view", team=me.team_id)
            messages = (await messages_of(rt, [thread_id], audit=audit, reader=person_of(me), me=me))[thread_id]
    if row is None:
        # A link opened while acting in another team: the conversation may be in one of the reader's other teams. Its
        # own conversation there names that team so the console can switch; anyone else's says only that it is not
        # theirs. A team the reader is not in stays not found.
        for team in (t for t in me.team_ids if t != isolation.team()):
            with isolation.scope(isolation.tenant(), team):
                other = await chat_row(rt, thread_id, None)
            if other is not None:
                if not may_read(_meta(other), me):
                    return ok({"id": thread_id, "readable": False})
                name = await rt.team_names.name(team) if rt.team_names is not None else None
                return ok({"id": thread_id, "readable": False, "teamId": team, "teamName": name or team})
        raise NotFound("Conversation")
    if not readable:
        return ok({"id": thread_id, "readable": False})
    return ok(thread_view(rt, row, await as_read(rt, me, row, messages), me).wire())


@router.patch("/threads/{thread_id}")
async def update_thread(rt: Rt, me: Me, thread_id: str, body: ChatThreadPatch) -> JSONResponse:
    """Off the request transaction: a change of bases or agent asks kb-service, and the reply is the thread read."""
    row = await changeable_thread(rt, me, thread_id, "edit")
    meta = _meta(row)
    patch: Json = {}
    if body.title is not None:
        if not body.title.strip():
            raise ValidationFailed("A conversation needs a title.")
        patch["title"] = body.title.strip()
    if body.pinned is not None:
        patch["pinned"] = body.pinned
    if body.archived is not None:
        patch["archived"] = body.archived
    if body.kb_ids is not None:
        require_choosing_kbs(me, body.kb_ids)
        agent = await thread_agent(rt, me, meta)
        if agent is None:
            raise Unprocessable("This conversation's agent is no longer live.")
        patch["kbNames"] = [*await _check_kbs(rt, agent, body.kb_ids)]
        patch["kbIds"] = [*body.kb_ids]
    if body.agent_id is not None:
        if body.agent_id != meta.get("agentId"):
            patch |= await _handover(rt, me, meta, body.agent_id)
        # For the next message (_prepare_message), not the graph's state now: a reply that waits for an approval goes
        # on with the agent that asked for it.
        patch["agentNamed"] = True
    if patch:
        await update_meta(rt, thread_id, **patch)
        if "title" in patch:
            await store_summary(rt, thread_id)  # a renamed thread is found by its new title
    return await get_thread(rt, me, thread_id)


async def _handover(rt: Runtime, me: Principal, meta: Json, agent_id: str) -> Json:
    """The meta for handing the conversation to `agent_id` (an @mention), checked as starting a chat with it. The agent
    it started on, and that agent's bases, are kept so handing back to it restores them."""
    if meta.get("deploymentId"):
        raise Unprocessable("A conversation on an embedded page stays on its agent.", code="handover_not_allowed")
    team = await agent_team(rt, agent_id)
    agent = rt.catalog.agent(agent_id)
    if agent is None:
        raise Unprocessable("That agent is not live, so the conversation cannot move to it.", code="agent_not_live")
    require_chat_use(me, team_id=team)
    start: Json = {
        "id": meta.get("startAgentId") or meta.get("agentId"),
        "name": meta.get("startAgentName") or meta.get("agentName"),
        "kbIds": meta["startKbIds"] if meta.get("startAgentId") else meta.get("kbIds"),
        "kbNames": meta["startKbNames"] if meta.get("startAgentId") else meta.get("kbNames"),
    }
    moved: Json = {"agentId": agent.id, "agentName": agent.name, "agentVersion": agent.version}
    if agent.id == start["id"]:
        # Back: the start agent and the bases the conversation had before the handover.
        return moved | {
            "kbIds": start["kbIds"] or [],
            "kbNames": start["kbNames"] or [],
            "startAgentId": None,
            "startAgentName": None,
            "startKbIds": None,
            "startKbNames": None,
        }
    kb_ids = list(agent.default_kb_ids)
    away: Json = {
        "kbIds": [*kb_ids],
        "kbNames": [*await _check_kbs(rt, agent, kb_ids)],
        "startAgentId": start["id"],
        "startAgentName": start["name"],
        "startKbIds": start["kbIds"] or [],
        "startKbNames": start["kbNames"] or [],
    }
    return moved | away


@router.delete("/threads/{thread_id}")
async def delete_thread(rt: Rt, me: Me, thread_id: str, _: Tx) -> Response:
    await changeable_thread(rt, me, thread_id, "delete")
    await update_meta(rt, thread_id, hidden=True)
    return ok(None)


def _may_change(me: Principal, row: StoredThread, action: str) -> bool:
    try:
        require_chat_change(me, owner=str(_meta(row).get("ownerEmail") or ""), team_id=row.team_id, action=action)
    except Forbidden:
        return False
    return True


@router.post("/threads/bulk-update")
async def bulk_update(rt: Rt, me: Me, body: BulkUpdateInput, _: Tx) -> JSONResponse:
    result = BulkResult(updated=[], skipped=[])
    patch = body.patch
    for tid in body.ids:
        row = await chat_row(rt, tid, me)
        meta = _meta(row) if row else {}
        reason: str | None = None
        if row is None:
            reason = "Not found"
        elif not _may_change(me, row, "edit"):
            reason = "Not allowed"
        elif patch.pinned is not None and bool(meta.get("pinned")) == patch.pinned and patch.archived is None:
            reason = "Already pinned" if patch.pinned else "Not pinned"
        elif patch.archived is not None and bool(meta.get("archived")) == patch.archived:
            reason = "Already archived" if patch.archived else "Not archived"
        if reason:
            result.skipped.append(BulkSkip(id=tid, reason=reason))
            continue
        values = patch.model_dump(exclude_none=True)
        if patch.archived:
            values["pinned"] = False
        await update_meta(rt, tid, **values)
        result.updated.append(tid)
    return ok(result.wire())


@router.post("/threads/bulk-delete")
async def bulk_delete(rt: Rt, me: Me, body: BulkDeleteInput, _: Tx) -> JSONResponse:
    result = BulkResult(updated=[], skipped=[])
    for tid in body.ids:
        row = await chat_row(rt, tid, me)
        if row is None:
            result.skipped.append(BulkSkip(id=tid, reason="Not found"))
        elif not _may_change(me, row, "delete"):
            result.skipped.append(BulkSkip(id=tid, reason="Not allowed"))
        else:
            await update_meta(rt, tid, hidden=True)
            result.updated.append(tid)
    return ok(result.wire())


# ── turns: each message is a run of the agent wrapper graph on the thread ──


def _frame(event: ChatStreamEvent) -> dict[str, str]:
    # Every field, a None as null, as the logged chat.* envelope and the thread read send it, so a reload equals the
    # stream (`wire()` would drop the nulls the read keeps).
    return {"data": json.dumps(event.model_dump(mode="json", by_alias=True), ensure_ascii=False)}


START_FAILED = "The reply could not start. Send the message again."


def _already_answered() -> Conflict:
    return Conflict("This question was already answered.", code="already_answered")


async def _lost_to(rt: Runtime, thread_id: str, holder: str, run_input: Json) -> bool:
    """Whether the run holding the thread answers the question this one would. The holder takes the thread a moment
    before it is recorded, so an unrecorded one is waited for briefly."""
    if "answered" not in json_object(run_input["input"]):
        return False
    store = graph_store(rt)
    for _ in range(20):
        recorded = await store.run(holder) is not None
        if await store.question_taken(thread_id, run_input):
            return True
        if recorded:
            break
        await asyncio.sleep(0.05)
    return False


async def _start_run(
    rt: Runtime,
    thread_id: str,
    graph_input: Json,
    run_id: str | None = None,
    *,
    kind: str = "input",
    journal: Json | None = None,
    turn_id: str | None = None,
) -> tuple[str, Json, Any, Work]:
    """Takes the thread's lease, records the run, as POST /v1/threads/{id}/runs/stream does, and queues the reply as
    a turn this process claims (chat_turns.py): a worker continues it if this process dies. A retry records its
    `journal` beside the input and queues under its own run id with the failed reply's `turn_id`."""
    store = graph_store(rt)
    row, graph = await resolve(rt, thread_id)
    if waiting := pending(await graph.aget_state(config(thread_id))):
        kinds = {
            cast(str | None, json_object(w["payload"]).get("kind")) for w in waiting if isinstance(w["payload"], dict)
        }
        if "budget_exhausted" in kinds:
            raise Conflict("This conversation is paused on its budget; continue it first.", code="budget_paused")
        raise Conflict("This conversation is waiting for an approval; decide it first.", code="run_waiting")
    run_id = run_id or new_id("run")
    require_graphs(rt)
    assert rt.leases is not None
    await chat_turns.refuse_at_capacity(rt, str(row["team_id"]))
    try:
        # Taking over a lease nobody released records the reply that died holding it as crashed (Leases.on_dead_run).
        generation = await rt.leases.acquire(thread_id, run_id)
    except LeaseHeldError as e:
        if kind != "retry" and await _lost_to(rt, thread_id, e.held.run_id, {"input": graph_input}):
            raise _already_answered() from e
        raise Conflict("A reply is already being written in this conversation.", code="run_active") from e
    recorded: Json = {"input": graph_input, **(journal or {})}
    try:
        started = await store.start_run(run_id, thread_id, kind, now_iso(), recorded, generation=generation)
    except QuestionTaken as e:
        await rt.leases.release(thread_id, run_id)
        raise _already_answered() from e
    if not started:
        await rt.leases.release(thread_id, run_id)
        raise Conflict("That run id is already in use.", code="run_active")
    try:
        await store.set_thread_status(thread_id, "busy", now_iso(), generation=generation)
        work = await chat_turns.enqueue(rt, thread_id, str(row["team_id"]), run_id, turn_id)
    except BaseException:
        # The run is recorded but nothing will run it: end it and let the thread go, or every message after this one
        # is refused as `run_active` until the lease lapses.
        ended: list[Json] = [{"event": "error", "runId": run_id, "seq": 0, "data": {"message": START_FAILED}}]
        await store.finish_run(run_id, "error", ended, now_iso(), generation=generation)
        await store.set_thread_status(thread_id, "idle", now_iso(), generation=generation)
        await rt.leases.release(thread_id, run_id)
        raise
    return run_id, row, graph, work


async def _compacted(rt: Runtime, thread_id: str, meta: Json, history: list[Json]) -> list[Json]:
    """The history a long thread's turn reads: older turns as one summary, kept on the thread (chat_history.compacted).
    A summary that cannot be made leaves the history whole."""
    model = rt.graph_deps.ports.model if rt.graph_deps is not None else None
    if model is None or len(history) <= COMPACT_AFTER:
        return history

    async def summarize(text: str) -> str:
        built = build("summary", start_of(SUMMARY_PROMPT), [{"role": "user", "content": text}], Tail(()))
        said = await structured.ask(model, system=built.system, messages=built.messages, purpose="summary")
        return said.text

    try:
        shorter, made = await compacted(history, cast(Json | None, meta.get("historySummary")), summarize)
    except Exception as e:  # a failed summary call: the turn reads the whole history, as before compaction
        log.warning("history_summary_failed", thread=thread_id, error=type(e).__name__)
        return history
    if made is not None:
        await update_meta(rt, thread_id, historySummary=made)
    return shorter


@router.post("/threads/{thread_id}/messages", response_model=None)
async def send(rt: Rt, me: Me, thread_id: str, body: SendInput) -> EventSourceResponse:
    """Off the request transaction: a long history is summarised by a model and attachments are read before the
    stream starts, and the stream holds nothing while the model answers."""
    return event_stream(await chat_turn(rt, me, thread_id, body))


async def chat_turn(
    rt: Runtime,
    me: Principal,
    thread_id: str,
    body: SendInput,
    *,
    run_id: str | None = None,
    logged: bool = False,
    caller: CallerClass = "trusted",
) -> AsyncIterator[dict[str, str]]:
    """One turn of a conversation, checked and started before the first frame: its frames bare (the private route
    and the widget) or, `logged`, as thread-stream envelopes whose every frame is a log row first (chat_frames).
    A `public_key` caller (the widget) chooses bases as the agent's publicKeyMay lets it, which its route checks."""
    row = await _thread_row(rt, me, thread_id)
    if not body.content.strip() and not body.regenerate:
        raise ValidationFailed("Type a message first.")
    if caller == "trusted":
        turn = parse(body.overrides, "turn")
        require_choosing_kbs(me, turn.knowledge_base_ids if turn else None)
    agent = await _turn_agent(rt, me, row)
    prepared = await _prepare_message(rt, me, row, agent, body)
    return await _reply(rt, me, row, agent, prepared, run_id=run_id, logged=logged)


async def require_reply_use(rt: Runtime, me: Principal, meta: Json, team_id: str | None) -> None:
    """chat.run in the conversation's agent's team (`meta`, else the thread's `team_id`), checked wherever a reply
    starts (a message, a regenerate, a retry) or is stopped and where the agent's question is answered, as starting
    the conversation checks it: reading it is chat.view alone. A test conversation is the builder's own check of an
    agent and skips it, as at its start. A budget continue and an approval keep their own rules (owner or chat.manage;
    the review policy)."""
    if meta.get("test"):
        return
    require_chat_use(me, team_id=await reply_team(rt, meta, team_id))


async def _turn_agent(rt: Runtime, me: Principal, row: StoredThread) -> AgentDefinition:
    """The agent a new reply in the conversation runs on, refused when no model is configured or the agent is no
    longer live."""
    meta = _meta(row)
    await require_reply_use(rt, me, meta, row.team_id)
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.")
    # A widget conversation serves the version its deployment pins; every other one the live version.
    pinned = meta.get("agentVersion") if meta.get("deploymentId") else None
    test = bool(meta.get("test"))
    tested = (
        await _test_agent(rt, me, str(meta.get("agentId")), cast(int | None, meta.get("testVersion"))) if test else None
    )
    if pinned is not None and await live_agent(rt, str(meta.get("agentId"))) is None:
        # The pin chooses the version only: a paused or withdrawn agent takes no new turns on a widget conversation.
        await refuse_new_turns(rt, str(meta.get("agentId")))
        raise Unprocessable("This conversation's agent is no longer live.")
    agent = (
        tested
        if test
        else await pinned_definition(rt, str(meta.get("agentId")), int(cast(str | int | float, pinned)))
        if pinned is not None
        else await live_agent(rt, str(meta.get("agentId")))
    )
    if agent is None:
        await refuse_new_turns(rt, str(meta.get("agentId")))
        raise Unprocessable("This conversation's agent is no longer live.")
    # A conversation from before per-conversation caps takes them now.
    await ensure_budget(rt, row.id, agent)
    return agent


@dataclass
class _Prepared:
    """What one reply runs on, as a message or a retry prepares it."""

    graph_input: Json
    question: str
    effective: EffectiveSettings
    # The messages before the question, which memory extraction reads.
    transcript: Sequence[MessageDraft]
    learns: bool
    user_message: ChatMessage | None = None
    # The messages the reply takes the place of, recorded as superseded once its run has started.
    replaced: list[str] = field(default_factory=list[str])
    # What could not be read of the attached files, told at the reply's end.
    notes: list[str] = field(default_factory=list[str])
    kind: str = "input"
    # A retry's `retries` and `turn`, recorded on its run beside the input.
    journal: Json | None = None
    # The id the reply's model calls and writes key on: the run's own unless it retries a failed reply.
    turn_id: str | None = None


async def _prepare_message(
    rt: Runtime, me: Principal, row: StoredThread, agent: AgentDefinition, body: SendInput
) -> _Prepared:
    """A message's reply: the graph input built from the conversation so far, the message and its settings."""
    if body.selection is not None and body.selection.revision is not None:
        raise Unavailable("Checking a choice against the revision it was made on is not built yet.")
    if body.answer is not None and (body.selection or body.regenerate or body.edit):
        raise ValidationFailed("An answer is sent on its own, not with a selection, a regenerate or an edit.")
    thread_id, meta = row.id, _meta(row)
    pinned = meta.get("agentVersion") if meta.get("deploymentId") else None
    test = bool(meta.get("test"))
    current = (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id]

    # The choice taken stands as the open document and part, whatever the message came with.
    answered: Json | None = None
    left: list[str] = []
    if body.answer is not None:
        body, answered, left = await _answered(rt, me, row, current, body)

    question = body.content.strip()
    user_message: ChatMessage | None = None
    replaced: list[str] = []
    # Think harder: alone (the quick reply), the reply before it again on the deeper model, once; inside a message
    # ("think harder - what should we do next?"), that message answered on the deeper model.
    last = next((m for m in reversed(current) if m.role == "assistant"), None)
    alone = question.strip(" .!?").lower() == THINK_HARDER.lower()
    think = (
        not body.regenerate
        and bool(rt.settings.think_harder_alias)
        and THINK_HARDER_ASK.search(question) is not None
        and (last is not None or not alone)
    )
    # Thinking harder about a reply that changed a document would apply its edit again, so it is asked afresh.
    if think and alone and last is not None and not await _changed_one(rt, me, row, current, _asked(current, last.id)):
        body = body.model_copy(update={"regenerate": last.id})
    if body.regenerate:
        i = next((n for n, m in enumerate(current) if m.id == body.regenerate), None)
        if i is None:
            raise NotFound("Message")
        prior_user = next((n for n in range(i - 1, -1, -1) if current[n].role == "user"), None)
        if prior_user is None:
            raise Unprocessable("There is no question before that reply to answer again.")
        question, asked_message = current[prior_user].content, current[prior_user].id
        transcript, replaced = current[:prior_user], [m.id for m in current[i:]]
        await _refuse_changed(rt, me, row, current, _asked(current, body.regenerate))
    else:
        transcript = current
        if body.edit:
            i = next((n for n, m in enumerate(current) if m.id == body.edit), None)
            if i is None:
                raise NotFound("Message")
            transcript, replaced = current[:i], [m.id for m in current[i:]]
            await _refuse_changed(rt, me, row, current, {m.id for m in current[i:] if m.role == "user"})
        user_message = ChatMessage(
            id=new_id("m"), role="user", content=question, at=now_iso(), attachments=body.attachments or None
        )
        asked_message = user_message.id

    graph_input: Json = {
        "agent_id": agent.id,
        **({"agent_version": agent.version} if pinned is not None else {}),
        **({"test_agent": agent.model_dump(mode="json")} if test else {}),
        "message": question,
        # Whichever try at it this is; `user_message_id` below is a message this run adds to the chat.
        "asked_message": asked_message,
        "history": [
            *with_questions(within_limit(await _compacted(rt, thread_id, meta, history_for(agent.id, transcript))))
        ],
        "requested_by": me.email,
        "asker": me.email,
        "time_zone": known_zone(body.time_zone),
        "open_document": item_id(body.open_document),
        "chosen_part": chosen_part(s.pieces, s.words, s.after)
        if (s := body.selection) and item_id(body.open_document)
        else None,
        "chat_documents": [*documents_of(meta, transcript)],
        # Set below when the conversation or the message names bases. Sent either way: the thread keeps the last value
        # it was given, which may be the choice made for another agent.
        "kb_ids": None,
        # The agent the person named answers, not the one an earlier message was handed to.
        **({"active_agent": None} if meta.get("agentNamed") else {}),
        # Kept with the run, so the question reads as answered only once a reply to the answer exists.
        **({"answered": answered} if answered else {}),
        **({"not_documents": [*left]} if left else {}),
        "sent_at": sent_now(),
    }
    # The / menu needs skills: view in the conversation's team; a part picked earlier keeps loading only while the
    # person still holds it.
    try:
        can(caller_of(me), "skills", "view", team=str(row.team_id), what="the team's skills", code="forbidden")
        may_pick = True
    except Forbidden:
        if body.skill is not None:
            raise
        may_pick = False
    last = next((m for m in reversed(transcript) if m.role == "assistant"), None)
    earlier = cast(list[Json], history_entry(last).get("skills") or []) if last is not None else []
    team = str(row.team_id or "")
    if (turn := await skill_turn(rt, agent, body.skill, earlier, team=team, may_pick=may_pick)) is not None:
        # A SkillTurn is a TypedDict of JSON values, kept on the run input as it is.
        graph_input["skill_turn"] = cast(Json, turn)
    # The settings this turn runs on: the agent's limits, then the thread's overrides, then this message's; a value
    # outside the limits is a 422 naming the field and no run starts.
    thread_overrides = ChatOverrides.model_validate(row.overrides) if row.overrides else None
    turn_overrides = parse(body.overrides, "turn")
    effective = resolve_settings(
        limits_for(agent, rt.settings.model_alias),
        agent.default_kb_ids,
        thread=thread_overrides,
        turn=turn_overrides,
        widgets_per_turn=agent.widgets_per_turn,
    )
    if "knowledgeBaseIds" in effective.sources:
        graph_input["kb_ids"] = [*effective.knowledge_base_ids]
    elif meta.get("kbIds"):
        # The bases picked when the thread was started stay outside the resolver: one the agent has since lost is
        # answered as withdrawn (agent_wrapper._granted), not refused on every message.
        started = [str(k) for k in cast(list[Any], meta["kbIds"])]
        graph_input["kb_ids"] = [*started]
        effective = effective.model_copy(
            update={"knowledge_base_ids": started, "sources": {**effective.sources, "knowledgeBaseIds": "started"}}
        )
    if think:
        # The person chose the deeper model for this one reply; the agent's own allowed models are its builder's.
        effective = effective.model_copy(
            update={"model": rt.settings.think_harder_alias, "sources": {**effective.sources, "model": "think_harder"}}
        )
    graph_input["settings"] = effective.model_dump(mode="json", by_alias=True)
    if user_message is not None:
        graph_input["user_message_id"] = user_message.id
        if user_message.attachments:
            graph_input["attachments"] = [a.model_dump(mode="json", by_alias=True) for a in user_message.attachments]
    # Kept on the run as they were sent, beside the settings resolved from them.
    if row.overrides:
        graph_input["thread_overrides"] = row.overrides
    if meta.get("attachments"):
        graph_input["thread_attachments"] = meta["attachments"]
    if turn_overrides is not None:
        graph_input["overrides"] = turn_overrides.model_dump(mode="json", by_alias=True, exclude_none=True)
    # Files attached to this message or earlier in the thread: named to the agent with their ids, their text read
    # through documents-service and cited like knowledge.
    asked = list(body.attachments or [])
    earlier = [a for m in transcript if m.role == "user" for a in m.attachments or []]
    notes: list[str] = []
    if asked or earlier:
        reader = cast(ChatAttachmentReader | None, rt.chat_attachments)
        if reader is None:
            raise Unavailable("Attached files are read through Files, which this installation does not run.")
        read = await reader.read(current_tenant(), str(row.team_id), asked=asked, earlier=earlier, person=caller_of(me))
        notes = read.notes
        graph_input["attached_files"] = [
            {"fileId": f.file_id, "name": f.name, **({"unread": f.unread} if f.unread else {})} for f in read.files
        ]
        if read.passages:
            graph_input["attached_passages"] = [*read.passages]
    return _Prepared(
        graph_input=graph_input,
        question=question,
        effective=effective,
        transcript=transcript,
        # A test remembers nothing about the builder.
        learns=not body.regenerate and agent.memory_enabled and not test,
        user_message=user_message,
        replaced=replaced,
        notes=notes,
    )


def _asked(current: Sequence[ChatMessage], reply: str) -> set[str]:
    """The messages that asked for `reply` and for every reply after it."""
    at = next((n for n, m in enumerate(current) if m.id == reply), len(current))
    first = next((n for n in range(at - 1, -1, -1) if current[n].role == "user"), at)
    return {m.id for m in current[first:] if m.role == "user"}


async def _changed_one(
    rt: Runtime, me: Principal, row: StoredThread, current: Sequence[ChatMessage], asked: set[str]
) -> bool:
    """Whether any reply to the messages `asked`, one since replaced included, saved a document. Asked of the store
    as it is now, so a save that landed after the reply ended counts."""
    gateway = rt.tools
    # Asked only when a reply being replaced made a call that can save one, so no other reply waits on Files.
    first = next((n for n, m in enumerate(current) if m.id in asked), len(current))
    wrote = any(
        c.name in WRITES_DOCUMENT or c.name.startswith(AGENT_TOOL_PREFIX)
        for m in current[first:]
        for c in m.tool_calls or []
    )
    if gateway is None or not wrote:
        return False
    turns: list[str] = []
    for run in await graph_store(rt).runs(row.id):
        kept = json_object(run.input)
        if json_object(kept.get("input")).get("asked_message") in asked:
            turns.append(str(kept.get("turn") or run.id))
    if not turns:
        return False
    try:
        with acting_for(me):
            return bool(await gateway.written_turns([*dict.fromkeys(turns)]))
    except (ServiceCallError, ServiceUnreachable, GatewayRefused) as e:
        raise Unavailable("What that reply changed could not be read; try again shortly.") from e


async def _refuse_changed(
    rt: Runtime, me: Principal, row: StoredThread, current: Sequence[ChatMessage], asked: set[str]
) -> None:
    if await _changed_one(rt, me, row, current, asked):
        raise Conflict(
            "That reply changed a document, so it is not written again; its change would be made twice.",
            code="changed_document",
        )


async def _answered(
    rt: Runtime, me: Principal, row: StoredThread, current: Sequence[ChatMessage], body: SendInput
) -> tuple[SendInput, Json, list[str]]:
    """An answer to "which one?": the message as it then runs, what is kept of the answer, and the documents the
    person did not take. Only the person asked gives it, once. Words typed instead set no limit."""
    answer = cast(QuestionAnswer, body.answer)
    require_asker(me, str(_meta(row).get("ownerEmail") or ""), what="the agent's question")
    question = chat_answer.asked(current, answer.question_id)
    kept: Json = {"questionId": question.id, "choiceId": answer.choice_id, "text": answer.text}
    if answer.choice_id is None:
        return body, kept, []
    choice = chat_answer.taken(question, answer.choice_id)
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.")
    # The read tool answers only inside a chat turn; a read records nothing under this one.
    agent, turn = f"agent:{_meta(row).get('agentId')}", f"answer:{question.id}"
    with acting_for(me), acting_as(agent, turn=turn):
        found = await chat_answer.there(rt.ports.tools, choice)
    if not found:
        await EventLog(graph_store(rt).engine).append(
            thread_id=row.id,
            team_id=row.team_id,
            run_id=None,
            type_=chat_answer.CHOICE_GONE,
            data={"questionId": question.id, "choiceId": choice.id},
        )
        raise Unprocessable("What that choice names is no longer there.", code="choice_gone")
    part = DocumentSelection(pieces=[choice.piece_id]) if choice.piece_id else None
    chosen = body.model_copy(update={"open_document": choice.document_id, "selection": part})
    return chosen, kept, chat_answer.not_taken(question, choice)


async def _prepare_retry(rt: Runtime, me: Principal, row: StoredThread, message_id: str) -> _Prepared:
    """A failed reply run again from its run's stored input as it was, under the turn id of its first attempt: a
    model call answered before the failure hashes and keys the same, so models-service answers it from its record,
    and a write sent before it keeps its key (docs/design/agents-v2/chat-retry.md)."""
    thread_id = row.id
    current = (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id]
    i = next((n for n, m in enumerate(current) if m.id == message_id), None)
    if i is None or current[i].role != "assistant" or current[i].run_id is None:
        raise NotFound("Message")
    failed = current[i]
    failed_run = cast(str, failed.run_id)
    run = await graph_store(rt).run(failed_run)
    if refused := retry_refusal(failed, latest=i == len(current) - 1, kind=run.kind if run is not None else None):
        code, sentence = refused
        raise Conflict(sentence, code=code)
    assert run is not None
    # A reply still being written is refused as run_active where the run starts (_start_run), as for any send.
    if await chat_turns.unfinished(rt, failed_run):
        raise Conflict("The failed reply is still closing; try again in a moment.", code="turn_unfinished")
    journal = json_object(run.input)
    given = json_object(journal.get("input"))
    await _refuse_changed(rt, me, row, current, {str(given.get("asked_message"))})
    asked = next((n for n in range(i - 1, -1, -1) if current[n].role == "user"), 0)
    return _Prepared(
        graph_input=given,
        question=str(given.get("message") or ""),
        effective=EffectiveSettings.model_validate(given.get("settings") or {}),
        transcript=current[:asked],
        # A test remembers nothing about the builder.
        learns=not _meta(row).get("test"),
        replaced=[failed.id],
        kind="retry",
        journal={"retries": run.id, "turn": str(journal.get("turn") or run.id)},
        turn_id=str(journal.get("turn") or run.id),
    )


async def chat_retry(
    rt: Runtime, me: Principal, thread_id: str, message_id: str, *, run_id: str | None = None
) -> AsyncIterator[dict[str, str]]:
    """A failed reply run again from the call that failed, checked and started before the first frame, its frames
    as thread-stream envelopes. A run id used before replays that run's frames, as a message's does."""
    row = await _thread_row(rt, me, thread_id)
    store = graph_store(rt)
    if run_id is not None and (existing := await store.run(run_id)) is not None:
        if existing.thread_id != row.id or existing.status == "running":
            raise Conflict("That run id is already in use.", code="run_active")
        return chat_frames.follow(rt, me, row, run_id, 0, live=False)
    agent = await _turn_agent(rt, me, row)
    prepared = await _prepare_retry(rt, me, row, message_id)
    return await _reply(rt, me, row, agent, prepared, run_id=run_id, logged=True)


async def _reply(
    rt: Runtime,
    me: Principal,
    row: StoredThread,
    agent: AgentDefinition,
    prepared: _Prepared,
    *,
    run_id: str | None,
    logged: bool,
) -> AsyncIterator[dict[str, str]]:
    """Starts the prepared reply's run and answers its frames: bare (the private route and the widget) or, `logged`,
    as thread-stream envelopes whose every frame is a log row first (chat_frames)."""
    thread_id, meta = row.id, _meta(row)
    question, effective = prepared.question, prepared.effective
    run_id = run_id or new_id("run")
    turn_id = prepared.turn_id or run_id
    graph_input: Json = {**prepared.graph_input, "chat_turn": turn_id}
    transcript, user_message, notes = prepared.transcript, prepared.user_message, prepared.notes
    run_id, thread_row, graph, turn = await _start_run(
        rt, thread_id, graph_input, run_id, kind=prepared.kind, journal=prepared.journal, turn_id=prepared.turn_id
    )
    replaced = prepared.replaced
    if replaced:
        # The supersede rule: the replaced turns stay in the log and drop out of the conversation.
        await EventLog(graph_store(rt).engine).append(
            thread_id=thread_id,
            team_id=row.team_id,
            run_id=None,
            type_="superseded",
            data={"messageIds": replaced, "byRun": run_id},
        )
    patch: Json = {"lastMessageAt": now_iso()}
    # A retry runs the failed reply's input again, so an agent named since still waits for a message.
    if meta.get("agentNamed") and prepared.kind == "input":
        patch["agentNamed"] = None
    if beside := graph_input.get("open_document"):
        patch |= about_documents(meta, str(beside))
    if meta.get("title") == NEW_TITLE:
        patch["title"] = question if len(question) <= 48 else question[:47].rstrip() + "…"
    await update_meta(rt, thread_id, **patch)

    # Every turn's settings, for the audit trail as `run.settings` and on the reply for whoever reads it later.
    await EventLog(graph_store(rt).engine).append(
        thread_id=thread_id, team_id=row.team_id, run_id=run_id, type_="run.settings", data=effective.wire()
    )
    assistant = MessageDraft(
        id=assistant_id(run_id),
        role="assistant",
        content="",
        at=now_iso(),
        settings=effective,
        agent_id=agent.id,
        agent_name=agent.name,
        run_id=run_id,
        turn_id=turn_id,
    )
    builder = AssistantBuilder(
        rt.catalog,
        assistant,
        titles=await tool_titles(rt),
        think_alias=rt.settings.think_harder_alias,
        opens=lambda team: may_open_helper(me, team),
    )

    learns = prepared.learns and agent.memory_enabled

    async def learn(into: asyncio.Future[Extraction]) -> None:
        """What the person said about themselves, read while the reply is written: the extraction needs only the
        messages so far, and run after the reply it held the reply's end back by a whole model call. Its outcome,
        failure included, is read by finish_learning, so it never fails the turn early."""
        try:
            found = await start_learning(
                rt, me, agent, team_id=str(row.team_id), thread_id=thread_id, message=question, history=transcript
            )
        except Exception as e:
            if not into.done():
                into.set_exception(e)
        else:
            if not into.done():
                into.set_result(found)

    async def run_turn(frames: asyncio.Queue[dict[str, str] | BaseException | None]) -> None:
        """The reply, run to its end whether or not anyone still reads it: a reader who leaves (a closed tab, a dropped
        connection) stops reading, never the run, so its model calls and cost are recorded and its lease let go."""
        failed: BaseException | None = None
        queue = chat_turns.turn_queue(rt)
        try:
            async with asyncio.TaskGroup() as group:
                renewing = group.create_task(_renew(queue, turn))
                extraction: asyncio.Future[Extraction] | None = None
                child = None
                if learns:
                    extraction = asyncio.get_running_loop().create_future()
                    child = group.create_task(learn(extraction))
                try:
                    if logged:
                        async for item in chat_frames.logged(rt, me, row, run_id, reply(extraction)):
                            frames.put_nowait(item)
                    else:
                        # Sent as they come and logged once the reply ends or fails, so a reattach to this run reads
                        # the same chat.* rows a thread-stream turn leaves, up to where it stopped.
                        sent: list[ChatStreamEvent] = []
                        try:
                            async for frame in reply(extraction):
                                sent.append(frame)
                                frames.put_nowait(_frame(await chat_frames.seen(rt, me, row, frame)))
                        finally:
                            for frame in sent:
                                await chat_frames.log_frame(rt, row, run_id, frame)
                finally:
                    renewing.cancel()
                    if child is not None:
                        child.cancel()
        except BaseExceptionGroup as group_failed:
            failed = group_failed.exceptions[0]
        except Exception as e:
            failed = e
        # Ended here, a failure included: the reply is told and recorded, so no worker continues it.
        await queue.done(turn, status="failed" if failed is not None else "done")
        if failed is not None:
            log.warning("chat_turn_failed", thread_id=thread_id, run_id=run_id, error=type(failed).__name__)
        frames.put_nowait(failed)

    async def stream() -> AsyncIterator[dict[str, str]]:
        frames: asyncio.Queue[dict[str, str] | BaseException | None] = asyncio.Queue()
        _keep(run_turn(frames), f"chat_turn:{run_id}")
        while (item := await frames.get()) is not None:
            if isinstance(item, BaseException):
                raise item
            yield item

    async def reply(extraction: asyncio.Future[Extraction] | None) -> AsyncIterator[ChatStreamEvent]:
        """The turn's frames as written; what this reader may see of each is applied as it is sent."""
        yield StartEvent(user_message=user_message, message_id=assistant.id, run_id=run_id)
        # The turn runs for this person: a workflow tool is offered and started only if they may start it.
        # The turn's id keys its model calls and writes, so a worker that continues it pays and sends nothing twice.
        cards: list[ChatStreamEvent] = []
        with acting_for(me), step_calls(turn_id):
            async with aclosing(
                execute(rt, thread_row, graph, graph_input=graph_input, run_id=run_id, kind=prepared.kind)
            ) as run:
                async for e in run:
                    await chat_frames.draw_helper_step(rt, builder, e)
                    for out in builder.apply_run_event(e):
                        # A card's values are as its task shows them to this reader: real only to whoever may decide it.
                        w = getattr(out, "widget", None)
                        if isinstance(w, ApprovalWidget) and w.state in ("pending", "awaiting_second"):
                            cards.append(out)
                            continue
                        yield out
        # A waiting card is sent once the run has ended and its interrupt is checkpointed, so whether this reader may
        # decide it reads the wait itself, as the thread read does. A person who may decide their own write gets
        # Approve on it and the write waits for that click: an approval is always a decision someone made.
        for out in cards:
            yield out
        if notes:
            # What could not be read, told in the reply, and kept in the log so a reload says the same.
            note = "".join(f"\n\n_{n}_" for n in notes)
            await EventLog(graph_store(rt).engine).append(
                thread_id=thread_id, team_id=row.team_id, run_id=run_id, type_="text", data=note
            )
            for out in builder.apply("text", note):
                yield out
        await update_meta(rt, thread_id, lastMessageAt=now_iso())
        await store_summary(rt, thread_id)
        if extraction is not None and not assistant.error:
            # What the person said about themselves is kept for their next chat with this agent.
            saved = await finish_learning(
                rt, me, agent, extraction, team_id=str(row.team_id), thread_id=thread_id, run_id=run_id
            )
            builder.apply("memory", {"saved": saved})
        if assistant.error:
            # A refusal with a code carries models-service's own sentence; a failure without one carries an exception's
            # text, which stays on the stored message for the builder and is never streamed to the person.
            # A missing code is our own fault, never the model's, so it reads `internal_error` and Try again is not
            # offered; the streamed partial carries the sentence too (a reload reads the stored text).
            err = run_error(assistant.error_code or "internal_error", assistant.error)
            said = assistant.error if assistant.error_code else err.user_message
            # The live reply is the latest: Retry is offered on it by the rule the thread read applies on a reload.
            assistant.can_retry = retry_refusal(assistant, latest=True, kind=prepared.kind) is None
            partial = assistant if assistant.error_code else assistant.model_copy(update={"error": said})
            yield ErrorEvent(message=said, partial=partial, code=err.code, kind=err.kind, retryable=err.retryable)
        else:
            yield DoneEvent(message=assistant, modes=builder.modes)

    # The caller wraps it with `sep="\n"`: the console splits frames on a blank line made of "\n\n".
    return stream()


def _keep(coro: Coroutine[Any, Any, None], name: str) -> None:
    """A turn that outlives its request, held so it is not collected mid-run (`_TURNS`)."""
    running = asyncio.create_task(coro, name=name)
    _TURNS.add(running)
    running.add_done_callback(_TURNS.discard)


async def conversation_turn(
    rt: Runtime,
    me: Principal,
    row: StoredThread,
    body: SendInput | None,
    *,
    budget: BudgetAnswer | None,
    run_id: str | None,
) -> AsyncIterator[dict[str, str]]:
    """A conversation's turn on the thread stream: a message, or an answer to its spent budget, its frames as
    envelopes (chat_frames). A run id used before replays that run's frames, for a reader who may read the
    conversation. The budget answer reads the conversation by the team rule only and checks its own rule (owner or
    chat.manage, chat_budget.start_answer), so an admin raises a cap on a conversation they cannot read; its reply
    streams to them from the log as the run writes it."""
    store = graph_store(rt)
    if run_id is not None and (existing := await store.run(run_id)) is not None:
        if existing.thread_id != row.id or existing.status == "running" or not may_read(_meta(row), me):
            raise Conflict("That run id is already in use.", code="run_active")
        return chat_frames.follow(rt, me, row, run_id, 0, live=False)
    if budget is not None:
        started, resume = await start_answer(rt, me, row.id, budget)
        _keep(run_answer(rt, row.id, started, resume), f"chat_budget:{started}")
        return chat_frames.follow(rt, me, row, started, 0)
    assert body is not None
    return await chat_turn(rt, me, row.id, body, run_id=run_id, logged=True)


async def _renew(queue: WorkQueue, turn: Work) -> None:
    """Keeps this process's claim on the turn while it runs, as the thread's lease is kept: a lapsed claim is what a
    dead process looks like to the workers."""
    while True:
        await asyncio.sleep(queue.ttl / 3)
        try:
            if not await queue.renew(turn):
                return
        except Exception as e:  # A blip is tried again at the next beat.
            log.warning("chat_turn_renew_failed", turn=turn.id, error=type(e).__name__)


@router.put("/threads/{thread_id}/messages/{message_id}/feedback")
async def feedback(rt: Rt, me: Me, thread_id: str, message_id: str, body: FeedbackInput, _: Tx) -> JSONResponse:
    row = await changeable_thread(rt, me, thread_id, "edit")
    messages = (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id]
    at = next((n for n, m in enumerate(messages) if m.id == message_id), None)
    if at is None:
        raise NotFound("Message")
    fb = body.feedback.model_dump(mode="json", exclude_none=True) if body.feedback else None
    await EventLog(graph_store(rt).engine).append(
        thread_id=thread_id,
        team_id=row.team_id,
        run_id=None,
        type_="feedback",
        data={"messageId": message_id, "feedback": fb},
    )
    asked = next((m.content for m in reversed(messages[:at]) if m.role == "user"), "")
    # Knowledge documents only: a file attached to the conversation belongs to no base.
    cited = [{"itemId": one.document_id} for one in messages[at].citations or [] if not one.file_id]
    if body.feedback is not None and body.feedback.rating == "down" and asked and cited:
        await EventLog(graph_store(rt).engine).append(
            thread_id=thread_id,
            team_id=row.team_id,
            run_id=None,
            type_=REPORTED,
            data={"question": asked, "reason": body.feedback.reason or "", "cited": cited},
        )
    return ok(None)


_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _offered(asked: FormWidgetField, value: str) -> str:
    """`value` as kept, when it is an answer `asked` takes: an offered choice, a number or a date."""
    options = [o.strip() for o in asked.options or []]
    match asked.type:
        case "select":
            fits, need = value in options, "one of its choices"
        case "boolean":
            fits, need = value in ("Yes", "No"), "Yes or No"
        case "multi":
            picked = list(dict.fromkeys(p for line in value.split("\n") if (p := line.strip())))
            fits, need = all(p in options for p in picked), "only its choices"
            value = "\n".join(picked)
        case "number":
            fits, need = bool(_NUMBER.fullmatch(value)), "a number, with no separators"
        case "date":
            fits, need = bool(_DATE.fullmatch(value)), "a date as YYYY-MM-DD"
            if fits:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    fits = False
        case _:
            return value
    if not fits:
        raise ValidationFailed(f"{asked.label} needs {need}.")
    return value


async def _answer(
    rt: Runtime, me: Principal, row: StoredThread, *, message_id: str, widget: FormWidget, action: object
) -> FormWidget:
    """The agent's question, answered once by the person it asked, the thread's own person, under the rule for sending
    a message: anyone else is refused, and a second answer leaves the first standing. The console then sends the answer
    line as that person's next message, which the agent goes on from; nothing waits on a run."""
    meta = _meta(row)
    if not may_read(meta, me):
        raise NotFound("Widget")
    await require_reply_use(rt, me, meta, row.team_id)
    require_asker(me, str(meta.get("ownerEmail") or ""), what="the agent's question")
    if not isinstance(action, SubmitAction):
        raise ValidationFailed("A question is answered with its form, not approved or rejected.")
    if widget.state != "open":
        raise Conflict("This question was already answered.", code="already_answered")
    keys = {f.key for f in widget.fields}
    missing = [f.label for f in widget.fields if f.required and not (action.values.get(f.key) or "").strip()]
    if missing:
        raise ValidationFailed(f"Fill in {', '.join(missing)}.")
    values = {k: v.strip() for k, v in action.values.items() if k in keys}
    for asked in widget.fields:
        if value := values.get(asked.key):
            values[asked.key] = _offered(asked, value)
    await EventLog(graph_store(rt).engine).append(
        thread_id=row.id,
        team_id=row.team_id,
        run_id=None,
        type_=ANSWERED,
        data={"messageId": message_id, "widgetId": widget.id, "values": values, "by": me.email, "byName": me.name},
    )
    messages = (await messages_of(rt, [row.id], reader=person_of(me), me=me))[row.id]
    return next(
        w
        for m in messages
        if m.id == message_id
        for w in m.widgets or []
        if w.id == widget.id and isinstance(w, FormWidget)
    )


# The console answers a question card here; a public route must exist before this one is removed.
@router.post("/threads/{thread_id}/messages/{message_id}/widgets/{widget_id}/actions")
async def widget_action(
    *, rt: Rt, me: Me, thread_id: str, message_id: str, widget_id: str, raw: Annotated[dict[str, Any], Body()]
) -> JSONResponse:
    """An approval widget's decision goes through Reviews' decide, like every review-owned step: requester check,
    step-up for money, the approval token, then the resume, whose reply is a new assistant message. An approver who is
    not the chat's owner decides here too, so the owner rule is left to the review policy; the team rule holds. Off
    the request transaction: the resume runs the model."""
    row = await _thread_row(rt, None, thread_id)
    message = next(
        (m for m in (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id] if m.id == message_id),
        None,
    )
    widget = next((w for w in (message.widgets or []) if w.id == widget_id), None) if message else None
    if widget is None:
        raise NotFound("Widget")
    action = _ACTION.validate_python(raw)
    if isinstance(widget, FormWidget) and widget.tool == ASK_TOOL:
        return ok((await _answer(rt, me, row, message_id=message_id, widget=widget, action=action)).wire())
    if not isinstance(widget, ApprovalWidget):
        raise ValidationFailed("This widget has no actions.")
    if not isinstance(action, ApproveAction | RejectAction):
        raise ValidationFailed("An approval is approved or rejected, not submitted.")
    if widget.state not in ("pending", "awaiting_second"):
        raise Conflict("This approval was already decided.")
    if isinstance(action, RejectAction) and not action.reason.strip() and not widget.ask_first:
        raise ValidationFailed("Give a reason for rejecting.")
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.")
    await hitl_facade.decide(
        rt,
        me,
        thread_id,
        decision="approved" if isinstance(action, ApproveAction) else "rejected",
        approval_id=action.approval_id or widget.approval_id,
        # A Deny on an app that asks before changes needs no reason; the agent is told the person said no.
        reason=(action.reason.strip() or ("the person in the chat chose Deny" if widget.ask_first else ""))
        if isinstance(action, RejectAction)
        else None,
        step_up_token=action.step_up_token if isinstance(action, ApproveAction) else None,
        for_chat=bool(action.for_chat) if isinstance(action, ApproveAction) else False,
    )
    await update_meta(rt, thread_id, lastMessageAt=now_iso())
    decided = next(
        m for m in (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id] if m.id == message_id
    )
    card = next(w for w in decided.widgets or [] if w.id == widget_id)
    if isinstance(card, ApprovalWidget):
        card = await plan_waits.card_as_seen_by(rt, me, row, card)
        card = hitl_facade.card_as_seen_by(me, card, row.team_id)
    return ok(card.wire())
