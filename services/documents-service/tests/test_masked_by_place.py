"""What a person in a team that masks personal data (the aiStepsMaskPersonalData policy) is shown of a read is decided
by the document type and by the place a value stands in. One test per failure mode.

In a type with an account, card, tax or social security number among its fields, for a masked reader:

- a text field has every run of neighbouring words that hold digits, four digits or more together, blanked as one, and
  keeps its other words, whatever the account number was read as;
- quotes, reasons, doubts and crossed-out text are blanked whole, and their page stays;
- what every other place shows does not depend on the account number, after any change;
- a number, an amount, a date, a choice, a field whose key or label ends in an identifier word, words without digits
  and a year alone stay readable;
- a text field whose key, label or group names an account, a card or a tax number is blanked, whatever word its name
  ends in, unless the name is a record's own number (a tax invoice number).

A type with no such field shows its quotes. A service and a person in a team that masks nothing read real values. The
model is the only fake, and the team's policy is faked as test_masked_reads.py fakes it."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from .conftest import OPS, Make
from .test_document_types import data
from .test_extraction_error_codes import stored
from .test_incomplete_replies import part
from .test_masked_answers import CONFIRM_HIDDEN, HELD, HIDDEN, PRINTS_PLAN, PRINTS_TYPE, ROWS_TYPE, compared, refusal
from .test_masked_other_reads import frame, of, reads_of
from .test_masked_reads import Masking
from .test_masked_structure_only import (
    EXTRACTIONS,
    HOLDER,
    NEW_ID,
    OLD_ID,
    TYPES,
    a_builders_step,
    fetched,
    listed,
    rewritten,
    rows,
    saying,
)
from .test_masked_typed_values import (
    ACCOUNT_KEY,
    OTHER_ID,
    quote_of,
    value_of,
)

# The account number, the holder, the plan and a list of accounts.
ACCOUNTS_TYPE: dict[str, Any] = {
    "id": "zq_accounts",
    "name": "Zq accounts",
    "fields": [*PRINTS_TYPE["fields"], *ROWS_TYPE["fields"]],
}
DIGITS = OLD_ID.removeprefix("BUS-")
# The holder's line, which prints the account number between words, as a masked reader is shown it.
HELD_SHOWN = f"{HOLDER} {HIDDEN} {PRINTS_PLAN}"
ACCOUNT_LINE = f"Account number {OLD_ID} {OTHER_ID}"
PAGE = f"{ACCOUNT_LINE}\nHolder {HELD}\nPlan {PRINTS_PLAN}\nRow".encode()
ONE, LIST, REPEATED = "the read", "the file's list", "the repeated request"
Answers = dict[str, httpx.Response]


def differing(one: Any, other: Any, at: str = "") -> list[str]:
    """Each place two answers differ, with what each holds there."""
    if isinstance(one, dict) and isinstance(other, dict):
        a, b = cast(dict[str, Any], one), cast(dict[str, Any], other)
        return [d for k in sorted({*a, *b}) for d in differing(a.get(k), b.get(k), f"{at}.{k}" if at else k)]
    if isinstance(one, list) and isinstance(other, list):
        a_list, b_list = cast(list[Any], one), cast(list[Any], other)
        if len(a_list) == len(b_list):
            return [
                d for n, (x, y) in enumerate(zip(a_list, b_list, strict=True)) for d in differing(x, y, f"{at}[{n}]")
            ]
    return [] if one == other else [f"{at}: {one!r} and {other!r}"]


def texts_of(node: Any) -> list[str]:
    """Every text an answer holds, at any depth."""
    if isinstance(node, dict):
        return [t for v in cast(dict[str, Any], node).values() for t in texts_of(v)]
    if isinstance(node, list):
        return [t for v in cast(list[Any], node) for t in texts_of(v)]
    return [node] if isinstance(node, str) else []


def said(account: str | None) -> dict[str, Any]:
    """What the model reads: the account number as `account`, in its field and in the list's row; the rest the same."""
    found = {"value": account, "quote": ACCOUNT_LINE, "page": 1}
    return {
        ACCOUNT_KEY: found if account else {"value": None, "quote": None, "page": None},
        "holder": {"value": HELD, "quote": f"Holder {HELD}", "page": 1},
        "plan": {"value": PRINTS_PLAN, "quote": f"Plan {PRINTS_PLAN}", "page": 1},
        "lines": {"rows": [{"quote": "Row", "page": 1, "cells": {ACCOUNT_KEY: account, "plan": PRINTS_PLAN}}]},
    }


