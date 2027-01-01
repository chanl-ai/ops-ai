"""A set of questions with choices (ops_agent_kernel/ask.py), by failure mode: a set the card cannot draw is let
through; an answer nobody offered, or half an answer, is taken; and the agent reads an answer beside the wrong
question."""

from __future__ import annotations

from typing import Any

import pytest

from ops_agent_kernel import ask as asking

DAY: dict[str, Any] = {
    "key": "day",
    "question": "Which day suits him?",
    "choices": [
        {"label": "Thursday", "detail": "The branch closes at 7", "suggested": True},
        {"label": "Friday"},
    ],
}
TELL: dict[str, Any] = {
    "key": "tell",
    "question": "Who should be told?",
    "choices": [{"label": "The client"}, {"label": "The branch"}, {"label": "Nobody"}],
    "many": True,
}
SET: dict[str, Any] = {"question": "Two things before I move the visit.", "questions": [DAY, TELL]}
CHOICES = "Each question needs a key of its own, its text and 2 to 4 different choices, one of them suggested at most."


def _with(**changed: Any) -> dict[str, Any]:
    """SET with its first question changed."""
    return {**SET, "questions": [{**DAY, **changed}, TELL]}


def _choices(*labels: str, **more: Any) -> list[dict[str, Any]]:
    return [{"label": label, **more} for label in labels]


# What the agent sends, how many questions it may ask, and what it is told to fix.
SETS: dict[str, tuple[dict[str, Any], int, str | None]] = {
    "a good set": (SET, 2, None),
    "no line above the questions": ({"questions": [DAY]}, 6, "Send the question to ask."),
    "no questions": ({**SET, "questions": []}, 6, "Send at least one question and at most 6."),
    "more than may be asked now": (SET, 1, "Send at least one question and at most 1."),
    "two questions with one key": (_with(key="tell"), 6, CHOICES),
    "a question without text": (_with(question=" "), 6, CHOICES),
    "one choice": (_with(choices=_choices("Thursday")), 6, CHOICES),
    "five choices": (_with(choices=_choices(*"abcde")), 6, CHOICES),
    "the same choice twice": (_with(choices=_choices("Friday", "Friday ")), 6, CHOICES),
    "a choice without a label": (_with(choices=[*_choices("Friday"), {"detail": "Any other"}]), 6, CHOICES),
    "two suggested choices": (_with(choices=_choices("Thursday", "Friday", suggested=True)), 6, CHOICES),
}


@pytest.mark.parametrize("sent", list(SETS))
def test_a_set_is_kept_whole_or_refused_with_what_to_fix(sent: str) -> None:
    arguments, most, told = SETS[sent]
    card, why = asking.given_set(arguments, most)
    assert why == told
    assert (None if card is None else card["questions"]) == (None if told else SET["questions"]), card


ONCE = "Answer each question once, by its key."
BOTH = [{"key": "tell", "choices": ["The branch", "The client"]}, {"key": "day", "choices": ["Friday"]}]
FRIDAY = "Question: Which day suits him?\nAnswer: Friday"
TOLD = "Question: Who should be told?\nAnswer: "

# What the person picked and typed in the box, and the text the agent reads, or why it is refused.
ANSWERS: dict[str, tuple[list[dict[str, Any]], str, str | None, str | None]] = {
    "picks, in any order": (BOTH, "", f"{FRIDAY}\n\n{TOLD}The client; The branch", None),
    "their own words, beside choices where several may be picked": (
        [{"key": "day", "words": " Monday, early "}, {"key": "tell", "choices": ["The client"], "words": "his son"}],
        "",
        f"Question: Which day suits him?\nAnswer: Monday, early\n\n{TOLD}The client; his son",
        None,
    ),
    "one left to the agent": (
        [BOTH[1], {"key": "tell", "decide": True}],
        "",
        f"{FRIDAY}\n\n{TOLD}You decide.",
        None,
    ),
    "words in the box and one pick": (
        [BOTH[1]],
        "Not before noon.",
        f"{FRIDAY}\n\n{TOLD}Not answered.\n\nNot before noon.",
        None,
    ),
    "a pick is missing": ([BOTH[1]], " ", None, 'Answer "Who should be told?".'),
    "an empty pick": ([BOTH[1], {"key": "tell", "words": " "}], "", None, 'Answer "Who should be told?".'),
    "a choice not offered": (
        [{"key": "day", "choices": ["Sunday"]}],
        "",
        None,
        'Pick from the choices of "Which day suits him?", or type an answer.',
    ),
    "a question not asked": (
        [*BOTH, {"key": "hour", "words": "9"}],
        "",
        None,
        "Answer each question once, by its key.",
    ),
    "one question twice": ([*BOTH, BOTH[1]], "", None, ONCE),
    "two answers where one is asked": (
        [{"key": "day", "choices": ["Friday"], "words": "or Monday"}, BOTH[0]],
        "",
        None,
        '"Which day suits him?" takes one answer.',
    ),
    "answered and left to the agent": (
        [BOTH[1], {"key": "tell", "choices": ["Nobody"], "decide": True}],
        "",
        None,
        'Answer "Who should be told?" or leave it to the agent, not both.',
    ),
    "more words than an answer holds": (
        [BOTH[1], {"key": "tell", "words": "a" * 4001}],
        "b" * 4000,
        None,
        "An answer holds at most 8000 characters.",
    ),
}


@pytest.mark.parametrize("answer", list(ANSWERS))
def test_an_answer_is_read_beside_its_question_or_refused(answer: str) -> None:
    picks, words, text, told = ANSWERS[answer]
    checked, why = asking.checked(SET["questions"], picks, words)
    assert why == told
    read = None if checked is None else asking.answer_text(SET["questions"], checked, words)
    assert read == text
