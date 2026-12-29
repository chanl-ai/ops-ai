"""A conversation on the documented routes: the thread routes read, change and hide it, and three agents-tag routes
answer the chat's pickers. Each route calls the chat handler that owns the job, so the checks (chat.view first, then
chat.edit or chat.delete; chat.run for the pickers) and the answers are the private routes' own until those go."""

from __future__ import annotations

from typing import Annotated, TypeAlias

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from sse_starlette import EventSourceResponse

from ops_contracts.chat import (
    BulkDeleteInput,
    BulkResult,
    BulkUpdateInput,
    ChatAgent,
    ChatOverrides,
    ChatThread,
    ChatThreadPatch,
    FeedbackInput,
    TeamDefaultAgent,
    TeamDefaultAgentInput,
    ThreadSettings,
)
from ops_identity.fastapi import Tx
from ops_service_kit.http import Envelope, In, OptionsPage, Out
from ops_store import isolation

from ..auth import Principal, principal, require_chat_use
from ..chat_attachments import FILES_OFFERED
from ..chat_threads import CHAT_GRAPH
from ..deps import Runtime, runtime
from ..envelope import ok
from ..runs import graph_store
from ..schemas import SSE_RESPONSE, ThreadView
from ..sse import event_stream
from . import chat, chat_connectors, chat_settings
from .graphs import thread_for, thread_view

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040

router = APIRouter(prefix="/v1/threads", dependencies=[Depends(principal)])
targets_router = APIRouter(prefix="/v1", dependencies=[Depends(principal)])


class UnreadableConversation(Out):
    """Another person's conversation in a team the reader is in: whose it is stays unsaid, and `teamId` names the team
    to switch to when the reader's own conversation is in another of their teams."""

    id: str
    readable: bool
    team_id: str | None = None
    team_name: str | None = None


# The request bodies as `In`s: the shared chat shapes sit in ops_contracts, below the kit, so they cannot subclass
# `In` themselves; each public body adds it here and is still the shape the chat handler takes.


class DefaultAgentIn(In, TeamDefaultAgentInput):
    pass


class BulkUpdateIn(In, BulkUpdateInput):
    pass


class BulkDeleteIn(In, BulkDeleteInput):
    pass


class ConversationPatchIn(In, ChatThreadPatch):
    pass


class FeedbackIn(In, FeedbackInput):
    pass


class OverridesIn(In, ChatOverrides):
    pass


class RetryIn(In):
    """A retry's own run id, so a dropped stream reattaches to it as a message's does."""

    run_id: str | None = None


# ── the chat's pickers ──


@targets_router.get("/chat-targets", name="chat_targets", tags=["agents"], response_model=Envelope[list[ChatAgent]])
async def chat_targets(rt: Rt, me: Me) -> JSONResponse:
    """The agents New chat offers the caller: the team's live agents with their bases and starter prompts. A person
    needs chat.run in the team; an API key holds no chat cell and is refused."""
    return await chat.agents(rt, me)


