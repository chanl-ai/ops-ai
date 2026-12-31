"""What a paused reply is sent again when it goes on, and the same pause without some of it. The caller decides what its
agent may still read: nothing here knows who that is. Read and written through the loop's own form of a pause
(strands_loop/state.py), whose package is large, so it is imported only when a pause is looked at."""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import cast

from ops_service_kit.http import Json, JsonValue

from .context import PAST_CALL
from .contract import DECLINED, PASSAGES_WITHHELD, RESULT_WITHHELD
from .kernel import KERNEL_TOOLS, NOT_PLANNED, NOT_WANTED, UNFINISHED

# The passages found beside a question, as context.py writes them before the person's words and after the attached
# files. A passage's own text is escaped, so it cannot end its block.
_FOUND = re.compile(r"\A(<attachments>\n.*?\n</attachments>\n\n)?(?:<knowledge>\n\[.*?\n</knowledge>\n\n)+", re.DOTALL)


@dataclass(frozen=True)
class KeptResult:
    """What a tool returned to a call the pause keeps. `earlier`: an earlier reply made the call."""

    call_id: str
    tool: str
    arguments: Json
    output: JsonValue
    earlier: bool


def results(history: bytes) -> list[KeptResult]:
    """The results the pause keeps, oldest first, without what no tool returned: the kernel's own tools, and a change
    that was refused for want of a plan or that a person declined."""
    from .strands_loop import state  # noqa: PLC0415 - module docstring

    return [
        KeptResult(c.call_id, c.tool, c.arguments, _output(c.told), c.call_id.startswith(PAST_CALL))
        for calls in state.steps_of_calls(history)
        for c in calls
        if c.told is not None
        and c.tool not in KERNEL_TOOLS
        and c.told not in (NOT_PLANNED, NOT_WANTED)
        and not c.told.startswith(DECLINED)
    ]


def _output(told: str) -> JsonValue:
    try:
        return cast(JsonValue, json.loads(told))
    except ValueError:
        return told


def questions(history: bytes) -> dict[int, str]:
    """What a person asked, by its place in the pause, as the model was sent it: the paused reply's own question is the
    last. What the kernel said to have a reply finished is not among them."""
    from .strands_loop import state  # noqa: PLC0415 - module docstring

    return {at: q for at, q in enumerate(state.questions(history)) if not q.startswith(UNFINISHED)}


def has_passages(question: str) -> bool:
    return _FOUND.match(question) is not None


def without(history: bytes, calls: Collection[str], passages: Collection[int]) -> bytes:
    """The pause with one line in place of what the calls of these ids returned, and one in place of the passages
    found beside the questions at these places."""
    if not calls and not passages:
        return history
    from .strands_loop import state  # noqa: PLC0415 - module docstring

    return state.rewritten(history, dict.fromkeys(calls, RESULT_WITHHELD), dict.fromkeys(passages, _without_passages))


def _without_passages(question: str) -> str:
    return _FOUND.sub(lambda m: f"{m.group(1) or ''}<knowledge>\n{PASSAGES_WITHHELD}\n</knowledge>\n\n", question)
