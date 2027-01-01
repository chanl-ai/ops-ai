"""What people answered on a review that more than one person has to approve, for a workflow run's review and a thread's
alike: when two answers are the same, what each person's answer is told as, and who reads it.

An answer counts in the approvals store by its hash (`ReviewStore.approve`). Its words (the choice, what the person
changed and why) are an event in the run's log, shown only while that person's answer stands."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import zip_longest
from typing import Final, TypedDict, cast

from pydantic import TypeAdapter

from ops_agent_kernel.pii import masked
from ops_policy import input_hash
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import entries, json_object

from ..store.engine import AsyncEngine
from ..store.events import EventLog
from ..store.reviews import ReviewStore, agreeing
from .review_text import humanize, input_rows

# The event one person's approval is logged as while the review waits for another's.
APPROVED: Final = "approved"
# The key a waiting review carries its answers under inside the service; `as_seen_by` turns it into words and drops it.
ANSWERS: Final = "answersSoFar"
OTHER_VALUES: Final = "This review was already decided with other values, so yours were not used."
SAME_AGAIN: Final = "Another person has to give the same answer before it goes ahead."


class Said(TypedDict):
    """One answer in words: the choice's label (None for a plain approval), each value the person changed as a
    labelled row with the `key` it was sent under, and the reason they gave."""

    option: str | None
    changes: list[dict[str, str]]
    reason: str | None


class Answer(TypedDict):
    by: str
    answer: str
    # None for an answer whose event was not written.
    said: Said | None


Answers = dict[tuple[str, str], list[Answer]]
SAID = TypeAdapter(Said)


def answer_hash(resume: Json) -> str:
    """What makes two answers the same: the decision, the choice, the call it sends, the corrections and the values
    typed for the workflow. A reason explains an answer and does not change it, unless it is part of the call."""
    call = json_object(resume.get("call"))
    return input_hash(
        {
            **{k: resume.get(k) for k in ("decision", "option", "edited", "inputs")},
            "call": {"step": call.get("step"), "input": call.get("input")},
        }
    )


async def answers_of(db: AsyncEngine, thread_ids: list[str]) -> Answers:
    """The answers given so far on the named threads' reviews, by (thread, review), earliest first: one statement, and
    one more for their words when there are any."""
    given = await ReviewStore(db).answers_of(thread_ids)
    threads = sorted({thread for thread, _ in given})
    told: dict[tuple[str, str, str, str], Said] = {}
    for e in await EventLog(db).of_type(threads, APPROVED) if threads else []:
        d = json_object(e.data)
        key = (e.thread_id, str(d.get("review")), str(d.get("by")), str(d.get("answer")))
        told[key] = SAID.validate_python(d.get("payload"))
    return {
        (thread, review): [
            {"by": by, "answer": answer, "said": told.get((thread, review, by, answer))} for by, answer in people
        ]
        for (thread, review), people in given.items()
    }


def agreed(answers: Iterable[Answer]) -> list[str]:
    """The people who gave the same answer, the most of them."""
    return agreeing((a["by"], a["answer"]) for a in answers)


async def tell(
    db: AsyncEngine, *, thread_id: str, team_id: str, run_id: str | None, review: str, by: str, answer: str, said: Said
) -> None:
    """Logs `by`'s answer in words, for whoever answers next. Under `payload`, as a waiting step's values are, so each
    reader of the log masks them by the same rule."""
    await EventLog(db).append(
        thread_id=thread_id,
        team_id=team_id,
        run_id=run_id,
        type_=APPROVED,
        data={"review": review, "by": by, "answer": answer, "payload": dict(said)},
    )


def changed_inputs(proposed: JsonValue, sent: JsonValue) -> list[dict[str, str]]:
    """The inputs of the call a person sends that are not as the step proposed them, as a card's rows."""
    before = json_object(json_object(proposed).get("input"))
    after = json_object(json_object(sent).get("input"))
    return typed_inputs({k: v for k, v in after.items() if k not in before or v != before[k]})


def typed_inputs(values: Mapping[str, JsonValue]) -> list[dict[str, str]]:
    """Values a person typed, as a card's rows."""
    return [row | {"key": key} for key, value in values.items() for row in input_rows({key: value})]


def changed_records(was: list[Json], now: list[Json], labels: Mapping[str, str]) -> list[dict[str, str]]:
    """The values of a read's records a person corrected, each under its field's label and key."""
    out: list[dict[str, str]] = []
    for old, new in zip_longest(was, now, fillvalue=cast(Json, {})):
        for key, value in new.items():
            if value != old.get(key):
                label = labels.get(key) or humanize(key)
                out += [r | {"label": r["label"].replace(humanize(key), label, 1)} for r in typed_inputs({key: value})]
    if len(was) != len(now):
        out.append({"label": "Records", "value": f"{len(now)} instead of {len(was)}"})
    return out


def _line(answer: Answer, *, real: bool) -> str:
    """One person's answer as a sentence, its values masked for a reader who may not see the task's."""
    said = answer["said"] or Said(option=None, changes=[], reason=None)
    told: Json = {"by": answer["by"], "option": said["option"], "reason": said["reason"]}
    rows: list[Json] = [{**r} for r in said["changes"]]
    if not real:
        # By the name each was sent under, and then by its label.
        rows = [cast(Json, masked(r | {"value": masked(r.get("value"), str(r.get("key")))})) for r in rows]
        told = cast(Json, masked(told))
    if answer["said"] is None:
        return f"{told['by']} approved. What they chose was not saved, so ask them."
    option, reason = told.get("option"), str(told.get("reason") or "").strip()
    changes = ", ".join(f"{r.get('label')} {r.get('value')}" for r in rows)
    line = f"{told['by']} " + (f"chose {option}" if option else "approved") + (f" with {changes}" if changes else "")
    return f"{line}." + (f" Reason: {reason}" + ("" if reason.endswith((".", "!", "?")) else ".") if reason else "")


def with_answers(review: Json, answers: list[Answer], *, real: bool) -> Json:
    """`review` saying what was answered so far: in its task's "Why it waits", or among the reasons of a review that
    has no task."""
    if not answers:
        return review
    lines: JsonList = [*(_line(a, real=real) for a in answers), SAME_AGAIN]
    task = review.get("task")
    if not isinstance(task, dict) or not isinstance(task.get("regions"), list):
        return {**review, "reasoning": [*entries(review.get("reasoning")), *lines]}
    regions = [dict(json_object(r)) for r in entries(task.get("regions"))]
    text = " ".join(str(x) for x in lines)
    at = next((i for i, r in enumerate(regions) if r.get("region") == "why_source"), None)
    if at is None:
        # After the title, where a task type that has this region puts it.
        regions.insert(1, {"region": "why_source", "collapsed": False, "data": {"why": text}})
    else:
        data = json_object(regions[at].get("data"))
        regions[at]["collapsed"] = False
        regions[at]["data"] = {**data, "why": " ".join(x for x in (str(data.get("why") or ""), text) if x)}
    return {**review, "task": {**task, "regions": cast(JsonList, regions)}}