@targets_router.get("/chat-targets/options", name="chat_options", tags=["agents"], response_model=Envelope[OptionsPage])
async def chat_options(  # noqa: PLR0917 - FastAPI reads each query parameter from the signature
    rt: Rt,
    me: Me,
    search: str = "",
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ids: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """The composer's `@` list: the team's published agents that are not paused, searched on name."""
    return await chat.agent_options(rt, me, search=search, cursor=cursor, limit=limit, ids=ids)


@targets_router.get(
    "/chat-targets/connectors",
    name="chat_connectors",
    tags=["agents"],
    response_model=Envelope[chat_connectors.ChatConnectors],
)
async def chat_connectors_for(
    rt: Rt, me: Me, agent_id: Annotated[str | None, Query(alias="agentId")] = None
) -> JSONResponse:
    """A new chat's connectors before it exists: the agent's (the team's default when none is named), every one on."""
    return await chat_connectors.new_chat_connectors(rt, me, agent_id=agent_id)


class ChatLimits(Out):
    """How much a client offers for one chat message."""

    # OPS_CHAT_FILES_PER_MESSAGE, above which a message is refused with 422 `too_many_files`; 50 where it is not set,
    # and then a message with more is taken.
    files_per_message: int


@targets_router.get("/chat-targets/limits", name="chat_limits", tags=["agents"], response_model=Envelope[ChatLimits])
async def chat_limits(rt: Rt, me: Me) -> JSONResponse:
    """How many files a client offers for one chat message: the number this installation set, above which a message is
    refused, or 50 when it set none; a message with more is then still taken. A person needs chat.run in the team, as
    for the other pickers."""
    require_chat_use(me, team_id=me.team_id or None)
    return ok(
        ChatLimits(files_per_message=rt.settings.chat_files_per_message or FILES_OFFERED).model_dump(by_alias=True)
    )


@targets_router.get("/default-agent", name="get_default", tags=["agents"], response_model=Envelope[TeamDefaultAgent])
async def get_default(rt: Rt, me: Me, tx: Tx) -> JSONResponse:
    """The agent the caller's team starts chats on (chat.run in the team); `canChange` is chat.manage."""
    return await chat.get_default_agent(rt, me, tx)


@targets_router.put("/default-agent", name="update_default", tags=["agents"], response_model=Envelope[TeamDefaultAgent])
async def update_default(rt: Rt, me: Me, body: DefaultAgentIn, tx: Tx) -> JSONResponse:
    """chat.manage in the team: where every member's new chat starts."""
    return await chat.set_default_agent(rt, me, body, tx)


# ── a conversation on the thread routes ──


@router.post("/bulk-update", name="bulk_update", tags=["threads"], response_model=Envelope[BulkResult])
async def bulk_update(rt: Rt, me: Me, body: BulkUpdateIn, tx: Tx) -> JSONResponse:
    """Pin, unpin, archive or restore conversations: chat.edit on each, which is skipped with its reason otherwise."""
    return await chat.bulk_update(rt, me, body, tx)


@router.post("/bulk-delete", name="bulk_delete", tags=["threads"], response_model=Envelope[BulkResult])
async def bulk_delete(rt: Rt, me: Me, body: BulkDeleteIn, tx: Tx) -> JSONResponse:
    """Hide conversations: chat.delete on each, which is skipped with its reason otherwise."""
    return await chat.bulk_delete(rt, me, body, tx)


@router.get(
    "/{thread_id}",
    name="get",
    tags=["threads"],
    response_model=Envelope[ChatThread | UnreadableConversation | ThreadView],
)
async def get_thread(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """A conversation with its messages, for its reader (chat.view); another person's in a team the reader is in
    answers `readable: false`; a hidden one is not found. Any other thread answers its ThreadView, read as the thread
    list reads it."""
    async with isolation.request_transaction():
        row = await graph_store(rt).thread_row(thread_id)
    if row is None or row.graph == CHAT_GRAPH:
        return await chat.get_thread(rt, me, thread_id)
    async with isolation.request_transaction():
        found, _ = await thread_for(rt, me, thread_id)
    return ok(thread_view(found, me))


@router.patch("/{thread_id}", name="update", tags=["threads"], response_model=Envelope[ChatThread])
async def update_thread(rt: Rt, me: Me, thread_id: str, body: ConversationPatchIn) -> JSONResponse:
    """Rename, pin, archive, change bases or hand over a conversation: chat.edit; a hand-over also needs chat.run in
    the new agent's team. A thread that is not a conversation is not found."""
    return await chat.update_thread(rt, me, thread_id, body)


@router.delete("/{thread_id}", name="delete", tags=["threads"], status_code=204, response_class=Response)
async def delete_thread(rt: Rt, me: Me, thread_id: str, tx: Tx) -> Response:
    """Hide a conversation (chat.delete); the thread and its audit stay. A thread that is not one is not found."""
    await chat.delete_thread(rt, me, thread_id, tx)
    return Response(status_code=204)


@router.patch(
    "/{thread_id}/messages/{message_id}",
    name="messages_update",
    tags=["threads"],
    status_code=204,
    response_class=Response,
)
async def update_message(  # noqa: PLR0917 - FastAPI reads each parameter from the signature
    rt: Rt, me: Me, thread_id: str, message_id: str, body: FeedbackIn, tx: Tx
) -> Response:
    """Rate a reply in one's conversation (chat.edit)."""
    await chat.feedback(rt, me, thread_id, message_id, body, tx)
    return Response(status_code=204)


@router.post(
    "/{thread_id}/messages/{message_id}/retry",
    name="messages_retry",
    tags=["threads"],
    response_model=None,
    response_class=EventSourceResponse,
    responses=SSE_RESPONSE,
)
async def retry_message(rt: Rt, me: Me, thread_id: str, message_id: str, body: RetryIn) -> EventSourceResponse:
    """Run a failed reply again from the call that failed, streamed as a message's reply is: the checks of sending a
    message (chat.run, the conversation's owner rule), then 409 when the reply is not the latest, did not fail on a
    retryable error, or its run or its queue row is still open. No request transaction: the reply calls models while
    it streams."""
    run_id = body.run_id
    return event_stream(await chat.chat_retry(rt, me, thread_id, message_id, run_id=run_id))


@router.get("/{thread_id}/settings", name="settings_get", tags=["threads"], response_model=Envelope[ThreadSettings])
async def get_settings(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """The conversation's limits, overrides and effective settings (chat.view)."""
    return await chat_settings.get_settings(rt, me, thread_id)


@router.patch(
    "/{thread_id}/settings", name="settings_update", tags=["threads"], response_model=Envelope[ThreadSettings]
)
async def update_settings(rt: Rt, me: Me, thread_id: str, body: OverridesIn) -> JSONResponse:
    """Change the conversation's overrides (chat.edit): a field sent as null clears it and one left out is kept, so
    only the fields the caller set are passed on."""
    sent = body.model_dump(mode="json", by_alias=True, exclude_unset=True)
    return await chat_settings.patch_settings(rt, me, thread_id, sent)


@router.get(
    "/{thread_id}/connectors",
    name="connectors_list",
    tags=["threads"],
    response_model=Envelope[chat_connectors.ChatConnectors],
)
async def list_connectors(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """The conversation's connectors and whether it uses each (chat.view)."""
    return await chat_connectors.get_connectors(rt, me, thread_id)


@router.put(
    "/{thread_id}/connectors",
    name="connectors_update",
    tags=["threads"],
    response_model=Envelope[chat_connectors.ChatConnectors],
)
async def update_connectors(rt: Rt, me: Me, thread_id: str, body: chat_connectors.ConnectorsIn) -> JSONResponse:
    """Which connectors the conversation leaves out, as the whole set (chat.edit)."""
    return await chat_connectors.set_connectors(rt, me, thread_id, body)