@dataclass(frozen=True)
class Read:
    """One read of the page, asked for under its own Idempotency-Key, so the same request answers it again."""

    client: httpx.AsyncClient
    file: str
    id: str
    asked: dict[str, Any]
    headers: dict[str, str]

    @property
    def url(self) -> str:
        return f"{EXTRACTIONS}/{self.id}"

    async def answers(self) -> Answers:
        """The read as each route answers it to a person."""
        return {
            ONE: await fetched(self.client, self.id)(OPS),
            LIST: await listed(self.client, self.file)(OPS),
            REPEATED: await self.client.post(EXTRACTIONS, json=self.asked, headers=self.headers),
        }

    async def confirm(self, path: str) -> httpx.Response:
        revision = data(await self.client.get(self.url, headers=OPS))["revision"]
        return await self.client.post(f"{self.url}/confirm", json={"paths": [path], "revision": revision}, headers=OPS)

    def plain(self, r: httpx.Response) -> dict[str, Any]:
        """An answer's status and body without its times, with this read's own ids as one word."""
        return {"status": r.status_code, "body": self._without_its_own(r.json())}

    def _without_its_own(self, node: Any) -> Any:
        if isinstance(node, dict):
            held = cast(dict[str, Any], node).items()
            return {k: self._without_its_own(v) for k, v in held if not k.endswith("At") and k != "requestId"}
        if isinstance(node, list):
            return [self._without_its_own(v) for v in cast(list[Any], node)]
        return "(an id)" if node in (self.id, self.file) else node


async def a_read(s: Any, c: httpx.AsyncClient, kind: dict[str, Any], page: bytes, key: str) -> Read:
    """A read of `page` as the saved type `kind`, made while the team masks nothing."""
    fid = await s.stored(page, name="holder.txt")
    asked = {"fileId": fid, "documentTypeId": kind["id"]}
    headers = {**OPS, "Idempotency-Key": key}
    return Read(c, fid, str(data(await c.post(EXTRACTIONS, json=asked, headers=headers))["id"]), asked, headers)


def holder_wrong(read: Read, answers: Answers, confirmed: httpx.Response) -> list[str]:
    """Where a masked reader's answers show the holder's line in any other way than with its number blanked."""
    wrong: list[str] = []
    for route, r in answers.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        if shown := [text for text in texts_of(read.plain(r)) if DIGITS in text]:
            wrong.append(f"{route}: a masked reader is shown {DIGITS} in {shown}")
        for one in reads_of(r):
            if value_of(one, "holder") != HELD_SHOWN:
                wrong.append(f"{route}: the holder reads {HELD_SHOWN!r}, not {value_of(one, 'holder')!r}")
            cited = part(part(part(one, "fields"), "holder"), "citation")
            if (cited.get("quote"), cited.get("page")) != (HIDDEN, 1):
                wrong.append(f"{route}: the holder's quote is blanked whole and its page stays: {cited}")
    if refusal(confirmed) != (400, "validation_failed", CONFIRM_HIDDEN):
        wrong.append(f"confirming the holder, blanked in part, is refused (400): {refusal(confirmed)}")
    return wrong


ACCOUNTS: dict[str, str | None] = {
    "read with a word before it": f"no {OLD_ID}",
    "read as two numbers": f"BUS-1200, {OLD_ID}",
    "read as another number": OTHER_ID,
    "not found": None,
}


