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


# A written refusal: the answer says the knowledge does not hold the answer. It takes no [n] markers, so a marker a
# model leaves on it ("... does not specify who runs it [1]") does not turn it into a cited answer. Only the source
# itself or the first person can be the subject; a negative fact about the world ("The policy does not cover flood
# damage") and a bare "documents" or "sources" ("Accepted identity documents do not include ...") are answers.
# A source noun counts as the source itself only where the answer cannot be about the world: "context", "passages",
# "excerpts" and "the knowledge base" always; "documents", "sources" and "text" only after "provided" or "given",
# because "These documents do not have to be originals" and "the documents do not include a utility bill" state a rule.
_STRONG = r"(?:context|passages?|excerpts?|knowledge(?:\s+base)?(?:\s+(?:provided|given))?)"
_WEAK = r"(?:documents?|sources?|text)"
_SOURCE = (
    rf"(?:(?:the|these|those|this|our)\s+(?:(?:provided|given)\s+)?{_STRONG}"
    rf"|(?:(?:the|these|those|this|our)\s+)?(?:provided|given)\s+(?:{_STRONG}|{_WEAK}))"
)
# A refusing clause starts a sentence or follows a semicolon or colon; one after "but" or "and" sits beside an answer.
_SENTENCE = r"(?:^|[.!?;:]\s+)"
_NEGATED = r"(?:(?:does|do|did)\s+not|doesn't|don't|didn't)"
_SAYS = r"(?:say|state|mention|specify|cover|include|contain|provide|have|list|address|describe)"
_NO_ANSWER = re.compile(
    rf"{_SENTENCE}{_SOURCE}\s+(?:also\s+)?(?:{_NEGATED}\s+{_SAYS}\b|(?:has|have)\s+no\s+information\b)"
    rf"|\bthere\s+is\s+no\s+information\s+in\s+{_SOURCE}"
    rf"|\bnone\s+of\s+{_SOURCE}\s+(?:says?|states?|mentions?|specif(?:y|ies)|covers?|includes?|contains?)\b"
    rf"|\b(?:isn't|is\s+not|aren't|are\s+not)\s+covered\s+in\s+{_SOURCE}"
    rf"|{_SENTENCE}(?:I|we)\s+(?:could\s+not|couldn't|cannot|can't|am\s+unable\s+to|was\s+unable\s+to)\s+find\b",
    re.I,
)


def _sentences(text: str) -> list[str]:
    # A marker after the full stop ("... service. [1]") stays with the sentence it follows.
    return [s for s in re.split(r"(?<=[.!?])\s+(?!\[\d)", text.replace("\u2019", "'").strip()) if s]


def _refuses(sentence: str) -> bool:
    return bool(_NO_ANSWER.search(sentence))


def states_no_answer(text: str) -> bool:
    """Whether `text` says the knowledge does not hold the answer: some sentence refuses, and no sentence beside the
    refusing ones cites a passage. A cited answer that also names a gap ("... [1]. I could not find X.") answers."""
    sentences = _sentences(text)
    refusing = [s for s in sentences if _refuses(s)]
    return bool(refusing) and not any(_MARKER.search(s) for s in sentences if s not in refusing)


def refusal_only(text: str) -> str:
    """The sentences of a refusal that say what was not found, without markers. The rest of a refusal restates passages
    that did not answer the question, uncited, so it is left out."""
    kept = [s for s in _sentences(without_markers(text)) if _refuses(s)]
    return " ".join(kept) if kept else without_markers(text)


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
