"""A person's memories: `/v1/me/memories` lists, corrects, exports, forgets, takes back and erases what
agents remember about the caller, and only the caller. A forget can be taken back for 30 days; an erase is final.
There is no route that reads another person's memories: an admin manages the agent's memory setting, not what it holds
about people.

Every route answers in one request transaction (`Tx`): it reads and writes this service's database only, so a
correction's new value, the old one superseded and the audit line land together or not at all."""

from __future__ import annotations

from typing import Annotated, TypeAlias

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from ops_access import can
from ops_identity.fastapi import Tx
from ops_service_kit.errors import NotFound, ValidationFailed
from ops_service_kit.http import Envelope, In, Json, ListResult, Out
from ops_service_kit.listing import ListQuery

from ...store.memories import ACTIVE, FORGOTTEN, PERSON, Memories, MemoryRecord
from ...store.tenancy import current_team
from ..auth import Principal, caller_of, principal
from ..deps import Runtime, runtime
from ..envelope import ok
from ..memory import person_of
from ..runs import graph_store
from ..schemas import MemoryExport, MemoryView

router = APIRouter(prefix="/v1/me/memories", dependencies=[Depends(principal)])

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040


class Forgotten(Out):
    forgotten: int


class MemoryCorrection(In):
    value: str = Field(min_length=1, max_length=2000)


def require_memory_access(me: Principal, *, owner: str, edit: bool) -> None:
    """ops_access on memories whose subject is `owner`: chat.view to read, memory.edit to correct or forget, a cell of
    its own so a policy can tighten edits without touching chat. Every role holds both for its own memories only; an
    API key, which is no person and has no memories, is refused."""
    area, action = ("memory", "edit") if edit else ("chat", "view")
    can(caller_of(me), area, action, owner=owner, what="your memories", from_any_team=True)


def _store(rt: Runtime, me: Principal, *, edit: bool = False) -> Memories:
    """The caller's own memories, after require_memory_access with the caller as their subject."""
    require_memory_access(me, owner=me.email, edit=edit)
    return Memories(graph_store(rt).engine)


def _view(rt: Runtime, r: MemoryRecord) -> Json:
    # Built by hand, not through MemoryView: its `kind` names three kinds and a memory is saved with any of KINDS.
    agent = rt.catalog.agent_in_flight(r.agent_id) or rt.catalog.agent(r.agent_id)
    return {
        "id": r.id,
        "agentId": r.agent_id,
        "agentName": agent.name if agent else r.agent_id,
        "kind": r.kind,
        "key": r.key,
        "value": r.value,
        "confidence": r.confidence,
        "source": r.source,
        "sourceThreadId": r.source_thread_id,
        "createdAt": r.created_at,
    }