@pytest.mark.parametrize("account", list(ACCOUNTS))
async def test_a_number_in_a_text_field_is_blanked_whatever_the_account_number_was_read_as(
    make: Make, account: str
) -> None:
    s, _ = saying(make, said(ACCOUNTS[account]))
    async with s.client as c:
        data(await c.post(TYPES, json=ACCOUNTS_TYPE, headers=OPS), 201)
        read = await a_read(s, c, ACCOUNTS_TYPE, PAGE, "zq-place-1")
        unmasked = await read.answers()
        s.extractor.masking = Masking(True)
        answers = await read.answers()
        confirmed = await read.confirm("holder")
    for route, r in unmasked.items():
        [real] = reads_of(r)
        assert (value_of(real, ACCOUNT_KEY), value_of(real, "holder")) == (ACCOUNTS[account], HELD), (
            f"{route}: a person in a team that masks nothing reads both values as read: {real}"
        )
    wrong = holder_wrong(read, answers, confirmed)
    assert not wrong, f"the account number {account}:\n" + "\n".join(wrong)


# Who makes a change.
SERVICE, UNMASKED, MASKED = "a service", "a person in a team that masks nothing", "a masked reader"
CORRECTED = ("PATCH", f"/fields/{ACCOUNT_KEY}", {"value": NEW_ID})
# What is done to both reads: by whom, and the request under the read.
CHANGES: dict[str, tuple[str, tuple[str, str, dict[str, Any]]] | None] = {
    "as read": None,
    "the account number corrected by a service": (SERVICE, CORRECTED),
    "the account number corrected by a person who reads real values": (UNMASKED, CORRECTED),
    "the account number corrected by a masked reader": (MASKED, CORRECTED),
    "the row removed": (MASKED, ("POST", "/rows/remove", {"list": "lines", "index": 0})),
    "a text typed over the plan": (MASKED, ("PATCH", "/fields/plan", {"value": f"{PRINTS_PLAN} {OLD_ID}"})),
}


@pytest.mark.parametrize("change", list(CHANGES))
async def test_what_every_other_place_shows_does_not_depend_on_the_account_number(make: Make, change: str) -> None:
    s, model = saying(make, said(OLD_ID))
    step = a_builders_step(s)
    seen: list[dict[str, dict[str, Any]]] = []
    async with s.client as c:
        data(await c.post(TYPES, json=ACCOUNTS_TYPE, headers=OPS), 201)
        for copy, account in enumerate((OLD_ID, OTHER_ID)):
            model.answer = said(account)
            s.extractor.masking = Masking(False)
            # A last line of its own makes each page a file of its own.
            read = await a_read(s, c, ACCOUNTS_TYPE, PAGE + f"\nCopy {copy}".encode(), f"zq-place-{account}")
            real = data(await c.get(read.url, headers=OPS))
            assert (value_of(real, ACCOUNT_KEY), value_of(real, "holder")) == (account, HELD), (
                f"a person in a team that masks nothing reads the account number and the holder as read: {real}"
            )
            changed: Answers = {}
            if (made := CHANGES[change]) is not None:
                who, (verb, under, body) = made
                s.extractor.masking = Masking(who != UNMASKED)
                if under == "/rows/remove":
                    body = {**body, "revision": real["revision"]}
                r = await c.request(verb, f"{read.url}{under}", json=body, headers=step if who == SERVICE else OPS)
                assert r.status_code == 200, f"{change}: {r.status_code} {r.text[:300]}"
                if who == MASKED:
                    changed["the change's own answer"] = r
            s.extractor.masking = Masking(True)
            answers = {**await read.answers(), **changed, "a confirmation of the holder": await read.confirm("holder")}
            # The account number's own cell, in the read and in the row, is the one place the two may differ.
            seen.append({name: frame(read.plain(r), ACCOUNT_KEY) for name, r in answers.items()})
    one, other = seen
    assert not (paths := differing(one, other)), (
        f"{change}: every other place reads the same to a masked reader; they differ at:\n" + "\n".join(paths)
    )


