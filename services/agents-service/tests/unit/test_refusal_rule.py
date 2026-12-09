"""The rule that says a reply refuses to answer, over a fixed set of sentences: a refusal about the source itself or
in the first person is one; a fact about the world that happens to be negative, or a bare "documents" or "sources",
is an answer and keeps its citation."""

from __future__ import annotations

import pytest

from ops_contracts.knowledge_answer import states_no_answer

KEEPS = [
    "Accepted identity documents do not include a library card [1].",
    "Supporting documents do not have to be notarised [2].",
    "Approved funding sources do not include personal loans [1].",
    "If the teller cannot find the account, the request goes to operations [1].",
    "Fees not stated in the schedule are waived [3].",
    "The policy does not cover flood damage [1].",
    "The daily limit does not cover wires sent abroad [1].",
    "We do not have a minimum balance on the basic account [2].",
    "These documents do not have to be originals; certified copies are accepted [1].",
    "A passport is required. The documents do not include a utility bill older than three months [1].",
    "This document does not cover contractors; it applies to employees only [1].",
    # A cited answer with a gap beside it still answers: a refusing sentence leaves a cited one behind, or a refusing
    # clause sits inside a cited sentence, or "we cannot find" is a condition rather than a refusal.
    "The refund window is 30 days [1]. I could not find a limit for gift cards.",
    "If we cannot find your order within 5 days, we refund it in full [2].",
    "The warranty is two years [1], but the provided documents do not state who pays shipping.",
    "The refund window is 30 days [1]; the provided documents do not state a gift card limit.",
]
DECLINES = [
    "The provided context doesn't mention the refund window [1].",
    "The knowledge base has no information about that [1].",
    "There is no information in the passages about that [2].",
    "None of the passages state the owner [1].",
    "This isn't covered in the provided documents [1].",
    "The knowledge provided does not specify who runs the ticket handling service [1].",
    "I could not find that.",
    "I could not find that in the knowledge base.",
    "The provided documents do not mention a late fee [1].",
    "The given sources don't specify a fee for that [1].",
    "The knowledge provided does not specify who runs the ticket handling service. [1]",
    "Unfortunately, I could not find that [1].",
    "However, the provided documents do not mention a late fee [1].",
]


@pytest.mark.parametrize("said", KEEPS)
def test_a_negative_fact_about_the_world_is_an_answer(said: str) -> None:
    assert not states_no_answer(said), said


@pytest.mark.parametrize("said", DECLINES)
def test_a_reply_that_says_the_source_lacks_the_answer_is_a_refusal(said: str) -> None:
    assert states_no_answer(said), said
