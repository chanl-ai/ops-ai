"""A value typed over a value of a read of a saved document type, by who types it and what they are shown of the value
they type over, one case per failure mode.

A person in a team that masks personal data (the aiStepsMaskPersonalData policy) may type a new value over a value
hidden from them, and may type any text into a field no name marks as personal data. So:

- a value typed over a hidden one, or over one whose quoted line is hidden, teaches the type no example;
- a value typed over a hidden one is saved and answered as any typed value.

The guards that stay: a value typed by a person in a team that masks nothing, or by a masked reader in a type with no
such field, teaches the type an example when its quoted line prints it; and a reader of real values who repeats a
typed value adds no correction (for a service that names who typed,
test_typed_corrections.py::test_typed_values_show_on_the_read_as_corrections_by_the_person_and_a_repeat_adds_nothing).
What a typed text shows a masked reader afterwards is test_masked_by_place.py.

Every value is a lettered id or a marked word no pattern finds: only the name of its field hides it. The model is the
only fake, and the team's policy is faked as test_masked_reads.py fakes it."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ops_documents.masking import HIDDEN_TEXT

from .conftest import OPS, Make, Service
from .test_document_types import data
from .test_incomplete_replies import part
from .test_masked_reads import Masking
from .test_masked_structure_only import (
    ACCOUNT_FIELD,
    EXTRACTIONS,
    NEW_ID,
    OLD_ID,
    TYPES,
    a_builders_step,
    rows,
    saying,
)

# A saved type with an account number, which its name marks as personal data, beside a plan, which no name marks. The
# reader adds a word to each and quotes the line it is printed on, so a person types the value over it.
ACCOUNT_KEY = str(ACCOUNT_FIELD["key"])
PLAN, OTHER_ID = "Gold", "BUS-5511"
KIND: dict[str, Any] = {
    "id": "zq_typed_over",
    "name": "Zq typed over",
    "fields": [ACCOUNT_FIELD, {"key": "plan", "label": "Plan", "type": "text"}],
}
LINES = {ACCOUNT_KEY: f"Account number {OLD_ID}", "plan": f"Plan {PLAN}"}
SAID = {
    ACCOUNT_KEY: {"value": f"no {OLD_ID}", "quote": LINES[ACCOUNT_KEY], "page": 1},
    "plan": {"value": f"tier {PLAN}", "quote": LINES["plan"], "page": 1},
}
EXAMPLES = f"{TYPES}/{KIND['id']}/examples"
# The two routes a value is typed through.
ROUTES = ("PATCH {id}/fields/{key}", "POST {id}/corrections")


async def reads(
    s: Service, c: httpx.AsyncClient, count: int, kind: dict[str, Any] = KIND, lines: dict[str, str] = LINES
) -> list[str]:
    """The type `kind` saved, and the path of each of `count` reads of the same page of `lines` as it, made while the
    team masks nothing."""
    data(await c.post(TYPES, json=kind, headers=OPS), 201)
    urls: list[str] = []
    for n in range(count):
        fid = await s.stored("\n".join(lines.values()).encode(), name=f"account-{n}.txt")
        asked = {"fileId": fid, "documentTypeId": kind["id"]}
        urls.append(f"{EXTRACTIONS}/{data(await c.post(EXTRACTIONS, json=asked, headers=OPS))['id']}")
    return urls


async def type_over(
    c: httpx.AsyncClient, url: str, route: str, key: str, value: str, *, headers: dict[str, str]
) -> httpx.Response:
    """`value` typed over the field `key` of the read at `url`, through `route`."""
    if route == ROUTES[0]:
        return await c.patch(f"{url}/fields/{key}", json={"value": value}, headers=headers)
    return await c.post(f"{url}/corrections", json={"corrections": [{"field": key, "value": value}]}, headers=headers)


async def examples(c: httpx.AsyncClient, headers: dict[str, str]) -> tuple[list[dict[str, Any]], Any]:
    """The type's examples as the caller gets them, and how many it is told are left out."""
    r = await c.get(EXAMPLES, headers=headers)
    assert r.status_code == 200, r.text
    listed: list[dict[str, Any]] = r.json()["data"]
    return listed, r.json().get("hiddenExamples")