async def test_a_read_stored_and_corrected_in_an_older_form_is_blanked_the_same_on_every_route(
    make: Make, engine: AsyncEngine
) -> None:
    s, _ = saying(make, said(OTHER_ID))
    step = a_builders_step(s)
    line = f"Plan {PRINTS_PLAN}"
    noted = {"reason": line, "struck": [line]}
    async with s.client as c:
        data(await c.post(TYPES, json=ACCOUNTS_TYPE, headers=OPS), 201)
        read = await a_read(s, c, ACCOUNTS_TYPE, PAGE, "zq-place-older")
        first = json.loads((await stored(engine, s, read.id))["result"])
        for value in (OLD_ID, NEW_ID):
            data(await c.patch(f"{read.url}/fields/{ACCOUNT_KEY}", json={"value": value}, headers=step))
        # The corrected answer with the names a read is first stored with and no other, beside its correction rows.
        older = {k: v for k, v in json.loads((await stored(engine, s, read.id))["result"]).items() if k in first}
        older["fields"]["plan"] |= noted
        older["reads"] = {"plan": {"first": PRINTS_PLAN, "second": PRINTS_PLAN, "judge": None, "doubts": [line]}}
        await rewritten(engine, s, read.id, result=json.dumps(older))
        real = data(await c.get(read.url, headers=step))
        s.extractor.masking = Masking(True)
        answers = await read.answers()
        confirmed = await read.confirm("holder")
    changes = [(k["field"], k["original"], k["corrected"]) for k in rows(real, "corrections")]
    assert (value_of(real, "holder"), changes) == (
        HELD,
        [(ACCOUNT_KEY, OTHER_ID, OLD_ID), (ACCOUNT_KEY, OLD_ID, NEW_ID)],
    ), f"a service reads the holder and both corrections as stored: {real}"
    assert real["fields"]["plan"].items() >= noted.items() and real["reads"]["plan"]["doubts"] == [line], (
        f"a service reads the plan's reason, its crossed-out text and its doubts as stored: {real}"
    )
    wrong = holder_wrong(read, answers, confirmed)
    for route, r in answers.items():
        for one in reads_of(r):
            plan = part(part(one, "fields"), "plan")
            texts = (plan.get("reason"), plan.get("struck"), part(part(one, "reads"), "plan").get("doubts"))
            if texts != (HIDDEN, [HIDDEN], [HIDDEN]):
                wrong.append(f"{route}: the plan's reason, crossed-out text and doubts are blanked whole: {texts}")
            if plan.get("value") != PRINTS_PLAN:
                wrong.append(f"{route}: the plan stays readable: {plan.get('value')!r}")
    assert not wrong, "\n".join(wrong)


async def test_a_test_run_that_misread_the_account_number_blanks_the_holders_number_and_shows_the_plan(
    make: Make,
) -> None:
    s, _ = saying(make, said(OTHER_ID))
    step = a_builders_step(s)
    url = f"{TYPES}/{PRINTS_TYPE['id']}"
    expected = {ACCOUNT_KEY: OLD_ID, "holder": HELD, "plan": PRINTS_PLAN}
    async with s.client as c:
        data(await c.post(TYPES, json=PRINTS_TYPE, headers=OPS), 201)
        fid = await s.stored(PAGE, name="holder.txt")
        data(await c.post(f"{url}/samples", json={"fileId": fid, "expected": expected}, headers=OPS), 201)
        run = data(await c.post(f"{url}/versions/1/test-runs", headers=OPS), 202)["id"]
        await s.types.drain()
        s.extractor.masking = Masking(True)
        real = data(await c.get(f"{url}/test-runs/{run}", headers=step))
        seen = data(await c.get(f"{url}/test-runs/{run}", headers=OPS))
    kept = {key: compared(real, key) for key in expected}
    assert kept == {ACCOUNT_KEY: [OLD_ID, OTHER_ID], "holder": [HELD, HELD], "plan": [PRINTS_PLAN, PRINTS_PLAN]}, (
        f"a service reads what the sample expects and what was read: {kept}"
    )
    shown = {key: compared(seen, key) for key in ("holder", "plan")}
    assert shown == {"holder": [HELD_SHOWN, HELD_SHOWN], "plan": [PRINTS_PLAN, PRINTS_PLAN]}, (
        f"a masked reader gets the holder's number blanked and the plan, expected and read, as they are: {shown}"
    )
    assert not {OLD_ID, OTHER_ID} & set(compared(seen, ACCOUNT_KEY)), f"the account number is masked: {seen}"


