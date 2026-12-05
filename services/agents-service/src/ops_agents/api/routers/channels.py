"""Deployments (a graph on a channel, with settings) and a thread's inbox of channel messages (E6).

The deployment routes and the inbox read answer in one request transaction (`Tx`): they read and write this service's
database only. Delivering a channel message takes none: it holds the thread's lock on a connection of its own and may
resume the run (`channels.inbox.deliver`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypeAlias

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ops_identity.fastapi import Tx
from ops_service_kit.errors import NotFound, ValidationFailed
from ops_service_kit.http import Envelope, In
from ops_service_kit.ids import now_iso

from ...store.channels import ChannelStore, Deployment
from ..auth import Principal, principal, require_builder
from ..channels.inbox import deliver
from ..chat_threads import may_read_thread
from ..deps import Runtime, runtime
from ..envelope import ok
from ..runs import resolve
from ..schemas import DeploymentPaused, DeploymentView, InboxItem, InboxPosted
from .graphs import BudgetInput

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040


def _require_builder(me: Principal, team_id: str, action: str, area: str = "deployments") -> None:
    """A deployment puts a graph on a channel where customers reach it: a builder or admin
    of the team that owns the deployment or the thread (auth.require_builder); a builder of another team is refused
    with the owning team named. A record no team owns is an admin's."""
    require_builder(me, area=area, team_id=team_id, action=action, what="this deployment")


deployments_router = APIRouter(prefix="/v1/deployments", dependencies=[Depends(principal)])
inbox_router = APIRouter(prefix="/v1/threads", dependencies=[Depends(principal)])


class DeploymentInput(In):
    id: str
    graph: str
    channel: Literal["widget", "api", "mcp"]
    paused: bool = False
    multitask: Literal["enqueue", "reject"] = "enqueue"
    # Default caps for each case the deployment opens (E12).
    budget: BudgetInput | None = None


class PauseInput(In):
    paused: bool


class InboxInput(In):
    kind: Literal["customer_reply"]
    message_key: str
    payload: dict[str, Any]


def _channels(rt: Runtime) -> ChannelStore:
    if rt.channels is None:
        raise ValidationFailed("Channels are not available in this process.")
    return rt.channels


@deployments_router.post("", name="put", tags=["deployments"], response_model=Envelope[DeploymentView], status_code=201)
async def put_deployment(rt: Rt, me: Me, body: DeploymentInput, _: Tx) -> JSONResponse:
    """Creates the deployment in the team acting, or changes one the caller's team owns; it keeps its owning team."""
    held = await _channels(rt).deployment(body.id)
    team = held.team_id if held is not None else me.team_id
    _require_builder(me, team, "change" if held is not None else "create")
    if body.graph not in rt.graphs and not await rt.graph_store.versions(body.graph):  # pyright: ignore[reportOptionalMemberAccess]
        raise ValidationFailed(f"Unknown graph {body.graph}.")
    await _channels(rt).put_deployment(
        Deployment(
            body.id,
            body.graph,
            body.channel,
            body.paused,
            body.multitask,
            body.budget.model_dump(mode="json", exclude_none=True) if body.budget else None,
            team,
        ),
        now_iso(),
    )
    return ok(body.model_dump(mode="json", by_alias=True, exclude_none=True), status=201)


@deployments_router.patch(
    "/{deployment_id}", name="pause", tags=["deployments"], response_model=Envelope[DeploymentPaused]
)
async def pause_deployment(rt: Rt, me: Me, deployment_id: str, body: PauseInput, _: Tx) -> JSONResponse:
    held = await _channels(rt).deployment(deployment_id)
    if held is None:
        raise NotFound(f"Deployment {deployment_id}")
    _require_builder(me, held.team_id, "pause or resume")
    if not await _channels(rt).set_paused(deployment_id, body.paused):
        raise NotFound(f"Deployment {deployment_id}")
    return ok({"id": deployment_id, "paused": body.paused})


@inbox_router.post("/{thread_id}/inbox", response_model=Envelope[InboxPosted])
async def post_inbox(rt: Rt, me: Me, thread_id: str, body: InboxInput) -> JSONResponse:
    """A channel message (a customer's reply) delivered into a waiting thread; the person posting it needs a builder's
    role in the thread's team."""
    row, _ = await resolve(rt, thread_id)
    _require_builder(me, row["team_id"] or me.team_id, "deliver a channel message to", area="workflows")
    outcome, seq = await deliver(rt, thread_id, key=body.message_key, kind=body.kind, payload=body.payload)
    return ok({"threadId": thread_id, "status": outcome, "seq": seq})


@inbox_router.get("/{thread_id}/inbox", response_model=Envelope[list[InboxItem]])
async def get_inbox(rt: Rt, me: Me, thread_id: str, _: Tx) -> JSONResponse:
    """The thread's channel messages, to a caller who may read the thread (`may_read_thread`, as the thread's own
    routes): a teammate's chat, a scoped key's other target, and another team's or tenant's thread are not found."""
    row, _graph = await resolve(rt, thread_id)
    if not may_read_thread(row, me):
        raise NotFound("Thread")
    rows = await _channels(rt).inbox(thread_id)
    return ok(
        [{"seq": r["seq"], "messageKey": r["message_key"], "kind": r["kind"], "status": r["status"]} for r in rows]
    )
