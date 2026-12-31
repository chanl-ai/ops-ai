"""The built-in question tool: the agent asks the person in the conversation for what it cannot read anywhere, as a
short form. The turn ends at the question; the person's answer is their next message, so nothing waits on a run
(k-console.html, the question card). Offered only to a turn with a person in it (TurnRequest.asker)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from jsonschema import Draft202012Validator

from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_list, json_object

from .types import ToolGrant

NAME = "ask_person"
SERVER = "kernel"
MAX_FIELDS = 6
TYPES = ("text", "textarea", "number", "date", "select", "multi", "boolean")
# The types that are answered from a list the model sends.
CHOICES = ("select", "multi")
# A set of questions (`given_set`): each has a few choices, and the person may type an answer of their own instead.
MIN_CHOICES, MAX_CHOICES = 2, 4
# How many questions a request may ask after its first set, and how much a person may write in one answer.
FOLLOW_UPS = 1
ANSWER_CHARS = 8000
DECIDE, NOT_ANSWERED = "You decide.", "Not answered."

GRANT = ToolGrant(
    NAME,
    SERVER,
    "Ask the person in this conversation for something only they can tell you (a choice between options, a missing "
    "detail), as a short form. Use it only when no tool can find the answer. Your reply ends with the question; their "
    "answer comes back as their next message. Send the question and 1 to 6 fields, each {key, label, type, options?, "
    "required?}. type: text; textarea for more than a few words; boolean for yes or no; select to pick one and multi "
    "to pick several (both need options); number; date.",
    "read",
    {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "fields": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_FIELDS,
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_]{0,40}$"},
                        "label": {"type": "string"},
                        "type": {"type": "string", "enum": list(TYPES)},
                        "options": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
                        "required": {"type": "boolean"},
                    },
                    "required": ["key", "label", "type"],
                },
            },
        },
        "required": ["question", "fields"],
    },
)


def given(arguments: Json) -> tuple[Json | None, str | None]:
    """The question as the card draws it, or (None, what the model is told to fix)."""
    question = str(arguments.get("question") or "").strip()
    if not question:
        return None, "Send the question to ask."
    fields: list[JsonValue] = []
    for raw in json_list(arguments.get("fields"))[:MAX_FIELDS]:
        f = json_object(raw)
        key, label, kind = str(f.get("key") or ""), str(f.get("label") or ""), f.get("type")
        # A picked answer is kept one option to a line, so an option is one line.
        options: list[JsonValue] = [" ".join(str(o).split()) for o in json_list(f.get("options"))]
        if not key or not label or kind not in TYPES or (kind in CHOICES and not options):
            return None, f"Each field needs a key, a label and a type of {', '.join(TYPES)}; select and multi, options."
        field: Json = {
            "key": key,
            "label": label,
            "type": kind,
            **({"options": options} if options else {}),
            "required": bool(f.get("required")),
        }
        fields.append(field)
    if not fields:
        return None, "Send 1 to 6 fields for the person to fill."
    return {"question": question, "fields": fields}, None


def _line(value: JsonValue) -> str:
    """Words on one line, so a question cannot be read as an answer line of its own (`answer_text`)."""
    return " ".join(str(value or "").split())


def in_words(text: str) -> str | None:
    """The words of a question the model wrote as its answer instead of calling the tool: the question, then each
    field's label with its options as a list. None when `text` is not, as a whole, what the tool takes."""
    try:
        arguments = json.loads(text)
    except ValueError:
        return None
    schema = GRANT.input_schema
    if not Draft202012Validator(schema).is_valid(arguments) or set(arguments) - set(json_object(schema["properties"])):  # pyright: ignore[reportUnknownMemberType]
        return None
    card, _ = given(arguments)
    if card is None:
        return None
    parts = [_line(card["question"])]
    for field in map(json_object, json_list(card["fields"])):
        options = [f"- {o}" for o in map(_line, json_list(field.get("options"))) if o]
        parts.append("\n".join([_line(field["label"]), *options]))
    return "\n\n".join(p for p in parts if p)


def _labels(question: Json) -> list[str]:
    return [str(json_object(c)["label"]) for c in json_list(question["choices"])]


def _question(raw: JsonValue) -> Json | None:
    """One question of a set as the card draws it, or None when it has no key or text, or its choices are wrong."""
    q = json_object(raw)
    choices: list[JsonValue] = []
    for c in map(json_object, json_list(q.get("choices"))):
        detail = _line(c.get("detail"))
        choice: Json = {
            "label": _line(c.get("label")),
            **({"detail": detail} if detail else {}),
            **({"suggested": True} if c.get("suggested") is True else {}),
        }
        choices.append(choice)
    asked: Json = {
        "key": str(q.get("key") or ""),
        "question": _line(q.get("question")),
        "choices": choices,
        **({"many": True} if q.get("many") is True else {}),
    }
    labels = _labels(asked)
    distinct = all(labels) and len(set(labels)) == len(labels) and MIN_CHOICES <= len(labels) <= MAX_CHOICES
    suggested = sum("suggested" in json_object(c) for c in choices)
    return asked if asked["key"] and asked["question"] and distinct and suggested <= 1 else None