# Fields a masked reader reads whole beside an account number: (key, label, type, value).
READABLE: list[tuple[str, str, str, Any]] = [
    ("invoice_number", "Invoice number", "text", "INV-20417"),
    ("tax_invoice_number", "Tax invoice number", "text", "INV-20419"),
    ("booking", "Booking reference", "text", "BK-20418"),
    ("due", "Due", "date", "2026-03-31"),
    ("amount", "Amount", "money", 19400.5),
    ("account_balance", "Account balance", "money", 18400.5),
    ("quantity", "Quantity", "number", 120500),
    ("tier", "Tier", "enum", "Tier 4000"),
    ("holder", "Holder", "text", HOLDER),
    ("opened", "Opened", "text", "Opened in 2019 by post"),
]
FIELDS: list[dict[str, Any]] = [
    {"key": key, "label": label, "type": type_, **({"options": [value, "Tier 5000"]} if type_ == "enum" else {})}
    for key, label, type_, value in READABLE
]
ACCOUNT = {"key": ACCOUNT_KEY, "label": "Account number", "type": "text"}
# A type's fields, and what the model reads for each.
STAYS: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {
    "every readable field beside an account number": ([ACCOUNT, *FIELDS], {k: v for k, _, _, v in READABLE}),
    "a text and its quote in a type with no such field": (
        [{"key": "holder", "label": "Holder", "type": "text"}],
        {"holder": HELD},
    ),
}


@pytest.mark.parametrize("case", list(STAYS))
async def test_what_is_no_account_number_by_its_place_stays_readable(make: Make, case: str) -> None:
    fields, values = STAYS[case]
    strict = ACCOUNT in fields
    lines = {f["key"]: f"{f['label']} {values.get(f['key'], OLD_ID)}" for f in fields}
    answer = {key: {"value": values.get(key, OLD_ID), "quote": line, "page": 1} for key, line in lines.items()}
    s, _ = saying(make, answer)
    kind = {"id": "zq_stays", "name": "Zq stays", "fields": fields}
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        read = await a_read(s, c, kind, "\n".join(lines.values()).encode(), "zq-place-stays")
        real = of(await fetched(c, read.id)(OPS))
        s.extractor.masking = Masking(True)
        answers = await read.answers()
    held = {key: (value_of(real, key), quote_of(real, key)) for key in values}
    assert held == {key: (value, lines[key]) for key, value in values.items()}, (
        f"a person in a team that masks nothing reads each value and its quote: {held}"
    )
    wrong: list[str] = []
    for route, r in answers.items():
        [seen] = reads_of(r)
        for key, value in values.items():
            if value_of(seen, key) != value:
                wrong.append(f"{route}: {key} reads {value!r}, not {value_of(seen, key)!r}")
            if not strict and quote_of(seen, key) != lines[key]:
                wrong.append(f"{route}: the quote of {key} reads {lines[key]!r}, not {quote_of(seen, key)!r}")
    assert not wrong, f"{case}, to a masked reader:\n" + "\n".join(wrong)


# Numbers a text field beside an account number holds, and how a masked reader is shown each.
YEARS = {"(1984)": "(1984)", "19-84": HIDDEN, "1984 1985": HIDDEN}


