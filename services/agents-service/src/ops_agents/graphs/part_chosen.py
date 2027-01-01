# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A message about a part the person chose in a document: a reply that made no call to change a document is asked for
once more (TurnRequest.check_reply). A model can write "Done" with no call, and the person would believe it. Whether
the reply is also marked as leaving the document unchanged goes by the document's revision (chat_items)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from ops_agent_kernel.types import ToolCallRecord, ToolGrant
from ops_contracts.knowledge_answer import sentences_of

ASK_AGAIN = (
    "No document was changed: your reply made no call to change one. If the person asked for a change, make it now "
    "with the tool, then say in one line what you changed. If they only asked about the text, give your answer again. "
    "If you cannot tell what they want, ask them."
)
# How a question opens. A claim with a question mark on it ("Done, it now says 14%, okay?") opens some other way.
_ASKING = re.compile(
    r"[\s>*_\-\"'(]*(?:which|what|who|whom|whose|where|when|why|how|do|does|did|should|shall|would|could|can|may|is|are"
    r"|was|were|will|have|has|am)\b",
    re.I,
)
# A choice between two things, and the openings of a sentence that reports instead.
_CHOICE = re.compile(r"\bor\b", re.IGNORECASE)
_REPORTS = re.compile(r"^\W*(?:done|updated|changed|rewritten|added|removed|i\b|i')", re.IGNORECASE)


def only_asks_about_a_part(text: str) -> bool:
    """Whether every sentence of `text` is a question that states nothing. It may name figures; each sentence must
    open as a question, or offer a choice ("12% or 14%?") without reporting first."""
    sentences = sentences_of(text)
    if not sentences or not all(s.endswith("?") for s in sentences):
        return False
    return all(_ASKING.match(s) or (_CHOICE.search(s) and not _REPORTS.match(s)) for s in sentences)


def ask_again(grants: Mapping[str, ToolGrant], records: Iterable[ToolCallRecord], text: str) -> str | None:
    """A call that was refused counts as made, a reply that is only a question back to the person needs none, and an
    agent with no tool for it cannot make one."""
    if not any(g.writes_beside for g in grants.values()) or only_asks_about_a_part(text):
        return None
    made = any((g := grants.get(r.tool)) is not None and g.writes_beside for r in records)
    return None if made else ASK_AGAIN