def value_of(read: dict[str, Any], key: str) -> Any:
    return part(part(read, "fields"), key).get("value")


def quote_of(read: dict[str, Any], key: str) -> Any:
    return part(part(part(read, "fields"), key), "citation").get("quote")


async def test_a_value_a_masked_reader_types_over_a_value_hidden_from_them_teaches_the_type_no_example(
    make: Make,
) -> None:
    s, _ = saying(make, SAID)
    step = a_builders_step(s)
    async with s.client as c:
        first, second = await reads(s, c, 2)
        # An example the type already has: a person who is shown real values types the plan as its line prints it.
        data(await type_over(c, first, ROUTES[0], "plan", PLAN, headers=OPS))
        s.extractor.masking = Masking(True)
        shown, kept = data(await c.get(first, headers=OPS)), data(await c.get(first, headers=step))
        before = {"a masked reader": await examples(c, OPS), "a service": await examples(c, step)}
        typed = {
            "a text the read's quoted line prints": (first, OLD_ID),
            "any other text": (second, NEW_ID),
        }
        answers = {
            what: await type_over(c, url, ROUTES[0], ACCOUNT_KEY, value, headers=OPS)
            for what, (url, value) in typed.items()
        }
        after = {"a masked reader": await examples(c, OPS), "a service": await examples(c, step)}
        saved = [value_of(data(await c.get(url, headers=step)), ACCOUNT_KEY) for url, _ in typed.values()]
    assert value_of(shown, ACCOUNT_KEY) != value_of(kept, ACCOUNT_KEY), (
        f"the account number is hidden from a masked reader: {value_of(shown, ACCOUNT_KEY)!r}"
    )
    assert [len(listed) for listed, _ in before.values()] == [1, 1], f"the type has one example to start with: {before}"
    refused = {what: (r.status_code, r.text[:200]) for what, r in answers.items() if r.status_code != 200}
    assert not refused, f"a masked reader types a new value over a hidden one and it is saved: {refused}"
    assert saved == [OLD_ID, NEW_ID], f"a service reads each typed value on its read: {saved}"
    changed = {
        reader: f"{len(before[reader][0])} then {len(after[reader][0])} examples, hidden {after[reader][1]}"
        for reader in before
        if after[reader] != before[reader]
    }
    assert not changed, (
        f"a value typed over a value hidden from the person who types it teaches the type no example, whatever the "
        f"text; the type's examples are no longer the ones it had, as read by {changed}"
    )


async def test_a_value_a_masked_reader_types_over_a_value_whose_quoted_line_is_hidden_from_them_teaches_no_example(
    make: Make,
) -> None:
    s, _ = saying(make, SAID)
    step = a_builders_step(s)
    async with s.client as c:
        [url] = await reads(s, c, 1)
        s.extractor.masking = Masking(True)
        shown, kept = data(await c.get(url, headers=OPS)), data(await c.get(url, headers=step))
        before = {"a masked reader": await examples(c, OPS), "a service": await examples(c, step)}
        answer = await type_over(c, url, ROUTES[0], "plan", PLAN, headers=OPS)
        after = {"a masked reader": await examples(c, OPS), "a service": await examples(c, step)}
        saved = value_of(data(await c.get(url, headers=step)), "plan")
    assert (value_of(shown, "plan"), quote_of(kept, "plan")) == (value_of(kept, "plan"), LINES["plan"]), (
        f"a masked reader is shown the plan's value as a service reads it, quoted with its line: {shown}"
    )
    assert quote_of(shown, "plan") == HIDDEN_TEXT, (
        f"the type has an account number, so the plan's quoted line is hidden from a masked reader: {shown}"
    )
    assert (answer.status_code, saved) == (200, PLAN), (
        f"a masked reader types a new plan and a service reads it: {answer.status_code} {answer.text[:200]}, {saved!r}"
    )
    changed = {
        reader: f"{len(before[reader][0])} then {len(after[reader][0])} examples, hidden {after[reader][1]}"
        for reader in before
        if after[reader] != before[reader]
    }
    assert not changed, (
        f"a value typed over a value whose quoted line is hidden from the person who types it teaches the type no "
        f"example, whatever the text; the type's examples are no longer the ones it had, as read by {changed}"
    )