@router.get("", response_model=Envelope[ListResult[MemoryView]])
async def list_memories(
    rt: Rt,
    me: Me,
    _: Tx,
    q: ListQuery,
    agent_id: Annotated[str | None, Query(alias="agentId")] = None,
    kind: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """One page of what agents remember about the caller, newest first, on the shared list contract: `search` matches
    the key and the value, `agentId` keeps what that agent uses (its own and every agent's) and `kind` those kinds."""
    del agent_id, kind  # Read from `q.filters`; declared so the document and the SDKs name them.
    # The team the request acts in, named: team_visible passes every team for a caller acting in none.
    listed = await _store(rt, me).page(person_of(me), q, team_id=current_team() or me.team_id)
    return ok({**listed, "data": [_view(rt, MemoryRecord.model_validate(r)) for r in listed["data"]]})


@router.patch("/{memory_id}", name="correct", tags=["memory"], response_model=Envelope[MemoryView])
async def correct_memory(rt: Rt, me: Me, _: Tx, memory_id: str, body: MemoryCorrection) -> JSONResponse:
    """Replaces a memory's value with the caller's own; the old value is kept as superseded and is no longer loaded."""
    store, person = _store(rt, me, edit=True), person_of(me)
    old = await store.get(person, memory_id)
    if old is None or old.status != ACTIVE:
        raise NotFound("Memory")
    row = await store.save(
        team_id=old.team_id,
        agent_id=old.agent_id,
        person=person,
        kind=old.kind,
        key=old.key,
        value=body.value.strip(),
        confidence=1.0,
        source=PERSON,
        thread_id=old.source_thread_id,
        supersedes_id=memory_id,
        confirmed=True,
    )
    await store.audit(
        person,
        "correct",
        actor=me.email,
        agent_id=old.agent_id,
        memory_id=row.id,
        team_id=old.team_id,
    )
    return ok(_view(rt, row))


@router.delete("/{memory_id}", name="forget", tags=["memory"], status_code=204, response_class=Response)
async def forget_memory(rt: Rt, me: Me, _: Tx, memory_id: str) -> Response:
    """Forgets one memory at once: it is no longer used or listed, and is erased with its earlier versions after 30
    days unless taken back; recorded with who and when."""
    if not await _store(rt, me, edit=True).forget(person_of(me), actor=me.email, memory_id=memory_id):
        raise NotFound("Memory")
    return Response(status_code=204)


@router.post("/{memory_id}/confirm", name="confirm", tags=["memory"], response_model=Envelope[MemoryView])
async def confirm_memory(rt: Rt, me: Me, _: Tx, memory_id: str) -> JSONResponse:
    """Keeps a suggested memory: the person said yes under the reply that suggested it, or on the Memory page. It is
    in use from the next turn and replaces the memory it changes. 404 when nothing of the caller's waits under that
    id; saying no is /undo."""
    row = await _store(rt, me, edit=True).accept(person_of(me), memory_id, actor=me.email)
    if row is None:
        raise NotFound("Memory")
    return ok(_view(rt, row))


@router.post("/{memory_id}/undo", name="undo", tags=["memory"], status_code=204, response_class=Response)
async def undo_memory(rt: Rt, me: Me, _: Tx, memory_id: str) -> Response:
    """Takes back a memory: one forgotten in the last 30 days is in use again; one a reply just saved is forgotten,
    and the memory it replaced, if any, is in use again."""
    store, person = _store(rt, me, edit=True), person_of(me)
    row = await store.get(person, memory_id)
    if row is None:
        raise NotFound("Memory")
    if row.status == FORGOTTEN:
        undone = await store.restore(person, memory_id, actor=me.email)
    else:
        undone = await store.undo(person, memory_id, actor=me.email)
    if not undone:
        raise NotFound("Memory")
    return Response(status_code=204)


@router.post("/{memory_id}/erase", name="erase", tags=["memory"], status_code=204, response_class=Response)
async def erase_memory(rt: Rt, me: Me, _: Tx, memory_id: str) -> Response:
    """Erases a memory now, with every earlier version; it cannot be taken back."""
    if not await _store(rt, me, edit=True).erase(person_of(me), memory_id, actor=me.email):
        raise NotFound("Memory")
    return Response(status_code=204)


@router.delete("", response_model=Envelope[Forgotten])
async def forget_agent_memories(
    rt: Rt, me: Me, _: Tx, agent_id: Annotated[str | None, Query(alias="agentId")] = None
) -> JSONResponse:
    """Forgets everything one agent remembers about the caller."""
    if not agent_id:
        raise ValidationFailed("Name the agent whose memories to forget (agentId).", code="agent_required")
    return ok({"forgotten": await _store(rt, me, edit=True).forget(person_of(me), actor=me.email, agent_id=agent_id)})


@router.get("/export", response_model=Envelope[MemoryExport])
async def export_memories(rt: Rt, me: Me, _: Tx) -> JSONResponse:
    """Everything agents remember about the caller and every forget and correction, as one JSON document."""
    store, person = _store(rt, me), person_of(me)
    rows = await store.current(person, None, limit=10_000)
    await store.audit(person, "export", actor=me.email, agent_id="*", team_id=current_team() or me.team_id)
    audit = [a.model_dump() for a in await store.audit_rows(person)]
    return ok({"person": person, "memories": [_view(rt, r) for r in rows], "audit": audit})
