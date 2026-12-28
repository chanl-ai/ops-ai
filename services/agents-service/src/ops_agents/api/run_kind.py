"""Whether a thread's calls are made as test or as live, which picks the app account they use. One rule for every run
of the thread: its first, one that goes on after an approval, a timer or a restart, and the approvals it asks for.

A chat's own mark says it. A thread another one started (a helper agent's, a workflow's) keeps its starter's kind in
its metadata from the moment it is opened."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, cast

from ops_service_kit.http import Json

from ..activities.gateway import LIVE, TEST
from ..store.graphs import GraphStore
from .agent_input import is_agent_graph

# The metadata key of a started thread that holds its kind. Only the server writes it (routers.graphs.SERVER_META).
KIND: Final = "environment"


async def kind_of(store: GraphStore, thread: Mapping[str, object]) -> str | None:
    """`thread` is a stored thread as its row. A thread opened without the mark takes the kind of the thread that
    started it; when that one cannot be read it is test, which never reaches a live account. An agent's own thread is
    live. None for a workflow started on its own: its calls name no kind, and the gateway takes them as a test's."""
    seen: set[str] = set()
    while True:
        meta = cast(Json, thread.get("meta") or {})
        if meta.get("chat"):
            return TEST if meta.get("test") else LIVE
        starter = cast(str | None, thread.get("parent_thread_id"))
        if starter is None:
            return LIVE if is_agent_graph(str(thread["graph"])) else None
        if meta.get(KIND) in (TEST, LIVE):
            return str(meta[KIND])
        seen.add(str(thread["id"]))
        above = await store.thread_row(starter) if starter not in seen else None
        if above is None:
            return TEST
        thread = above.model_dump()


async def handed_on(store: GraphStore, starter: Mapping[str, object]) -> Json:
    """The mark for the metadata of a thread `starter` opens."""
    kind = await kind_of(store, starter)
    return {KIND: kind} if kind is not None else {}