async def test_a_year_alone_stays_readable_in_a_text_field_and_two_numbers_that_make_one_do_not(make: Make) -> None:
    keys = {f"note_{n}": value for n, value in enumerate(YEARS)}
    fields = [ACCOUNT, *({"key": key, "label": "Note", "type": "text"} for key in keys)]
    said_of = {ACCOUNT_KEY: OLD_ID, **keys}
    s, _ = saying(make, {key: {"value": value, "quote": value, "page": 1} for key, value in said_of.items()})
    kind = {"id": "zq_years", "name": "Zq years", "fields": fields}
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        read = await a_read(s, c, kind, "\n".join(said_of.values()).encode(), "zq-place-years")
        s.extractor.masking = Masking(True)
        answers = await read.answers()
    for route, r in answers.items():
        [seen] = reads_of(r)
        assert {value: value_of(seen, key) for key, value in keys.items()} == YEARS, route


# What a text field beside the account number was read as, and how a masked reader is shown it.
NAMED, NAMED_SHOWN = f"{HOLDER} {OLD_ID}", f"{HOLDER} {HIDDEN}"
# Fields whose name ends in an identifier word and names an account, a card or a tax number in one place only: (group
# key and label, key, label, what a masked reader is shown). A name that is such a number's own is shown as its kind.
NAMING: dict[str, tuple[tuple[str, str] | None, str, str, str]] = {
    "its label": (None, "holder_line", "Account holder and number", NAMED_SHOWN),
    "its key": (None, "card_type_and_number", "Type and number", NAMED_SHOWN),
    "its group's label": (("bank", "Account"), "holder_number", "Holder and number", NAMED_SHOWN),
    "its group's key": (("tax", "Office"), "holder_code", "Holder and code", NAMED_SHOWN),
    "its label, the key a record's number": (None, "invoice_number", "Account number", "[account]"),
    "its key, the label a reference": (None, "acct_no", "Reference", "[account]"),
    "its key, brackets inside its brackets": (None, "account_number[a[b]]", "Reference", "[account]"),
}


async def test_a_text_field_named_for_an_account_a_card_or_a_tax_number_is_blanked_whatever_word_its_name_ends_in(
    make: Make,
) -> None:
    fields: list[dict[str, Any]] = [ACCOUNT]
    answer: dict[str, Any] = {ACCOUNT_KEY: {"value": OLD_ID, "quote": ACCOUNT_LINE, "page": 1}}
    for group, key, label, _ in NAMING.values():
        leaf = {"key": key, "label": label, "type": "text"}
        found = {"value": NAMED, "quote": NAMED, "page": 1}
        if group is None:
            fields.append(leaf)
            answer[key] = found
        else:
            fields.append({"key": group[0], "label": group[1], "type": "group", "fields": [leaf]})
            answer[group[0]] = {key: found}
    s, _ = saying(make, answer)
    kind = {"id": "zq_naming", "name": "Zq naming", "fields": fields}
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        read = await a_read(s, c, kind, f"{ACCOUNT_LINE}\n{NAMED}".encode(), "zq-place-naming")
        real = of(await fetched(c, read.id)(OPS))
        s.extractor.masking = Masking(True)
        answers = await read.answers()

    def values(one: dict[str, Any]) -> dict[str, Any]:
        """Each field's value, by what of its name says it."""
        return {
            by: value_of(one if group is None else part(part(one, "fields"), group[0]), key)
            for by, (group, key, _, _) in NAMING.items()
        }

    assert values(real) == dict.fromkeys(NAMING, NAMED), (
        f"a person in a team that masks nothing reads each value: {values(real)}"
    )
    due = {by: shown for by, (*_, shown) in NAMING.items()}
    wrong = [
        f"{route}: a field named by {by} reads {due[by]!r}, not {shown!r}"
        for route, r in answers.items()
        for one in reads_of(r)
        for by, shown in values(one).items()
        if shown != due[by]
    ]
    assert not wrong, "to a masked reader:\n" + "\n".join(wrong)
