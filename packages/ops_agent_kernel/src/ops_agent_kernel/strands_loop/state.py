"""A paused Strands run as bytes the kernel stores opaquely (`Interrupt.history`), so any server can resume it."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from ops_service_kit.http import Json

from ..contract import APPROVED

LOOP = "strands"
# Raised when the snapshot's shape changes; a pause written under another version is refused, never half-read.
VERSION = 1


@dataclass(frozen=True)
class PausedRun:
    snapshot: Json
    interrupt_id: str
    tool_call_id: str


def encode(run: PausedRun) -> bytes:
    return json.dumps(
        {
            "loop": LOOP,
            "version": VERSION,
            "snapshot": run.snapshot,
            "interruptId": run.interrupt_id,
            "toolCallId": run.tool_call_id,
        }
    ).encode()


def decode(blob: bytes) -> PausedRun:
    data = json.loads(blob)
    if data.get("loop") != LOOP or data.get("version") != VERSION:
        raise ValueError(f"not a Strands pause of version {VERSION}")
    return PausedRun(data["snapshot"], data["interruptId"], data["toolCallId"])


@dataclass(frozen=True)
class KeptCall:
    tool: str
    arguments: Json
    # What the model was told of it; None for one that has not run: the call that paused and those asked for after it.
    told: str | None
    call_id: str


def _exchanged(run: PausedRun) -> list[list[Json]]:
    """The content of each message a pause keeps, oldest first. The step that paused is kept apart from the messages,
    with the results of its calls that ran; a pause an older release of the loop library wrote keeps it in the pause's
    context, which the library reads as well. A result is the pause's own object, so changing it changes the pause."""
    data = cast(Json, run.snapshot["data"])
    messages = [*cast(list[Json], data["messages"])]
    paused = cast(Json, data.get("interrupt_state", {}))
    pending = cast(Json, paused.get("pending_tool_execution") or {})
    older = cast(Json, paused.get("context") or {})
    if asked := pending.get("assistant_message") or older.get("tool_use_message"):
        results = cast(list[Json], pending.get("completed_tool_results") or older.get("tool_results") or [])
        messages += [cast(Json, asked), {"role": "user", "content": [{"toolResult": r} for r in results]}]
    return [cast(list[Json], m["content"]) for m in messages]


def _results(parts: list[list[Json]]) -> list[Json]:
    return [cast(Json, b["toolResult"]) for content in parts for b in content if "toolResult" in b]


def steps_of_calls(blob: bytes) -> list[list[KeptCall]]:
    """The calls a pause keeps, by the model step that asked for them, oldest first."""
    parts = _exchanged(decode(blob))
    told: dict[str, str] = {}
    for result in _results(parts):
        said = [str(c["text"]) for c in cast(list[Json], result["content"]) if "text" in c]
        told[str(result["toolUseId"])] = said[-1] if said else ""
    return [
        [
            KeptCall(str(use["name"]), cast(Json, use.get("input") or {}), told.get(call_id), call_id)
            for use in uses
            for call_id in [str(use["toolUseId"])]
        ]
        for content in parts
        if (uses := [cast(Json, b["toolUse"]) for b in content if "toolUse" in b])
    ]


def joined(message: Json) -> str | None:
    """The id of the words a message carries when the person added them during the reply (joining.py). The note is the
    loop library's own place for one: it is kept in a pause and never sent to a model."""
    custom = cast(Json, cast(Json, message.get("metadata") or {}).get("custom") or {})
    return cast("str | None", custom.get("joined"))


def joined_note(words_id: str) -> Json:
    return {"custom": {"joined": words_id}}


def _questions(run: PausedRun) -> list[Json]:
    kept = cast(list[Json], cast(Json, run.snapshot["data"])["messages"])
    asked = [m for m in kept if m["role"] == "user" and joined(m) is None]
    return [b for m in asked for b in cast(list[Json], m["content"]) if "text" in b]


def questions(blob: bytes) -> list[str]:
    """The questions a pause keeps, each as the model was sent it, the paused turn's own last. Words added during the
    reply are none of them."""
    return [str(b["text"]) for b in _questions(decode(blob))]


def rewritten(blob: bytes, told: Mapping[str, str], asked: Mapping[int, Callable[[str], str]]) -> bytes:
    """The same pause with what the model was told of the calls `told` names, by id, replaced, and the questions at
    the places `asked` names (`questions`) changed. A result keeps its call, its status and the note that a person
    approved the call, so every call still has its result."""
    run = decode(blob)
    for result in _results(_exchanged(run)):
        if (said := told.get(str(result["toolUseId"]))) is not None:
            notes = [b for b in cast(list[Json], result["content"])[:-1] if b.get("text") == APPROVED]
            result["content"] = [*notes, {"text": said}]
    for at, block in enumerate(_questions(run)):
        if at in asked:
            block["text"] = asked[at](str(block["text"]))
    return encode(run)