def _field(question: Json) -> Json:
    """The question as a field of the plain form, which a reader that knows no sets draws. That form picks one choice
    from a list, so where several may be picked the choices are named beside a line to type in."""
    asked, labels = str(question["question"]), _labels(question)
    if question.get("many"):
        label = f"{asked} (one or more of: {', '.join(labels)})"
        return {"key": question["key"], "label": label, "type": "text", "required": True}
    return {"key": question["key"], "label": asked, "type": "select", "options": [*labels], "required": True}


def given_set(arguments: Json, most: int = MAX_FIELDS) -> tuple[Json | None, str | None]:
    """A set of at most `most` questions as the card draws it, with the same questions as `fields` of the plain form
    beside them, or (None, what the model is told to fix)."""
    heading, raw = _line(arguments.get("question")), json_list(arguments.get("questions"))
    if not heading:
        return None, "Send the question to ask."
    if not 1 <= len(raw) <= most:
        return None, f"Send at least one question and at most {most}."
    questions = [q for r in raw if (q := _question(r)) is not None]
    if len({str(q["key"]) for q in questions}) != len(raw):
        return None, (
            f"Each question needs a key of its own, its text and {MIN_CHOICES} to {MAX_CHOICES} different choices, "
            "one of them suggested at most."
        )
    return {"question": heading, "questions": [*questions], "fields": [_field(q) for q in questions]}, None


def _checked(question: Json, pick: Json) -> tuple[Json | None, str | None]:
    """One pick as it is kept, None when it answers nothing, or why it is refused."""
    asked, offered = question["question"], _labels(question)
    chosen, own = {str(c) for c in json_list(pick.get("choices"))}, str(pick.get("words") or "").strip()
    if not chosen <= set(offered):
        return None, f'Pick from the choices of "{asked}", or type an answer.'
    answers = len(chosen) + bool(own)
    if pick.get("decide") is True:
        if answers:
            return None, f'Answer "{asked}" or leave it to the agent, not both.'
        return {"key": question["key"], "decide": True}, None
    if answers > 1 and not question.get("many"):
        return None, f'"{asked}" takes one answer.'
    kept: Json = {
        "key": question["key"],
        **({"choices": [c for c in offered if c in chosen]} if chosen else {}),
        **({"words": own} if own else {}),
    }
    return (kept if answers else None), None


def checked(
    questions: Sequence[JsonValue], picks: Sequence[Json], words: str = "", most_chars: int = ANSWER_CHARS
) -> tuple[list[Json] | None, str | None]:
    """The person's picks in the order of the questions, or (None, why they are refused). `words`: what they typed in
    the message box, with which a question may stay unanswered. `most_chars` counts what the person wrote: those words
    and their own answers."""
    asked = {str(q["key"]): q for q in map(json_object, questions)}
    keys = [str(p.get("key") or "") for p in picks]
    if len(set(keys)) != len(keys) or not set(keys) <= set(asked):
        return None, "Answer each question once, by its key."
    kept: dict[str, Json] = {}
    for key, pick in zip(keys, picks, strict=True):
        answer, why = _checked(asked[key], pick)
        if why is not None:
            return None, why
        if answer is not None:
            kept[key] = answer
    typed = words.strip()
    if len(typed) + sum(len(str(a.get("words") or "")) for a in kept.values()) > most_chars:
        return None, f"An answer holds at most {most_chars} characters."
    missing = next((q for key, q in asked.items() if key not in kept), None)
    if missing is not None and not typed:
        return None, f'Answer "{missing["question"]}".'
    return [kept[key] for key in asked if key in kept], None


def answer_text(questions: Sequence[JsonValue], picks: Iterable[Json], words: str = "") -> str:
    """What the agent reads as the person's message: each question with its answer from `checked`, then the words they
    typed in the message box."""
    given = {str(p["key"]): p for p in picks}
    said: list[str] = []
    for q in map(json_object, questions):
        pick = given.get(str(q["key"]), {})
        answers = [str(c) for c in [*json_list(pick.get("choices")), pick.get("words")] if c]
        answer = DECIDE if pick.get("decide") else "; ".join(answers) or NOT_ANSWERED
        said.append(f"Question: {q['question']}\nAnswer: {answer}")
    return "\n\n".join(s for s in [*said, words.strip()] if s)


class Asked(NamedTuple):
    """One reply, as the count of questions reads it."""

    # Whether the message it replies to answered a card. One that did not begins a new request.
    after_answer: bool
    # How many questions the reply ended with; 0 when it asked nothing.
    questions: int


def sets_asked(replies: Iterable[Asked]) -> list[int]:
    """How many questions each set held that the latest request asked, oldest first."""
    sets: list[int] = []
    for reply in replies:
        if not reply.after_answer:
            sets = []
        if reply.questions:
            sets.append(reply.questions)
    return sets


def may_ask(sets: Sequence[int], most: int = MAX_FIELDS, follow_ups: int = FOLLOW_UPS) -> int:
    """How many questions the next set may hold: `most` in a request that has asked nothing, then what is left of its
    follow-up questions. 0 offers no question; `most` 0 turns questions off."""
    return min(most, max(0, follow_ups - sum(sets[1:]))) if sets else most
