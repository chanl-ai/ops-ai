# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The "which one?" question: a message that fits more than one document or part is answered with a question whose
choices the server names. The model sends ids only; each label is made from the document as the read tool answers it
now, for the person asking, so a choice cannot name what is not in this chat or what they may not read. The turn ends
at the question, as with ask_person. The kernel offers and ends it (types.Question); what it asks is here."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from hashlib import sha256
from uuid import uuid4

from ops_agent_kernel.ports import ToolExecutor
from ops_agent_kernel.types import Question, ToolGrant
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_list, json_object

NAME = "ask_which_one"
# The key the question is kept under on the call's view, which the conversation read draws it from.
VIEW = "documentQuestion"
MIN_CHOICES, MAX_CHOICES = 2, 6
LABEL_CHARS = 80
READ_S = 5.0
# What a change listed in the same model step as the question is told instead of running.
HELD = "Not run: this step also asks the person which one was meant. Wait for their answer."

GRANT = ToolGrant(
    NAME,
    "kernel",
    "Ask which document or part the person meant, when their words fit more than one of this chat's documents or "
    "parts. Send the question and 2 to 6 choices, each a documentId and, for one part of it, the pieceId. Your reply "
    "ends with the question and nothing is changed.",
    "read",
    {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "choices": {
                "type": "array",
                "minItems": MIN_CHOICES,
                "maxItems": MAX_CHOICES,
                "items": {
                    "type": "object",
                    "properties": {"documentId": {"type": "string"}, "pieceId": {"type": "string"}},
                    "required": ["documentId"],
                },
            },
        },
        "required": ["question", "choices"],
    },
)

# A document as the read tool answers it, asked for one named part or for itself; None when it cannot be read.
Read = Callable[[str, str], Awaitable[Json | None]]


def which_one(tools: ToolExecutor, grants: Sequence[ToolGrant], items: Sequence[Json]) -> Question | None:
    """The question for a turn told of `items`; None with none, or for an agent that holds no tool to read them."""
    view = next((g for g in grants if g.read_anew), None)
    if view is None or not items:
        return None

    async def read(document: str, piece: str) -> Json | None:
        arguments: Json = {"id": document, **({"pieces": [piece]} if piece else {})}
        try:
            async with asyncio.timeout(READ_S):
                got = await tools.execute(view.name, arguments, key=f"which:{uuid4().hex}", approval_token=None)
        # A read that hangs is told to the model as one it may not make; the executor answers its own failures.
        except TimeoutError:
            return None
        return json_object(got.output) or None if got.ok else None

    async def ask(arguments: Json, asked_at: str) -> tuple[Json | None, str | None]:
        return await given(arguments, items, read, asked_at)

    return Question(GRANT, VIEW, ask, HELD)


def _refused(document: str) -> str:
    return (
        f"Nothing was asked: {document} is not a document of this chat that can be read, or it has no such part. "
        "Offer this chat's documents and parts you have read in them."
    )


def _words(piece: Json) -> str:
    found = next((v for k in ("text", "title", "alt", "name", "label") if isinstance(v := piece.get(k), str) and v), "")
    return " ".join((found or str(piece.get("kind") or "part").capitalize()).split())


def _cut(text: str) -> str:
    return text if len(text) <= LABEL_CHARS else text[: LABEL_CHARS - 1] + "…"


async def given(arguments: Json, items: Sequence[Json], read: Read, asked_at: str) -> tuple[Json | None, str | None]:
    """The question as the message keeps it, or (None, what the model is told to fix). `asked_at` names the run and the
    call: a model may give a later call an id it used before, and the answer is found by this one."""
    text = str(arguments.get("question") or "").strip()
    if not text:
        return None, "Send the question to ask."
    chosen = [json_object(c) for c in json_list(arguments.get("choices"))]
    pairs = list(dict.fromkeys((str(c.get("documentId") or ""), str(c.get("pieceId") or "")) for c in chosen))
    if not MIN_CHOICES <= len(pairs) <= MAX_CHOICES:
        return None, f"Send {MIN_CHOICES} to {MAX_CHOICES} different choices."
    in_chat = {str(i.get("id")) for i in items}
    named: list[tuple[str, Json]] = []
    for document, piece in pairs:
        # One part a read: an answer asked for several leaves out those that do not fit in it.
        if document not in in_chat or (item := await read(document, piece)) is None:
            return None, _refused(document)
        parts = {str(p.get("id")): p for p in map(json_object, json_list(item.get("pieces")))}
        if piece and piece not in parts:
            return None, _refused(document)
        named.append((" ".join(str(item.get("title") or "Untitled").split()), parts.get(piece, {})))
    choices: list[JsonValue] = []
    for n, ((document, piece), (title, part)) in enumerate(zip(pairs, named, strict=True), 1):
        label = f"{title}: {_words(part)}" if piece else title
        choice: Json = {"id": f"c{n}", "documentId": document, "label": _cut(label)}
        if piece:
            choice["pieceId"] = piece
        choices.append(choice)
    return {"id": f"q_{sha256(asked_at.encode()).hexdigest()[:24]}", "text": text, "choices": choices}, None
