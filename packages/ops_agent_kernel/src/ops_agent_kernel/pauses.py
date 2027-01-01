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

from .context import PAST_CALL, data_block
from .contract import DECLINED, PASSAGES_WITHHELD, RESULT_WITHHELD
from .kernel import KERNEL_TOOLS, NOT_PLANNED, NOT_WANTED, UNFINISHED
from .types import DataBlock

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


def with_data(history: bytes, tag: str, block: DataBlock | None) -> bytes:
    """The pause with the data block `tag` beside the paused reply's own question as `block` has it now, or without
    it for None. A question that was sent no such block is left as it is."""
    asked = questions(history)
    if not asked:
        return history
    from .strands_loop import state  # noqa: PLC0415 - module docstring

    now = data_block(block) + "\n\n" if block else ""
    # What context.py writes before the block. The lines of each are escaped, so none can end its own.
    ahead = r"(?:<attachments>\n.*?\n</attachments>\n\n)?(?:<knowledge>\n.*?\n</knowledge>\n\n)*"
    told = re.compile(rf"\A({ahead})<{tag}>\n.*?\n</{tag}>\n\n", re.DOTALL)
    return state.rewritten(history, {}, {max(asked): lambda q: told.sub(lambda m: m.group(1) + now, q)})


def _without_passages(question: str) -> str:
    return _FOUND.sub(lambda m: f"{m.group(1) or ''}<knowledge>\n{PASSAGES_WITHHELD}\n</knowledge>\n\n", question)
