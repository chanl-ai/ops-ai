"""A chat thread's settings.

Settings: what the thread's agent lets the banker change, the thread's overrides, and the settings every turn starts
from. PATCH merges into the stored overrides: a field sent replaces that field, a field sent as null clears it, a field
left out is kept, so the panel's four controls never wipe knowledge, budget or widget overrides set elsewhere. The
merged result is checked by the resolver against the agent's limits, so a value outside them, or an unknown field, is
a 422 naming the field and nothing is stored. Owner only, like every chat route. A message's attachments are files
uploaded to files-service; the turn reads them (api/chat_attachments.py).

No route here takes the request transaction (`Tx`): the settings reply names the knowledge bases from kb-service, and
a budget answer runs the paused turn on the model, so each store call takes and returns its own connection and none
is held while another party answers.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Annotated, Any, TypeAlias, cast

from fastapi import APIRouter, Body, Depends
from fastapi.responses import JSONResponse

from ops_agents.activities.agent_limits import AgentLimits
from ops_agents.activities.catalog import AgentDefinition
from ops_agents.activities.overrides import limits_for, parse, resolve
from ops_contracts.chat import BudgetAnswer, ChatOverrides, NamedRef, ThreadLimits, ThreadSettings
from ops_service_kit.errors import ApiError, NotFound, Unprocessable
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import now_iso
from ops_store import isolation

from ...store.graphs import StoredThread
from .. import hitl_facade
from ..auth import Principal, principal, require_chat_change
from ..chat_budget import answer as answer_budget
from ..chat_threads import (
    chat_row,
    may_open_document,
    messages_of,
    require_choosing_kbs,
    shown_settings,
    thread_view,
)
from ..deps import Runtime, runtime
from ..envelope import ok
from ..memory import person_of
from ..runs import graph_store
from .chat import thread_agent

router = APIRouter(prefix="/chat", dependencies=[Depends(principal)])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040


async def _thread(rt: Runtime, me: Principal, thread_id: str) -> tuple[StoredThread, AgentDefinition, AgentLimits]:
    row = await chat_row(rt, thread_id, me)
    if row is None:
        raise NotFound("Conversation")
    meta = row.meta_object()
    agent = await thread_agent(rt, me, meta)
    if agent is None:
        raise Unprocessable("This conversation's agent is no longer live.")
    return row, agent, limits_for(agent, rt.settings.model_alias)


async def _view(
    rt: Runtime, me: Principal, row: StoredThread, agent: AgentDefinition, limits: AgentLimits
) -> ThreadSettings:
    """The panel as `me` reads it: the agent's bases, the thread's choice of them and the bases a turn searches are
    named to a knowledge reader only (may_open_document), as the thread read names them."""
    overrides = ChatOverrides.model_validate(row.overrides) if row.overrides else None
    effective = resolve(limits, agent.default_kb_ids, thread=overrides, widgets_per_turn=agent.widgets_per_turn)
    reads = may_open_document(me)
    kb_names: dict[str, str] = {}
    if reads:
        with contextlib.suppress(ApiError):  # kb-service down: the panel still opens, bases show by id
            kb_names = {k.id: k.name for k in await rt.kbs().bases()}
    elif overrides is not None:
        overrides = overrides.model_copy(update={"knowledge_base_ids": None})
    bases = limits.allowed_knowledge_base_ids if reads else []
    return ThreadSettings(
        limits=ThreadLimits(
            allowed_models=limits.allowed_models,
            default_model=limits.default_model,
            temperature_min=limits.temperature.min if limits.temperature else None,
            temperature_max=limits.temperature.max if limits.temperature else None,
            knowledge_bases=[NamedRef(id=k, name=kb_names.get(k, k)) for k in bases],
            switchable_tools=[NamedRef(id=t, name=t) for t in limits.switchable_tool_ids],
            may_add_instructions=limits.callers_may_add_instructions,
            budget_ceiling_usd=limits.budget.ceiling_usd if limits.budget else None,
            switchable_widgets=[
                NamedRef(id=w.widget_id, name=w.name)
                for w in agent.widgets
                if w.widget_id in limits.switchable_widget_ids
            ],
            may_compose=agent.compose,
            widgets_per_turn=agent.widgets_per_turn,
        ),
        overrides=overrides,
        effective=shown_settings(effective, reads),
    )


@router.get("/threads/{thread_id}/settings")
async def get_settings(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """One transaction reads the conversation and its agent; the reply then names the bases from kb-service with none
    open."""
    async with isolation.request_transaction():
        row, agent, limits = await _thread(rt, me, thread_id)
    return ok((await _view(rt, me, row, agent, limits)).wire())


def merge(stored: Json | None, patch: Mapping[str, JsonValue]) -> Json:
    """PATCH semantics on wire (camelCase) keys: sent replaces, null clears, absent keeps."""
    merged = {**(stored or {}), **patch}
    return {k: v for k, v in merged.items() if v is not None}


@router.patch("/threads/{thread_id}/settings")
async def patch_settings(rt: Rt, me: Me, thread_id: str, body: Annotated[dict[str, Any], Body()]) -> JSONResponse:
    """Off the request transaction: the reply names the bases from kb-service. The body stays a JSON object, not a
    model: a field sent as null clears it and one left out is kept, and the resolver names an unknown field (422)."""
    row, agent, limits = await _thread(rt, me, thread_id)
    require_chat_change(me, owner=str(row.meta_object().get("ownerEmail") or ""), team_id=row.team_id, action="edit")
    # What this request chooses, not what the thread already stores: a stored choice is kept, never re-asked.
    chosen = parse({k: v for k, v in body.items() if k == "knowledgeBaseIds"}, "thread")
    require_choosing_kbs(me, chosen.knowledge_base_ids if chosen else None)
    merged = parse(merge(cast(Json | None, row.overrides), body), "thread")
    resolve(
        limits, agent.default_kb_ids, thread=merged, widgets_per_turn=agent.widgets_per_turn
    )  # 422 naming the field, before anything is stored
    stored = (merged.model_dump(mode="json", by_alias=True, exclude_none=True) if merged else None) or None
    await graph_store(rt).set_overrides(thread_id, stored, updated_at=now_iso())
    return ok((await _view(rt, me, row.model_copy(update={"overrides": stored}), agent, limits)).wire())


@router.post("/threads/{thread_id}/budget")
async def budget(rt: Rt, me: Me, thread_id: str, body: BudgetAnswer) -> JSONResponse:
    """Continue (the conversation's owner) or raise (an admin of its team) a spent conversation budget; the paused
    turn then runs and the conversation comes back with its reply. 403 for anyone else, 409 when not paused. Off the
    request transaction: the turn runs the model."""
    await answer_budget(rt, me, thread_id, body)
    row = await chat_row(rt, thread_id, None)
    assert row is not None
    messages = (await messages_of(rt, [thread_id], reader=person_of(me), me=me))[thread_id]
    # An approval card's values as its task shows them to this reader, as the conversation read shows them.
    shown = [hitl_facade.message_as_seen_by(me, m, row.team_id) for m in messages]
    return ok(thread_view(rt, row, shown, me).wire())
