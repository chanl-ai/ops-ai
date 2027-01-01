"""The end-clean check on a finished answer: deterministic, no model call (kernel.py runs it after the loop).

Each defect is a phrase the correction prompt names, so the one correction call is told exactly what to fix.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from ops_contracts.knowledge_answer import cited_numbers

# An error code: an upper-case token joined by underscores (CONNECTION_NOT_LINKED, RATE_LIMITED), an upper-case word
# of five or more letters straight after "error", or one inside braces. A plain upper-case word, or an id with
# hyphens (CUS-1002, SYN-2026-0006), is not one.
_CODE = re.compile(
    r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"
    r"|\berror\b[\s:=\"'(]*(?P<after>[A-Z]{5,})\b"
    r"|\{[^{}]*\b(?P<braced>[A-Z]{5,})\b[^{}]*\}",
    re.IGNORECASE,
)
# What a reply must not end on: a bare acknowledgement after the answer's last sentence or on its own line (not
# "the review is done."), or a dangling separator.
_STRAY = re.compile(r"(?:^|[.!?]\s+|\n\s*)(ok|okay|done)[.!]?\s*$", re.IGNORECASE)
_DANGLING = (":", ",", ";", "(", "-", "\u2014", "\u2013")
# A platform record id (case_0eef29f68716, th_4148e7b2edcd, fil_ac70…): a short prefix, an underscore, hex.
_RECORD_ID = re.compile(r"\b[a-z]{2,8}_[0-9a-f]{8,}\b")
# An offer to try again ("... and show the cards, proceed?") that opens the last clause. Inside a clause the same words
# ask for something only the person knows ("Which account would you like me to look in?").
_OFFER = re.compile(
    r"(?:^|[.!?,;:\n])\s*(proceed|shall I|should I|do you want me to|want me to|would you like me to|can I go ahead)\b"
    r"[^.!?]*\?\s*$",
    re.IGNORECASE,
)
# A value as written: an id, an amount, a date. The number a list item starts with is not one.
_VALUE = re.compile(r"\w+(?:[-.:/]\w+)*")
_LIST_NUMBER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_DECIMAL = re.compile(r"\d+\.\d+")
_YEAR = re.compile(r"(?:19|20)\d\d")
# A value with fewer digits (a count, 24 hours) is on many records by chance and names none of them.
_TELLING_DIGITS = 4
# An id with few digits, 5d99cf: six or more letters and digits that alternate. 24hours and v2 change once only, and
# 1h30min is a length of time.
_MIXED_ID = re.compile(r"(?=[a-z]*\d+[a-z]+\d|\d*[a-z]+\d+[a-z])(?!(?:\d+(?:d|h|m|min|s))+$)[a-z0-9]{6,}")
# A count with the start of its unit, so 120 days is also 120-day, and 5 Jahre is 5 Jahren.
_COUNTED = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)[\s-]?(%|[^\W\d_]{1,3})")
# How long a run of whole words has to be to show where it was read, in characters without the spaces, so it holds
# in any language: "the loan agreement" has 16 and is said anywhere, "full replacement cost" has 19.
_RUN_CHARS = 18


def _figures(text: str) -> tuple[set[str], set[str], set[str]]:
    """What `text` says in figures: its numbers, its values, and those of the values that tell one record from
    another, an id or an amount. A decimal is one number and goes by its value, so 212.4 is $212.40 and 212 is $212.00.
    Any other value goes as it is written, by its runs of digits, so the id 0042 is not 42. The digits that tell are
    counted on the value as compared, after the zeros are stripped: 212.4 has the `_TELLING_DIGITS`, and 212 and 24 do
    not, however they are written. A year alone never tells, by its written form: $2,026.00 is an amount and 2026 is a
    year. A `_MIXED_ID` tells with fewer digits, and is a value by itself, so NOTE-5d99cf is also 5d99cf."""
    numbers: set[str] = set()
    values: set[str] = set()
    telling: set[str] = set()
    for m in _VALUE.finditer(_THOUSANDS.sub("", _LIST_NUMBER.sub("", text)).casefold()):
        written = m.group(0)
        if _DECIMAL.fullmatch(written):
            by_value = {written: written.rstrip("0").rstrip(".")}
            numbers.add(by_value[written])
        else:
            runs = set(re.findall(r"\d+", written))
            by_value = {v: v for v in runs | {written}}
            numbers |= runs
            mixed = {part for part in re.findall(r"[a-z0-9]+", written) if _MIXED_ID.fullmatch(part)}
            values |= mixed
            telling |= mixed
        for v, value in by_value.items():
            values.add(value)
            if len(re.sub(r"\D", "", value)) >= _TELLING_DIGITS and not _YEAR.fullmatch(v):
                telling.add(value)
    return numbers, values, telling


def from_records(
    text: str,
    *,
    calls: Sequence[tuple[str, str]],
    given: Sequence[str],
    passages: Sequence[str],
    no_other_source: bool,
) -> bool:
    """Whether `text` is told from earlier `calls`, each what it was given and what it returned. Every number in it
    stands in one, and there is either `no_other_source`, when it needs no value in it ("Yes, still active."), or it
    gives an id or amount one of them returned. A value that is also in `given`, what any call was asked with, does not
    show that a result was read, and one that is also in `passages` is the passage's to cite."""
    numbers, _, telling = _figures(text)
    known: set[str] = set()
    returned: set[str] = set()
    for asked, answered in calls:
        in_result, values, _ = _figures(answered)
        known |= _figures(asked)[0] | in_result
        returned |= values
    if not calls or not numbers <= known:
        return False
    elsewhere = _figures("\n".join([*given, *passages]))[1]
    return no_other_source or bool(telling & returned - elsewhere)