# A type with no field named as personal data, so a masked reader is shown each value beside its quoted line.
PLAN_KIND: dict[str, Any] = {**KIND, "fields": KIND["fields"][1:]}
# Who types over a value they are shown with its quoted line: whether their team masks, the type, the field and the
# value that line prints.
SHOWN: dict[str, tuple[bool, dict[str, Any], str, str]] = {
    "a person in a team that masks nothing types over the account number": (False, KIND, ACCOUNT_KEY, OLD_ID),
    "a masked reader types over the plan of a type that names no personal data": (True, PLAN_KIND, "plan", PLAN),
}


@pytest.mark.parametrize("who", list(SHOWN))
async def test_a_value_typed_over_a_value_its_reader_is_shown_teaches_the_type_an_example(make: Make, who: str) -> None:
    masks, kind, key, value = SHOWN[who]
    s, _ = saying(make, SAID)
    step = a_builders_step(s)
    async with s.client as c:
        [url] = await reads(s, c, 1, kind)
        s.extractor.masking = Masking(masks)
        shown, kept = data(await c.get(url, headers=OPS)), data(await c.get(url, headers=step))
        data(await type_over(c, url, ROUTES[0], key, value, headers=OPS))
        taught, left_out = await examples(c, step)
    assert value_of(shown, key) == value_of(kept, key), f"{who}: the value typed over is shown as kept: {shown}"
    assert ([(e["field"], e["line"], e["value"]) for e in taught], left_out) == ([(key, LINES[key], value)], 0), (
        f"{who}: the value its quoted line prints is kept as an example of the type: {taught}"
    )


def counted(before: dict[str, Any], after: dict[str, Any]) -> tuple[int, int]:
    """What a save changed in the read its caller is answered: how far the revision moved and how many corrections
    more it lists."""
    return after["revision"] - before["revision"], len(rows(after, "corrections")) - len(rows(before, "corrections"))


async def test_a_value_a_masked_reader_types_over_a_hidden_one_is_saved_and_answered_as_any_typed_value(
    make: Make,
) -> None:
    s, _ = saying(make, SAID)
    step = a_builders_step(s)
    sent = {"a text that repeats a value of the read": NEW_ID, "any other text": OTHER_ID}
    answered: dict[str, tuple[int, int]] = {}
    hidden: list[Any] = []
    async with s.client as c:
        urls = dict(zip(sent, await reads(s, c, 2), strict=True))
        for url in urls.values():
            # Someone who reads real values corrected the account number of each read.
            data(await type_over(c, url, ROUTES[0], ACCOUNT_KEY, NEW_ID, headers=step))
        s.extractor.masking = Masking(True)
        for what, value in sent.items():
            before = data(await c.get(urls[what], headers=OPS))
            hidden.append(value_of(before, ACCOUNT_KEY))
            after = data(await type_over(c, urls[what], ROUTES[1], ACCOUNT_KEY, value, headers=OPS))
            answered[what] = counted(before, after)
        saved = value_of(data(await c.get(urls["any other text"], headers=step)), ACCOUNT_KEY)
    assert NEW_ID not in hidden, f"the corrected account number is hidden from a masked reader: {hidden}"
    assert saved == OTHER_ID, f"a service reads the text typed over the hidden value: {saved!r}"
    assert answered["a text that repeats a value of the read"] == answered["any other text"], (
        "a value a masked reader types over a hidden one is saved and answered as any typed value, with the same "
        f"change of revision and as many corrections more (revision, corrections): {answered}"
    )


async def test_a_person_who_reads_real_values_and_repeats_a_typed_value_adds_no_correction(make: Make) -> None:
    s, _ = saying(make, SAID)
    async with s.client as c:
        [url] = await reads(s, c, 1)
        first = data(await type_over(c, url, ROUTES[1], ACCOUNT_KEY, NEW_ID, headers=OPS))
        again = data(await type_over(c, url, ROUTES[1], ACCOUNT_KEY, NEW_ID, headers=OPS))
    assert len(rows(first, "corrections")) == 1, f"the typed value has its correction: {first['corrections']}"
    assert counted(first, again) == (0, 0), (
        f"the same value typed again changes no revision and adds no correction: {counted(first, again)}"
    )
