# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The documents a chat is about, read as they are when a message is answered. The agent is told them with the message,
so it knows what each one is called, its id and what the person typed in it since the last reply."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from uuid import uuid4

from ops_agent_kernel.ports import ToolExecutor, ToolOutcome
from ops_agent_kernel.types import DataBlock, ToolGrant
from ops_contracts.knowledge_answer import escape
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object

from .common import item_id

log = get_logger("ops_agents.graphs.chat_items")

# The most documents one message carries, the last the chat met, and the most characters of their text together.
MAX_ITEMS = 8
TEXT_CHARS = 24_000
# A slow read leaves a document out rather than holding the reply: the agent can still read it itself.
WAIT_S = 5.0
# The block the model reads them in.
TAG = "items"
HEAD = ("id", "kind", "title", "revision", "version")


def open_revision(items: Sequence[Json]) -> int | None:
    """The revision the document open beside the chat was read at; None when it was not read."""
    read = next((i.get("revision") for i in items if i.get("openBesideTheChat")), None)
    return read if isinstance(read, int) else None


async def left_as_it_was(
    tools: ToolExecutor, grants: Sequence[ToolGrant], document: str | None, before: int | None
) -> bool:
    """Whether `document`, at revision `before` when the message was sent, still reads at it. Goes by the
    document and not by the reply's calls, since a helper agent or a workflow can make the change. False when either
    read failed, so nothing is claimed, and when the person typed in it meanwhile, which moved it too."""
    if before is None:
        return False
    return open_revision(await chat_items(tools, grants, None, document)) == before


async def _viewed(tools: ToolExecutor, view: ToolGrant, document: str, asked: Json) -> ToolOutcome | None:
    """What the view tool answers of `document`; None when it could not be asked."""
    try:
        async with asyncio.timeout(WAIT_S):
            # A key of its own each time: a call sent again under one key may be answered from the first.
            return await tools.execute(
                view.name, {"id": document, **asked}, key=f"items:{uuid4().hex}", approval_token=None
            )
    # Read again after the reply, so a raise here would fail a reply whose edit is already saved. A cancel is no
    # Exception and still ends the turn.
    except Exception as e:
        # The type and the id only: an answer's text is the document's.
        log.warning("chat_document_unread", document=document, error=type(e).__name__)
        return None


async def part_gone(tools: ToolExecutor, grants: Sequence[ToolGrant], document: str, chosen: Json) -> bool:
    """Whether none of the pieces `chosen` names, the one to add after among them, is still in `document`. False when
    it cannot be read, so nothing is claimed."""
    view = next((g for g in grants if g.read_anew), None)
    if view is None:
        return False
    named = [chosen["after"]] if "after" in chosen else chosen["pieces"]
    got = await _viewed(tools, view, document, {"pieces": named})
    if got is None or got.ok or json_object(got.output).get("code") != "not_found":
        return False
    # A document that is gone answers the same, and then nothing is known of its parts.
    return open_revision(await chat_items(tools, grants, None, document)) is not None


async def saved_in(written: Callable[[Sequence[str]], Awaitable[list[str]]], turn: str) -> bool:
    """Whether any document holds a save of the reply `turn`, a helper's included. False when it cannot be asked:
    the reply then does not say so, and replacing it asks again."""
    try:
        async with asyncio.timeout(WAIT_S):
            return bool(await written([turn]))
    # Asked after the reply, so a raise here would fail a reply whose edit is already saved.
    except Exception as e:
        log.warning("chat_changes_unread", turn=turn, error=type(e).__name__)
        return False


def data_block(items: Sequence[Json]) -> DataBlock | None:
    """The documents as the model reads them before the message: each a line of JSON with the `number` the person
    sees."""
    if not items:
        return None
    return DataBlock(
        TAG,
        "The documents of this conversation as they are now, newer than anything said about them earlier.",
        "One with its pieces here needs no reading before you change it: edit from its revision. "
        "A piece id belongs to the one document it is listed under. The person sees the same numbers on the tabs.",
        [escape(json.dumps(i, ensure_ascii=False)) for i in items],
    )


async def chat_items(
    tools: ToolExecutor,
    grants: Sequence[ToolGrant],
    documents: Sequence[str] | None,
    beside: str | None,
    chosen: Json | None = None,
) -> list[Json]:
    """Each document in the order the chat met it, with its text while there is room: the one open beside the chat
    first, then the last met. `number` is its place in the chat, as on its tab, so one left out (gone, or not to be
    read) moves no other's. `chosen` is the part of the open one the message is about.
    None for an agent that holds no tool to read them."""
    view = next((g for g in grants if g.read_anew), None)
    if view is None:
        return []
    named: list[str] = [*(documents or []), *([beside] if beside else [])]
    met = [d for d in dict.fromkeys(named) if item_id(d)]
    others = [d for d in met if d != beside][-(MAX_ITEMS - 1) :]
    wanted = [d for d in met if d == beside or d in others]

    async def read(document: str) -> Json | None:
        got = await _viewed(tools, view, document, {})
        return json_object(got.output) or None if got and got.ok else None

    async with asyncio.TaskGroup() as group:
        reading = {d: group.create_task(read(d)) for d in wanted}
    found = {d: item for d, task in reading.items() if (item := task.result())}
    room, whole = TEXT_CHARS, set[str]()
    for d in sorted(found, key=lambda d: (d == beside, wanted.index(d)), reverse=True):
        size = len(json.dumps(found[d], ensure_ascii=False))
        if size <= room:
            room -= size
            whole.add(d)
    return [
        {
            "number": met.index(d) + 1,
            **(item if d in whole else {k: item[k] for k in HEAD if k in item}),
            **({"openBesideTheChat": True, **({"chosen": chosen} if chosen else {})} if d == beside else {}),
        }
        for d, item in found.items()
    ]