def _counted(text: str) -> set[tuple[str, str]]:
    found = _COUNTED.findall(_THOUSANDS.sub("", _LIST_NUMBER.sub("", text)).casefold())
    return {(n.rstrip("0").rstrip(".") if "." in n else n, unit) for n, unit in found}


def _runs(text: str) -> set[str]:
    """From each word of `text`, the shortest run of whole words with `_RUN_CHARS`."""
    words = re.findall(r"\w+", text.casefold())
    out: set[str] = set()
    for start in range(len(words)):
        size = 0
        for end in range(start, len(words)):
            size += len(words[end])
            if size >= _RUN_CHARS:
                out.add(" ".join(words[start : end + 1]))
                break
    return out


def tells_from(text: str, *, passages: Sequence[str], elsewhere: Sequence[str]) -> bool:
    """Whether `text` says something that one of `passages` says and `elsewhere`, what else the turn was given, does
    not: an id or amount, a count with its unit, or a run of words (`_RUN_CHARS`)."""
    other = "\n".join(elsewhere)
    numbers, values, _ = _figures(other)
    said_telling, said_counted, said_runs = _figures(text)[2], _counted(text), _runs(text) - _runs(other)
    return any(
        said_telling & _figures(p)[2] - values
        or any(n not in numbers for n, _ in said_counted & _counted(p))
        or said_runs & _runs(p)
        for p in passages
    )


def error_code(text: str) -> str | None:
    """The first error code the text repeats, or None."""
    for m in _CODE.finditer(text):
        token = m.group("after") or m.group("braced") or m.group(0)
        # The case-insensitive match is only for "error"; the code itself must be written in capitals.
        if token.isupper():
            return token
    return None


def stray_ending(text: str) -> str | None:
    """The stray word or separator the reply ends on, or None when it ends on a sentence or a table."""
    body = text.rstrip()
    if not body:
        return None
    if body.endswith(_DANGLING):
        return body[-1]
    found = _STRAY.search(body)
    # "Done." alone is an answer; only a trailing "ok" after the real answer is stray.
    if found and body[: found.start(1)].strip():
        return found.group(1)
    return None


def _names_tool(text: str, tool: str) -> bool:
    """Whether `text` names `tool`. A name of lowercase letters alone (`plan`, `present`) may be an ordinary word, so it
    counts only as code: in backticks or with its arguments' bracket straight after it, but for the plural of a word,
    "plan(s)". Any other is no word, so it counts wherever it stands."""
    name, word = re.escape(tool), re.fullmatch("[a-z]+", tool) is not None
    return re.search(rf"`{name}`|\b{name}\((?!s\))" if word else rf"\b{name}\b", text) is not None


def internal_name(text: str, tools: frozenset[str]) -> str | None:
    """The first record id or tool name the reply shows the person, or None. The card names the record."""
    if (found := _RECORD_ID.search(text)) is not None:
        return found.group(0)
    return next((t for t in sorted(tools) if _names_tool(text, t)), None)


def defects(
    text: str,
    *,
    needs_citation: bool,
    tools: frozenset[str] = frozenset(),
    lookups_failed: bool = False,
    looked_before: bool = False,
) -> list[str]:
    """What is wrong with a finished answer, as phrases for the correction prompt; empty when it is clean.

    `needs_citation`: the turn had knowledge passages and read nothing else, so its facts come from the passages.
    `tools`: the names the turn offered, none of which a reply may show. `lookups_failed`: every call this turn was a
    read that failed, so an offer to try again hides that nothing was read; any other question is the person's to
    answer and stays as written. `looked_before`: the turn holds passages an earlier reply searched for, so words
    about that search have a source."""
    found: list[str] = []
    if (code := error_code(text)) is not None:
        found.append(f"repeats an error code ({code}): say what happened in plain words and the next step, no code")
    if (name := internal_name(text, tools)) is not None:
        found.append(f"shows an internal name ({name}): name the record by its title and never a tool")
    if (tail := stray_ending(text)) is not None:
        found.append(f"ends on a stray {tail!r}: end on a full sentence")
    if lookups_failed and _OFFER.search(text.rstrip()):
        found.append(
            "offers to try again after its lookups failed: say plainly what could not be read; keep a question only "
            "the person can answer"
        )
    if needs_citation and not cited_numbers(text):
        found.append(
            "uses the knowledge passages without citing them: cite each fact taken from the passages with its [n]; "
            "what you can or cannot do, a question back and a next step need no citation, so keep them as they are"
            + (
                "; what you looked up earlier in this conversation is a fact too, so say it and cite the passage that "
                "search returned by its n; leave out a fact that no passage gives"
                if looked_before
                else ""
            )
        )
    return found


def correction_prompt(found: list[str]) -> str:
    return (
        "Your reply " + "; and ".join(found) + ". Write the whole reply again with only that fixed, using only what "
        "you already found. Do not mention this check."
    )
