"""How an answer from knowledge is shown to a model and held to a base's answer settings, shared by the agents kernel's
turn and kb-service's query route so both number passages, read citations and withhold an uncited answer the same way.
No model client and no service: only text in and text out."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol

# A tag naming any data block, opening or closing, in any letter case or spacing: text inside one block must neither end
# it nor start another, or words from a file or a passage would read to the model as outside the data.
_BLOCK_TAG = re.compile(r"<(?=\s*/?\s*(?:knowledge|attachments)\b)", re.IGNORECASE)
_MARKER = re.compile(r"\[(\d{1,2})\]")


class BlockPassage(Protocol):
    @property
    def title(self) -> str: ...
    @property
    def section(self) -> str: ...
    @property
    def version(self) -> object: ...
    @property
    def text(self) -> str: ...


def escape(content: str) -> str:
    """`content` for inside a data block, with every data block tag in it broken by a backslash after the `<`."""
    return _BLOCK_TAG.sub("<\\\\", content)


def knowledge_block(passages: Sequence[BlockPassage], *, first: int = 1) -> str:
    """The passages numbered from `first`, the numbers an answer cites them by."""
    rows = [
        f"[{i}] {escape(p.title)} — {escape(p.section)} (version {p.version}): {escape(p.text)}"
        for i, p in enumerate(passages, first)
    ]
    return "<knowledge>\n" + "\n".join(rows) + "\n</knowledge>"


def cited_numbers(text: str) -> list[int]:
    """The passage numbers `text` cites as [n], each once, in the order first cited."""
    seen: list[int] = []
    for m in _MARKER.finditer(text):
        n = int(m.group(1))
        if n not in seen:
            seen.append(n)
    return seen


# A written refusal: the answer says the passages do not hold the answer. It takes no [n] markers, so a marker a model
# leaves on it ("... does not specify who runs it [1]") does not turn it into a cited answer.
_NO_ANSWER = re.compile(
    r"\b(?:could not|couldn't|cannot|can't|unable to) find\b|\bnot (?:stated|mentioned) in\b"
    # The source itself is the subject ("The knowledge provided does not specify ..."); a fact about the world
    # ("The policy does not cover flood damage") is an answer and keeps its citation.
    r"|\b(?:knowledge(?: base)?|documents?|context|sources?|passages?|excerpts?)"
    r"(?: (?:provided|given|available|supplied|shown))? (?:does|do|did) not "
    r"(?:contain|specify|state|mention|provide|say|cover|include|have)\b",
    re.I,
)


def states_no_answer(text: str) -> bool:
    """Whether `text` says the knowledge does not hold the answer."""
    return bool(_NO_ANSWER.search(text))


def without_markers(text: str) -> str:
    """`text` with its [n] citation markers taken out."""
    return re.sub(r"\s*\[\d+\]", "", text)


def withholds(shape: str, withhold_uncited: bool) -> bool:
    """Whether a base's answer settings withhold an uncited answer; a base giving back pieces only never does."""
    return withhold_uncited and shape != "chunks"


def withheld(text: str, *, shape: str, withhold_uncited: bool, no_answer_message: str) -> str | None:
    """The base's no-answer message, said instead of `text` when the base withholds an uncited answer and `text` cites
    no passage; None keeps `text`."""
    if not withholds(shape, withhold_uncited) or not no_answer_message or cited_numbers(text):
        return None
    return no_answer_message
