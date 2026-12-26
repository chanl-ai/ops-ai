"""What a person in a team that masks personal data (the aiStepsMaskPersonalData policy) is answered, one case per
failure mode. A service and an API key read real values on the same routes.

A read with no saved document type has no saved field names that say which value is personal data. So:

- such a person's request that names its own fields is refused before anything is read;
- such a read, made by a service, answers such a person its envelope only: its id, revision, file, status, error, the
  pages read and the reading tier, with `valuesHidden`;
- such a person's change to it is refused in one sentence, whatever field or record the change names;
- a read asked to detect its file's kind that found no sure kind is not such a read: its classification is answered,
  the model's reason masked.

A read of a saved document type is masked by that type's field names. So:

- a field of a group is judged by the group's name and its own together, and by its label;
- in a type with such a field, every quote is hidden whole, a row's too, beside its page and its box;
- the quote, the reason, the doubts and the crossed-out values of a field that is personal data are hidden whole;
- a text field that is not personal data has its number blanked and its other words shown, wherever the read repeats
  the value (what each such text shows is test_masked_by_place.py);
- such a person confirms only what they are shown: confirming a field whose value is hidden from them, a group that
  holds one, or the whole read at once is refused in one sentence, and they still type a new value over it.

A document type's samples and test runs are judged by every version's keys and labels: a value saved while a version
named its field as personal data stays masked after a later version renames the field, and a number is blanked in a
field unless every version says one belongs there. The sample a masked reader adds is answered as the type's samples
are. A reading's warnings can repeat a name of the file, so each is hidden whole.

Every value here is a lettered id or a marked word no pattern finds: only the rule under test hides it. The model is
the only fake, and the team's policy is faked as test_masked_reads.py fakes it."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_ingest.parsers import spreadsheet

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extraction_error_codes import stored
from .test_extractions import Floor
from .test_incomplete_replies import part
from .test_masked_other_reads import frame, of, reads_of
from .test_masked_reads import Masking
from .test_masked_structure_only import (
    ACCOUNT_FIELD,
    ENVELOPE,
    EXTRACTIONS,
    HOLDER,
    KEYS,
    NEW_ID,
    NOTHING_TO_CHANGE,
    OLD_ID,
    OPTION,
    OTHER_OPTION,
    PAGE,
    PROPOSAL_MARKS,
    RECORDS,
    STRUCK_PAGE,
    STRUCK_SAID,
    TYPED_KEYS,
    TYPED_PAGE,
    TYPES,
    WRITTEN,
    WRITTEN_KEYS,
    WRITTEN_PAGE,
    WRITTEN_SAID,
    Says,
    a_builders_step,
    fetched,
    listed,
    marks_at,
    proposing,
    rewritten,
    rows,
    saying,
    typed,
)
from .test_masked_text_and_layout import READINGS, SHEETS, XLSX, workbook

# What stands in place of a text hidden whole.
HIDDEN = "••••"
OWN_FIELDS_REFUSED = (
    "Your team hides personal data, so the values of fields you name yourself would be hidden from you. "
    "Read the file with a saved document type."
)
Wrong = list[str]


def refusal(r: httpx.Response) -> tuple[int, Any, Any]:
    """An answer's status and, when it is a refusal, its code and its sentence."""
    error: dict[str, Any] = r.json().get("error") or {}
    return r.status_code, error.get("code"), error.get("message")


# ── a request that names its own fields ──

OWN_KEY = "zq_own"
OWN_FIELDS: dict[str, dict[str, Any]] = {
    "a field with options": {"key": OWN_KEY, "label": "Zq own", "type": "enum", "options": [OPTION, OTHER_OPTION]},
    "a field with a description": {"key": OWN_KEY, "label": "Zq own", "type": "text", "description": "Zq described"},
    "a field with a pattern": {"key": OWN_KEY, "label": "Zq own", "type": "text", "pattern": "zq-[a-z-]+"},
}


@pytest.mark.parametrize("named", list(OWN_FIELDS))
async def test_a_masked_readers_request_that_names_its_own_fields_is_refused_and_nothing_is_read(
    make: Make, named: str
) -> None:
    s, model = saying(make, {OWN_KEY: {"value": OPTION, "quote": OPTION, "page": 1}})
    async with s.client as c:
        fid = await s.stored(f"Plan {OPTION}".encode(), name="record.txt")
        asked = {"fileId": fid, "fields": [OWN_FIELDS[named]]}
        s.extractor.masking = Masking(True)
        refused = await c.post(EXTRACTIONS, json=asked, headers=OPS)
        kept, asks = reads_of(await listed(c, fid)(a_builders_step(s))), model.asked
        to_a_service = await c.post(EXTRACTIONS, json=asked, headers=a_builders_step(s))
    assert refusal(refused) == (400, "validation_failed", OWN_FIELDS_REFUSED), (
        f"a masked reader's request that names its own fields is refused (400) in one sentence: {refused.text[:300]}"
    )
    assert (len(kept), asks) == (0, 0), f"a refused request keeps no read and asks the model nothing: {kept}, {asks}"
    assert to_a_service.status_code == 200, to_a_service.text
    read = of(to_a_service)
    assert part(part(read, "fields"), OWN_KEY).get("value") == OPTION and "valuesHidden" not in read, (
        f"a service's same request is read as before: {read}"
    )


# ── a read with no saved document type ──

PROPOSING, NAMED, SEVERAL = "a read that proposes fields", "a read of fields its request named", "of several records"
# The values a read of the named fields keeps.
WRITTEN_TEXTS = frozenset({str(cell["value"]) for cell in WRITTEN_SAID.values()} | {WRITTEN_PAGE})
# What a person who reads real values types over a field of such a read.
TYPED_OVER = "Zq typed over"


async def a_read_with_no_saved_type(make: Make, kind: str) -> tuple[Service, str, dict[str, Any], frozenset[str]]:
    """The service with the team masking, a file, the request a service reads it with and the marked strings the
    read keeps."""
    if kind == PROPOSING:
        s = proposing(make)
        fid = await s.stored(PAGE, name="record.txt")
        asked, marks = {"fileId": fid, "read": "propose"}, PROPOSAL_MARKS
    elif kind == NAMED:
        s, _ = saying(make, WRITTEN_SAID)
        fid = await s.stored(WRITTEN_PAGE.encode(), name="record.txt")
        asked, marks = {"fileId": fid, "fields": WRITTEN}, WRITTEN_TEXTS | set(WRITTEN_KEYS)
    else:
        s = typed(make)
        fid = await s.stored(TYPED_PAGE, name="records.txt")
        asked, marks = {"fileId": fid, "read": "propose", "many": True}, frozenset(TYPED_KEYS)
    s.extractor.masking = Masking(True)
    return s, fid, asked, frozenset(marks)


def first_key(kind: str) -> str:
    return {PROPOSING: KEYS[0], NAMED: WRITTEN_KEYS[0]}.get(kind, TYPED_KEYS[0])


@pytest.mark.parametrize("kind", [PROPOSING, NAMED])
async def test_a_masked_reader_gets_only_the_envelope_of_a_read_with_no_saved_type_from_every_route(
    make: Make, kind: str
) -> None:
    s, fid, asked, marks = await a_read_with_no_saved_type(make, kind)
    step = a_builders_step(s)
    async with s.client as c:
        made = data(await c.post(EXTRACTIONS, json=asked, headers=step))
        url = f"{EXTRACTIONS}/{made['id']}"
        # A value typed over a field, so the read holds a correction too.
        data(await c.patch(f"{url}/fields/{first_key(kind)}", json={"value": TYPED_OVER}, headers=step))
        real = data(await c.get(url, headers=step))
        seen = {
            f"GET {EXTRACTIONS}/{{id}}": await fetched(c, made["id"])(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
        }
        if kind == PROPOSING:
            # A masked reader may ask for a proposal: the answer and its replay under the same key are envelopes too.
            once = {**OPS, "Idempotency-Key": "zq-proposal-1"}
            seen[f"POST {EXTRACTIONS}"] = await c.post(EXTRACTIONS, json=asked, headers=once)
            seen[f"POST {EXTRACTIONS} (the same Idempotency-Key)"] = await c.post(EXTRACTIONS, json=asked, headers=once)
        to_a_service = await listed(c, fid)(step)
    held = set(marks_at(real, marks | {TYPED_OVER}, frozenset()))
    assert held >= marks | {TYPED_OVER} and real["corrections"] and "valuesHidden" not in real, (
        f"a service reads the whole answer, with its correction; not read: {sorted((marks | {TYPED_OVER}) - held)}"
    )
    assert [read["id"] for read in reads_of(to_a_service)][-1] == made["id"], to_a_service.text[:300]
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            if beyond := sorted(set(read) - ENVELOPE):
                wrong.append(f"{route}: a masked reader gets the read's envelope only; it also answers {beyond}")
            if read.get("valuesHidden") is not True:
                wrong.append(f"{route}: valuesHidden is {read.get('valuesHidden')!r}, not true")
            if (read.get("status"), read.get("fileId")) != ("done", fid):
                wrong.append(f"{route}: the envelope names the read's file and status: {read}")
        if route.startswith("GET") and made["id"] not in [read.get("id") for read in reads_of(r)]:
            wrong.append(f"{route}: the service's read, {made['id']}, is answered")
    replayed = [of(r).get("id") for route, r in seen.items() if route.startswith("POST")]
    if len(set(replayed)) > 1:
        wrong.append(f"the same Idempotency-Key answers the same read: {replayed}")
    assert not wrong, "\n".join(wrong)


def changes(key: str, revision: int, record: int | None) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """Every change a read takes, as (verb, route under the read, body): a value typed over `key`, the same among
    values saved together, the whole read checked with no value typed, `key` confirmed, a row added to it and a row
    taken from it; each naming `record` when there is one."""
    at: dict[str, Any] = {} if record is None else {"record": record}
    against = {"revision": revision, **at}
    cells = {"cell": TYPED_OVER}
    return {
        "PATCH {id}/fields/{key}": ("PATCH", f"/fields/{key}", {"value": TYPED_OVER, **against}),
        "POST {id}/corrections": ("POST", "/corrections", {"corrections": [{"field": key, "value": TYPED_OVER, **at}]}),
        "POST {id}/corrections (checked, no values)": ("POST", "/corrections", {"corrections": [], "checked": True}),
        "POST {id}/confirm": ("POST", "/confirm", {"paths": [key], **against}),
        "POST {id}/rows": ("POST", "/rows", {"list": key, "index": 0, "cells": cells, **against}),
        "POST {id}/rows/remove": ("POST", "/rows/remove", {"list": key, "index": 0, **against}),
    }


@pytest.mark.parametrize("kind", [PROPOSING, NAMED, f"{PROPOSING} {SEVERAL}"])
async def test_a_masked_readers_change_to_a_read_with_no_saved_type_is_refused_in_one_sentence_whatever_it_names(
    make: Make, kind: str
) -> None:
    s, _, asked, _ = await a_read_with_no_saved_type(make, kind)
    step = a_builders_step(s)
    several = kind.endswith(SEVERAL)
    # A field the read keeps and one it does not; no record, the first, and one beyond the last.
    last = len(RECORDS) if several else 0
    named = {
        "a field the read keeps": (first_key(kind), 0 if several else None),
        "a field the read does not have": ("zq_no_such_field", 0 if several else None),
        "a record beyond the last": (first_key(kind), last + 5),
    }
    answers: dict[str, httpx.Response] = {}
    async with s.client as c:
        url = f"{EXTRACTIONS}/{data(await c.post(EXTRACTIONS, json=asked, headers=step))['id']}"
        before = data(await c.get(url, headers=step))
        for what, (key, record) in named.items():
            for route, (verb, under, body) in changes(key, before["revision"], record).items():
                answers[f"{route}, {what}"] = await c.request(verb, f"{url}{under}", json=body, headers=OPS)
        after = data(await c.get(url, headers=step))
    wrong = [
        f"{what}: {r.status_code}, {refusal(r)[1]!r}, {refusal(r)[2]!r}"
        for what, r in answers.items()
        if refusal(r) != (400, "validation_failed", NOTHING_TO_CHANGE)
    ]
    assert not wrong, "a masked reader's change is refused (400, validation_failed) in the one sentence:\n" + "\n".join(
        wrong
    )
    assert after == before, (
        f"a refused change leaves the read as kept, revision {before['revision']} and no correction: "
        f"{after['revision']}, {after['corrections']}"
    )


# ── a read asked to detect its file's kind that found no sure kind ──

SSN, LETTERED = "123-45-6789", "BUS-7781"
UNSURE_TYPE: dict[str, Any] = {
    "id": "zq_unsure",
    "name": "Zq unsure",
    "fields": [{"key": "zq_ref", "label": "Zq ref", "type": "text"}],
}
UNSURE_REASON = f"It says SSN {SSN} and account id {LETTERED}."
UNSURE = 0.2


class Unsure:
    """The model naming the team's one type for a file, less sure than the floor, in words that repeat the file."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        return {"typeId": UNSURE_TYPE["id"], "confidence": UNSURE, "reason": UNSURE_REASON}


async def test_a_masked_reader_gets_the_classification_of_a_read_that_found_no_sure_kind_with_its_reason_masked(
    make: Make,
) -> None:
    s = make(Unsure(), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=UNSURE_TYPE, headers=OPS), 201)
        fid = await s.stored(f"SSN {SSN}\nAccount id {LETTERED}".encode(), name="record.txt")
        s.extractor.masking = Masking(True)
        real = data(await c.post(EXTRACTIONS, json={"fileId": fid, "detect": True}, headers=step))
        seen = {
            f"GET {EXTRACTIONS}/{{id}}": await fetched(c, real["id"])(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
            f"POST {EXTRACTIONS} (detect)": await c.post(
                EXTRACTIONS, json={"fileId": fid, "detect": True}, headers=OPS
            ),
        }
    found = real["classification"]
    assert (real["outcome"], found["typeId"], found["name"], found["confidence"], found["floor"], found["reason"]) == (
        "unknown",
        UNSURE_TYPE["id"],
        UNSURE_TYPE["name"],
        UNSURE,
        0.5,
        UNSURE_REASON,
    ), f"a service reads a read of no sure kind with its classification as kept: {real}"
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            shown = part(read, "classification")
            if read.get("outcome") != "unknown" or frame(shown, "reason") != frame(found, "reason"):
                wrong.append(
                    f"{route}: a masked reader gets the outcome and the kind named, its name, the confidence and the "
                    f"floor as they are: {read.get('outcome')!r}, {shown}"
                )
            reason = shown.get("reason")
            if not isinstance(reason, str) or not reason or SSN in reason or LETTERED in reason:
                wrong.append(f"{route}: the reason is answered masked: {reason!r}")
    assert not wrong, "\n".join(wrong)


# ── a read of a saved type: a group's fields ──

# A group whose key and whose leaf's key name personal data only together, beside a leaf that names none and a leaf
# only its label names. No label of the first two says anything.
# The group's label says nothing, or names personal data itself.
GROUP_LABELS = ("Zq part", "Account number")
GROUP_TYPE: dict[str, Any] = {
    "id": "zq_account_sheet",
    "name": "Zq account sheet",
    "fields": [
        {
            "key": "account",
            "label": GROUP_LABELS[0],
            "type": "group",
            "fields": [
                {"key": "number", "label": "Zq first", "type": "text"},
                {"key": "balance", "label": "Zq second", "type": "text"},
                {"key": "ref", "label": "Account number", "type": "text"},
            ],
        }
    ],
}
BALANCE, GROUP_TYPED = "ZQ-BALANCE", "BUS-5511"
GROUP_PAGE = f"First {OLD_ID}\nSecond {BALANCE}\nThird {NEW_ID}"
GROUP_SAID = {
    "account": {
        "number": {"value": OLD_ID, "quote": f"First {OLD_ID}", "page": 1},
        "balance": {"value": BALANCE, "quote": f"Second {BALANCE}", "page": 1},
        "ref": {"value": NEW_ID, "quote": f"Third {NEW_ID}", "page": 1},
    }
}
# Each reader's value of two of the group's leaves, as a read by two readers keeps them.
GROUP_READS: dict[str, dict[str, Any]] = {
    "account.number": {"first": OLD_ID, "second": OLD_ID, "judge": None, "doubts": []},
    "account.balance": {"first": BALANCE, "second": BALANCE, "judge": None, "doubts": []},
}
GROUP_HIDDEN = frozenset({OLD_ID, NEW_ID, GROUP_TYPED})


def group_of(holder: dict[str, Any]) -> dict[str, Any]:
    """The leaves of the group in a read's fields."""
    return part(part(part(holder, "fields"), "account"), "fields")


# What masking changes in a read: a value, wherever the read repeats it, and a quote.
VALUE_NAMES = ("value", "extractedValue", "original", "corrected", "first", "second", "judge", "quote")


@pytest.mark.parametrize("label", GROUP_LABELS, ids=["a group labelled in other words", "a group labelled so too"])
async def test_a_masked_reader_gets_no_value_of_a_groups_leaf_that_the_group_and_the_leaf_name_together_or_its_label(
    make: Make, engine: AsyncEngine, label: str
) -> None:
    s, _ = saying(make, GROUP_SAID)
    kind = {**GROUP_TYPE, "fields": [{**GROUP_TYPE["fields"][0], "label": label}]}
    step = a_builders_step(s)
    one = f"GET {EXTRACTIONS}/{{id}}"
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        fid = await s.stored(GROUP_PAGE.encode(), name="account.txt")
        asked = {"fileId": fid, "documentTypeId": GROUP_TYPE["id"]}
        eid = str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"])
        typed_over = {"path": "account.number", "value": GROUP_TYPED}
        data(await c.patch(f"{EXTRACTIONS}/{eid}/fields/account", json=typed_over, headers=step))
        kept = json.loads((await stored(engine, s, eid))["result"])
        await rewritten(engine, s, eid, result=json.dumps({**kept, "reads": GROUP_READS}))
        s.extractor.masking = Masking(True)
        real = data(await fetched(c, eid)(step))
        seen = {one: await fetched(c, eid)(OPS), f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS)}
    leaves = {key: cell.get("value") for key, cell in group_of(real).items()}
    changed = [(k["field"], k["original"], k["corrected"]) for k in rows(real, "corrections")]
    assert (leaves, changed, real.get("reads")) == (
        {"number": GROUP_TYPED, "balance": BALANCE, "ref": NEW_ID},
        [("account.number", OLD_ID, GROUP_TYPED)],
        GROUP_READS,
    ), f"a service reads each leaf, each reader's value and the correction as kept: {leaves}, {changed}"
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            if shown := marks_at(read, GROUP_HIDDEN, frozenset()):
                wrong.append(f"{route} shows a person in a team that masks personal data {shown}")
            if part(group_of(read), "balance").get("value") != BALANCE:
                wrong.append(f"{route}: the leaf no name marks as personal data is read: {group_of(read)}")
            if part(part(read, "reads"), "account.balance").get("first") != BALANCE:
                wrong.append(f"{route}: each reader's value of that leaf is read: {read.get('reads')}")
            if route == one and frame(read, *VALUE_NAMES) != frame(real, *VALUE_NAMES):
                wrong.append(
                    f"{route}: masking changes values, never a key, a page, a confidence or a correction's path"
                )
    assert not wrong, "\n".join(wrong)


# ── a read of a saved type: quotes ──

DUE = "2031-07-19"
QUOTE_TYPE: dict[str, Any] = {
    "id": "zq_due",
    "name": "Zq due notice",
    "fields": [ACCOUNT_FIELD, {"key": "due", "label": "Due", "type": "date"}],
}
DUE_LINE = f"Holder {HOLDER} due {DUE}"


async def test_a_masked_reader_gets_no_quote_of_any_field_beside_one_named_as_personal_data(make: Make) -> None:
    line = DUE_LINE
    s, _ = saying(
        make,
        {
            ACCOUNT_FIELD["key"]: {"value": None, "quote": None, "page": None},
            "due": {"value": DUE, "quote": line, "page": 1},
        },
    )
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=QUOTE_TYPE, headers=OPS), 201)
        fid = await s.stored(line.encode(), name="notice.txt")
        eid = str(
            data(await c.post(EXTRACTIONS, json={"fileId": fid, "documentTypeId": QUOTE_TYPE["id"]}, headers=OPS))["id"]
        )
        s.extractor.masking = Masking(True)
        real = part(data(await fetched(c, eid)(step))["fields"], "due")
        seen = {
            f"GET {EXTRACTIONS}/{{id}}": await fetched(c, eid)(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
        }
    assert (real.get("value"), part(real, "citation").get("quote")) == (DUE, line), (
        f"a service reads the date and the whole line it is quoted with: {real}"
    )
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            due = part(part(read, "fields"), "due")
            quote = part(due, "citation").get("quote")
            if quote != HIDDEN:
                wrong.append(f"{route}: the date's quote is hidden whole, beside an account number: {quote!r}")
            if frame(due, "quote") != frame(real, "quote"):
                wrong.append(f"{route}: the date keeps its value, its page and its box: {due}")
    assert not wrong, "\n".join(wrong)


# A list whose rows hold an account number beside a plan, each row quoted with the line it is printed on.
ROWS_TYPE: dict[str, Any] = {
    "id": "zq_rows",
    "name": "Zq rows",
    "fields": [
        {
            "key": "lines",
            "label": "Lines",
            "type": "list",
            "fields": [ACCOUNT_FIELD, {"key": "plan", "label": "Plan", "type": "text"}],
        }
    ],
}
ROW_PLAN = "Gold"
ROW_LINE = f"Row {OLD_ID} {ROW_PLAN}"
ROWS_SAID = {
    "lines": {"rows": [{"quote": ROW_LINE, "page": 1, "cells": {ACCOUNT_FIELD["key"]: OLD_ID, "plan": ROW_PLAN}}]}
}


async def test_a_masked_reader_gets_no_quote_of_a_lists_row_beside_a_column_named_as_personal_data(
    make: Make,
) -> None:
    s, _ = saying(make, ROWS_SAID)
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=ROWS_TYPE, headers=OPS), 201)
        fid = await s.stored(ROW_LINE.encode(), name="rows.txt")
        asked = {"fileId": fid, "documentTypeId": ROWS_TYPE["id"]}
        eid = str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"])
        s.extractor.masking = Masking(True)
        [real] = rows(part(data(await fetched(c, eid)(step))["fields"], "lines"), "rows")
        seen = {
            f"GET {EXTRACTIONS}/{{id}}": await fetched(c, eid)(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
        }
    cells = {key: cell.get("value") for key, cell in part(real, "cells").items()}
    assert (real.get("quote"), cells) == (ROW_LINE, {ACCOUNT_FIELD["key"]: OLD_ID, "plan": ROW_PLAN}), (
        f"a service reads the row's line and each of its cells: {real}"
    )
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            [row] = rows(part(part(read, "fields"), "lines"), "rows") or [{}]
            if row.get("quote") != HIDDEN:
                wrong.append(
                    f"{route}: the row's quote is hidden whole, beside an account column: {row.get('quote')!r}"
                )
            if part(part(row, "cells"), "plan").get("value") != ROW_PLAN or row.get("page") != real.get("page"):
                wrong.append(f"{route}: the row keeps its page and the cell no name marks as personal data: {row}")
    assert not wrong, "\n".join(wrong)


# What two readers doubted of the account number, in words that repeat it.
STRUCK_TYPE: dict[str, Any] = {"id": "zq_struck_whole", "name": "Zq struck whole", "fields": [ACCOUNT_FIELD]}
DOUBTS = [f"the readers differ: {OLD_ID} and {NEW_ID}", "the quote is not on the page"]


async def test_a_masked_reader_gets_the_quote_reason_doubts_and_crossed_out_values_of_a_protected_field_hidden_whole(
    make: Make, engine: AsyncEngine
) -> None:
    s, _ = saying(make, STRUCK_SAID)
    step = a_builders_step(s)
    key = str(ACCOUNT_FIELD["key"])
    reads = {key: {"first": OLD_ID, "second": NEW_ID, "judge": NEW_ID, "doubts": DOUBTS}}
    async with s.client as c:
        data(await c.post(TYPES, json=STRUCK_TYPE, headers=OPS), 201)
        fid = await s.stored(STRUCK_PAGE.encode(), name="account.txt")
        asked = {"fileId": fid, "documentTypeId": STRUCK_TYPE["id"]}
        eid = str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"])
        kept = json.loads((await stored(engine, s, eid))["result"])
        await rewritten(engine, s, eid, result=json.dumps({**kept, "reads": reads}))
        s.extractor.masking = Masking(True)
        real = data(await fetched(c, eid)(step))
        seen = {
            f"GET {EXTRACTIONS}/{{id}}": await fetched(c, eid)(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
        }
    cell = part(real["fields"], key)
    assert (cell.get("struck"), OLD_ID in str(cell.get("reason")), real["reads"][key]["doubts"]) == (
        [OLD_ID],
        True,
        DOUBTS,
    ), f"a service reads the crossed-out value, the reason that names it and the doubts: {cell}, {real['reads']}"
    assert part(cell, "citation").get("quote"), f"the field's answer carries a quote: {cell}"
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            got = part(part(read, "fields"), key)
            shown = {
                "quote": part(got, "citation").get("quote"),
                "reason": got.get("reason"),
                "struck": got.get("struck"),
                "doubts": part(part(read, "reads"), key).get("doubts"),
            }
            hidden = {"quote": HIDDEN, "reason": HIDDEN, "struck": [HIDDEN], "doubts": [HIDDEN] * len(DOUBTS)}
            if shown != hidden:
                wrong.append(f"{route}: each is the text that stands for a hidden one, as many as are kept: {shown}")
    assert not wrong, "\n".join(wrong)


# ── a read of a saved type: confirming a value ──

CONFIRM_HIDDEN = "Some of these values are hidden from you, so you can't confirm them. Someone who sees them can."
# An account number and a holder's group with one more, beside a plan and a holder's name no name marks.
CONFIRM_TYPE: dict[str, Any] = {
    "id": "zq_confirmed",
    "name": "Zq confirmed",
    "fields": [
        ACCOUNT_FIELD,
        {"key": "plan", "label": "Plan", "type": "text"},
        {
            "key": "holder",
            "label": "Holder",
            "type": "group",
            "fields": [{"key": "name", "label": "Name", "type": "text"}, ACCOUNT_FIELD],
        },
    ],
}
CONFIRM_PLAN = "Gold"
CONFIRM_PAGE = f"Account number {OLD_ID}\nPlan {CONFIRM_PLAN}\nHolder {HOLDER}\nHeld account {NEW_ID}"
CONFIRM_SAID = {
    ACCOUNT_FIELD["key"]: {"value": OLD_ID, "quote": f"Account number {OLD_ID}", "page": 1},
    "plan": {"value": CONFIRM_PLAN, "quote": f"Plan {CONFIRM_PLAN}", "page": 1},
    "holder": {
        "name": {"value": HOLDER, "quote": f"Holder {HOLDER}", "page": 1},
        ACCOUNT_FIELD["key"]: {"value": NEW_ID, "quote": f"Held account {NEW_ID}", "page": 1},
    },
}
ACCOUNT_KEY = str(ACCOUNT_FIELD["key"])
# Each way of confirming that takes in a value hidden from a masked reader, as (route under the read, body).
CONFIRMS_HIDDEN: dict[str, tuple[str, dict[str, Any]]] = {
    "the field whose value is hidden": ("/confirm", {"paths": [ACCOUNT_KEY]}),
    "a group that holds a hidden value": ("/confirm", {"paths": ["holder"]}),
    "the whole read checked at once": ("/corrections", {"corrections": [], "checked": True}),
}


async def a_read_to_confirm(make: Make) -> tuple[Service, str]:
    """The service with the team masking, and the path of a read of the saved type, made while it masked nothing."""
    s, _ = saying(make, CONFIRM_SAID)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url="http://documents") as c:
        data(await c.post(TYPES, json=CONFIRM_TYPE, headers=OPS), 201)
        fid = await s.stored(CONFIRM_PAGE.encode(), name="account.txt")
        asked = {"fileId": fid, "documentTypeId": CONFIRM_TYPE["id"]}
        url = f"{EXTRACTIONS}/{data(await c.post(EXTRACTIONS, json=asked, headers=OPS))['id']}"
    s.extractor.masking = Masking(True)
    return s, url


def group_held(read: dict[str, Any]) -> dict[str, Any]:
    """The leaves of the holder's group in a read's fields."""
    return part(part(part(read, "fields"), "holder"), "fields")


def kept_of(read: dict[str, Any]) -> tuple[Any, Any, Any]:
    """What a refused change leaves as it was: the read's revision, its fields and its corrections."""
    return read["revision"], read["fields"], read["corrections"]


@pytest.mark.parametrize("confirmed", list(CONFIRMS_HIDDEN))
async def test_a_masked_readers_confirmation_of_a_value_hidden_from_them_is_refused_in_one_sentence_and_changes_nothing(
    make: Make, confirmed: str
) -> None:
    s, url = await a_read_to_confirm(make)
    step = a_builders_step(s)
    under, body = CONFIRMS_HIDDEN[confirmed]
    async with s.client as c:
        before = data(await c.get(url, headers=step))
        shown = data(await c.get(url, headers=OPS))
        if under == "/confirm":
            body = {**body, "revision": shown["revision"]}
        r = await c.post(f"{url}{under}", json=body, headers=OPS)
        after = data(await c.get(url, headers=step))
    hidden = (part(shown["fields"], ACCOUNT_KEY).get("value"), part(group_held(shown), ACCOUNT_KEY).get("value"))
    assert (
        OLD_ID not in hidden and NEW_ID not in hidden and part(shown["fields"], "plan").get("value") == CONFIRM_PLAN
    ), f"a masked reader is shown the plan and neither account number: {shown['fields']}"
    assert refusal(r) == (400, "validation_failed", CONFIRM_HIDDEN), (
        f"confirming {confirmed} is refused (400, validation_failed) in the one sentence: {refusal(r)}"
    )
    assert kept_of(after) == kept_of(before), (
        f"a refused confirmation leaves the read as kept, revision {before['revision']}, nothing confirmed and no "
        f"correction: {after['revision']}, {after['corrections']}"
    )


async def test_a_confirmation_of_a_value_its_caller_is_shown_and_a_new_value_typed_over_a_hidden_one_are_taken(
    make: Make,
) -> None:
    s, url = await a_read_to_confirm(make)
    step = a_builders_step(s)
    taken: dict[str, httpx.Response] = {}

    async def confirm(c: httpx.AsyncClient, path: str, headers: dict[str, str]) -> httpx.Response:
        revision = data(await c.get(url, headers=headers))["revision"]
        return await c.post(f"{url}/confirm", json={"paths": [path], "revision": revision}, headers=headers)

    async with s.client as c:
        taken["a masked reader confirms the plan they are shown"] = await confirm(c, "plan", OPS)
        taken["a service confirms the account number"] = await confirm(c, ACCOUNT_KEY, step)
        s.extractor.masking = Masking(False)
        taken["a person in a team that masks nothing confirms the held account number"] = await confirm(
            c, f"holder.{ACCOUNT_KEY}", OPS
        )
        s.extractor.masking = Masking(True)
        taken["a masked reader types a new value over the account number"] = await c.patch(
            f"{url}/fields/{ACCOUNT_KEY}", json={"value": GROUP_TYPED}, headers=OPS
        )
        kept = data(await c.get(url, headers=step))
    refused = {what: refusal(r) for what, r in taken.items() if r.status_code != 200}
    assert not refused, f"each is taken (200) as before: {refused}"
    fields = kept["fields"]
    marked = {
        "plan": part(fields, "plan").get("confirmed"),
        "holder.name": part(group_held(kept), "name").get("confirmed"),
        f"holder.{ACCOUNT_KEY}": part(group_held(kept), ACCOUNT_KEY).get("confirmed"),
    }
    assert marked == {"plan": True, "holder.name": None, f"holder.{ACCOUNT_KEY}": True}, (
        f"each value confirmed is marked so, and no other: {marked}"
    )
    changed = [(k["field"], k["action"]) for k in rows(kept, "corrections")]
    assert changed == [
        ("plan", "confirm"),
        (ACCOUNT_KEY, "confirm"),
        (f"holder.{ACCOUNT_KEY}", "confirm"),
        (ACCOUNT_KEY, "set"),
    ], f"each confirmation and the typed value has its correction, in the order made: {changed}"
    assert part(fields, ACCOUNT_KEY).get("value") == GROUP_TYPED, (
        f"the value a masked reader typed over the hidden one is saved: {part(fields, ACCOUNT_KEY)}"
    )


# ── a read of a saved type: a text field that prints a number ──

# A holder's line the reader copied whole into the holder's name, so a text field prints a number between words,
# beside a plan that prints none.
PRINTS_TYPE: dict[str, Any] = {
    "id": "zq_prints",
    "name": "Zq prints",
    "fields": [
        ACCOUNT_FIELD,
        {"key": "holder", "label": "Holder", "type": "text"},
        {"key": "plan", "label": "Plan", "type": "text"},
    ],
}
PRINTS_PLAN = "Gold"
# What the holder's field was read as, and what someone who reads real values typed over it.
HELD, HELD_TYPED = f"{HOLDER} {OLD_ID} {PRINTS_PLAN}", f"{HOLDER} {OLD_ID} Silver"
PRINTS_PAGE = f"Account number {OLD_ID}\nHolder {HELD}\nPlan {PRINTS_PLAN}"
PRINTS_SAID = {
    ACCOUNT_FIELD["key"]: {"value": OLD_ID, "quote": f"Account number {OLD_ID}", "page": 1},
    "holder": {"value": HELD, "quote": f"Holder {HELD}", "page": 1},
    "plan": {"value": PRINTS_PLAN, "quote": f"Plan {PRINTS_PLAN}", "page": 1},
}
# Each reader's value of the holder and of the plan, as a read by two readers keeps them.
PRINTS_READS: dict[str, dict[str, Any]] = {
    "holder": {"first": HELD, "second": HELD, "judge": HELD, "doubts": []},
    "plan": {"first": PRINTS_PLAN, "second": PRINTS_PLAN, "judge": None, "doubts": []},
}
# Fields a number belongs in by their type, whose raw words are not always their value: a choice that was accepted,
# though the second reader's words are none of its options, and a choice and a date that were refused.
RAW, TIER = f"{OLD_ID} {PRINTS_PLAN}", "Tier 4000"
DATE_TYPED = "2026-03-31"
RAW_FIELDS: list[dict[str, Any]] = [
    {"key": "tier", "label": "Tier", "type": "enum", "options": [TIER, "Tier 5000"]},
    {"key": "level", "label": "Level", "type": "enum", "options": [TIER, "Tier 5000"]},
    {"key": "opened", "label": "Opened", "type": "date"},
]
RAW_SAID = {"tier": TIER, "level": RAW, "opened": RAW}
RAW_READS: dict[str, dict[str, Any]] = {
    "tier": {"first": TIER, "second": RAW, "judge": TIER, "doubts": []},
    **{key: {"first": RAW, "second": RAW, "judge": RAW, "doubts": []} for key in ("level", "opened")},
}
# Each place that holds the field's raw words or its value, as someone who reads real values gets it.
RAW_HELD: dict[str, dict[str, Any]] = {
    key: {"value": TIER if key == "tier" else None, "extractedValue": RAW_SAID[key]}
    | {f"reads.{reader}": RAW_READS[key][reader] for reader in ("first", "second", "judge")}
    for key in RAW_SAID
}


def repeated(read: dict[str, Any], key: str) -> dict[str, Any]:
    """Each place a read repeats the value of its field `key`: the value, the value as first read, each reader's, and
    what every correction of the field changed it from and to."""
    cell, readers = part(part(read, "fields"), key), part(part(read, "reads"), key)
    places = {
        "value": cell.get("value"),
        "extractedValue": cell.get("extractedValue"),
        "reads.first": readers.get("first"),
        "reads.second": readers.get("second"),
        "reads.judge": readers.get("judge"),
    }
    for n, change in enumerate(k for k in rows(read, "corrections") if k.get("field") == key):
        places |= {
            f"corrections[{n}].original": change.get("original"),
            f"corrections[{n}].corrected": change["corrected"],
        }
    return places


async def test_a_masked_reader_gets_a_number_blanked_in_a_text_field_and_in_raw_words_that_are_not_the_fields_value(
    make: Make, engine: AsyncEngine
) -> None:
    raw = {key: {"value": said, "quote": f"{key} {said}", "page": 1} for key, said in RAW_SAID.items()}
    s, _ = saying(make, {**PRINTS_SAID, **raw})
    kind = {**PRINTS_TYPE, "fields": [*PRINTS_TYPE["fields"], *RAW_FIELDS]}
    page = "\n".join([PRINTS_PAGE, *(f"{key} {said}" for key, said in RAW_SAID.items())])
    step = a_builders_step(s)
    one = f"GET {EXTRACTIONS}/{{id}}"
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        fid = await s.stored(page.encode(), name="holder.txt")
        asked = {"fileId": fid, "documentTypeId": PRINTS_TYPE["id"]}
        eid = str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"])
        data(await c.patch(f"{EXTRACTIONS}/{eid}/fields/holder", json={"value": HELD_TYPED}, headers=step))
        kept = json.loads((await stored(engine, s, eid))["result"])
        await rewritten(engine, s, eid, result=json.dumps({**kept, "reads": PRINTS_READS | RAW_READS}))
        s.extractor.masking = Masking(True)
        real = data(await fetched(c, eid)(step))
        seen = {one: await fetched(c, eid)(OPS), f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS)}
        # The masked reader types a date over the one that was refused.
        date = await c.patch(f"{EXTRACTIONS}/{eid}/fields/opened", json={"value": DATE_TYPED}, headers=OPS)
        after = {
            "the change's own answer": date,
            one: await fetched(c, eid)(OPS),
            f"GET {EXTRACTIONS}?fileId=": await listed(c, fid)(OPS),
        }
    typed_places = ("value", "corrections[0].corrected")
    others = ("extractedValue", "reads.first", "reads.second", "reads.judge", "corrections[0].original")
    held = {**dict.fromkeys(typed_places, HELD_TYPED), **dict.fromkeys(others, HELD)}
    blanked = {where: value.replace(OLD_ID, HIDDEN) for where, value in held.items()}
    assert (repeated(real, "holder"), repeated(real, "plan")["value"]) == (held, PRINTS_PLAN), (
        f"a service reads the holder's value wherever the read repeats it, and the plan: {repeated(real, 'holder')}"
    )
    assert (raw_words := {key: repeated(real, key) for key in RAW_HELD}) == RAW_HELD, (
        f"a service reads each field's raw words, and no value where they were refused: {raw_words}"
    )
    wrong = Wrong()
    for route, r in seen.items():
        assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            # The list answers no corrections.
            if (shown := repeated(read, "holder")) != {where: blanked[where] for where in shown}:
                wrong.append(f"{route}: the holder reads with its number blanked wherever it is repeated: {shown}")
            plan = repeated(read, "plan")
            if {plan["value"], plan["reads.first"], plan["reads.second"]} != {PRINTS_PLAN}:
                wrong.append(f"{route}: the plan, which holds no number, stays readable: {plan}")
            for key, places in RAW_HELD.items():
                due = {where: f"{HIDDEN} {PRINTS_PLAN}" if text == RAW else text for where, text in places.items()}
                if (shown := repeated(read, key)) != due:
                    wrong.append(
                        f"{route}: {key} shows its option and any other raw words with the number blanked: {shown}"
                    )
            # Why a field was refused is hidden whole.
            if route == one and frame(read, *VALUE_NAMES, "reason") != frame(real, *VALUE_NAMES, "reason"):
                wrong.append(
                    f"{route}: masking changes values, never a key, a page, a confidence or a correction's path"
                )
    typed_over = {**dict.fromkeys(RAW_HELD["opened"], f"{HIDDEN} {PRINTS_PLAN}"), "value": DATE_TYPED}
    for route, r in after.items():
        assert r.status_code == 200, f"a date typed over the refused one, {route}: {r.status_code} {r.text[:300]}"
        for read in reads_of(r):
            places = repeated(read, "opened")
            if (shown := {where: places[where] for where in typed_over}) != typed_over:
                wrong.append(
                    f"a date typed over the refused one, {route}: the date reads as typed and the raw words stay "
                    f"blanked: {shown}"
                )
    assert not wrong, "\n".join(wrong)


# ── a document type whose newest version no longer names a field as personal data ──

# The first version names the field as personal data, by its key or by its label alone; the second renames the label.
RENAMED: dict[str, tuple[str, str]] = {
    "named by its key": ("account_number", "Account number"),
    "named by its label alone": ("ref", "Account number"),
}
PLAN, ENTRY = "Gold", "ZQ-20417"


def compared(run: dict[str, Any], key: str) -> list[Any]:
    """What a test run's one sample expected and read for the field `key`."""
    [sample] = rows(part(run, "result"), "samples")
    cells: list[dict[str, Any]] = part(sample, "fields").get(key) or []
    return [v for cell in cells for v in (cell.get("expected"), cell.get("got"))]


@pytest.mark.parametrize("named", list(RENAMED))
async def test_a_masked_reader_gets_no_sample_or_test_run_value_of_a_field_an_older_version_names_as_personal_data(
    make: Make, named: str
) -> None:
    key, label = RENAMED[named]
    model = Says(
        {
            name: {"value": value, "quote": value, "page": 1}
            for name, value in ((key, OLD_ID), ("plan", PLAN), ("entry", ENTRY))
        }
    )
    s = make(model, Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    step = a_builders_step(s)
    plan = {"key": "plan", "label": "Plan", "type": "text"}
    # A number belongs in this field by its label in the first version alone.
    entry = {"key": "entry", "label": "Entry", "type": "text"}
    kind = {
        "id": f"zq_renamed_{key}",
        "name": "Zq renamed",
        "fields": [{"key": key, "label": label, "type": "text"}, plan, {**entry, "label": "Entry number"}],
    }
    url = f"{TYPES}/{kind['id']}"
    expected = {key: OLD_ID, "plan": PLAN, "entry": ENTRY}
    runs: dict[int, str] = {}
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        fid = await s.stored(f"Reference {OLD_ID}\nPlan {PLAN}\nEntry {ENTRY}".encode(), name="sheet.txt")
        data(await c.post(f"{url}/samples", json={"fileId": fid, "expected": expected}, headers=OPS), 201)
        renamed = [{"key": key, "label": "Zq reference", "type": "text"}, plan, entry]
        data(await c.post(f"{url}/versions", json={"fields": renamed}, headers=OPS), 201)
        for version in (1, 2):
            runs[version] = str(data(await c.post(f"{url}/versions/{version}/test-runs", headers=OPS), 202)["id"])
            await s.types.drain()
        other = await s.stored(f"Reference {OLD_ID}".encode(), name="another.txt")
        s.extractor.masking = Masking(True)
        real_kind = data(await c.get(url, headers=step))
        real_runs = {v: data(await c.get(f"{url}/test-runs/{run}", headers=step)) for v, run in runs.items()}
        seen_kind = data(await c.get(url, headers=OPS))
        seen_runs = {v: data(await c.get(f"{url}/test-runs/{run}", headers=OPS)) for v, run in runs.items()}
        added = data(await c.post(f"{url}/samples", json={"fileId": other, "expected": expected}, headers=OPS), 201)
    assert real_kind["latestVersion"] == 2 and [sample["expected"] for sample in real_kind["samples"]] == [expected], (
        f"a service reads the type's second version and what its sample expects: {real_kind}"
    )
    for version, run in real_runs.items():
        assert compared(run, key) == [OLD_ID, OLD_ID], f"a service reads version {version}'s run as read: {run}"
    wrong = Wrong()
    [sample] = rows(seen_kind, "samples") or [{}]
    for route, one in {f"GET {url}": sample, f"POST {url}/samples": added}.items():
        shown = part(one, "expected")
        if shown != {key: "[account]", "plan": PLAN, "entry": HIDDEN}:
            wrong.append(
                f"{route}: a masked sample shows the plan it expects, the {key} masked as any version names it and the "
                f"entry's number blanked, as a number belongs in that field in one version only: {shown}"
            )
    for version, run in seen_runs.items():
        if OLD_ID in compared(run, key) or len(compared(run, key)) != 2:
            wrong.append(f"the test run of version {version} shows such a person {compared(run, key)} for {key}")
        if compared(run, "plan") != [PLAN, PLAN]:
            wrong.append(f"the test run of version {version} shows the plan expected and read: {compared(run, 'plan')}")
    assert not wrong, "\n".join(wrong)


# ── a reading's warnings ──


async def test_a_masked_reader_gets_every_warning_of_a_reading_hidden_whole_and_as_many_as_are_kept(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A sheet is read up to two rows here, so each of the workbook's sheets is cut short and named in a warning.
    monkeypatch.setattr(spreadsheet, "MAX_ROWS_PER_SHEET", 2)
    s = make()
    s.extractor.masking = Masking(False)
    step = a_builders_step(s)
    async with s.client as c:
        fid = await s.stored(workbook(), name="rates.xlsx", mime=XLSX)
        data(await c.post(READINGS, json={"fileId": fid}, headers=OPS))
        s.extractor.masking = Masking(True)
        real = data(await c.get(f"{READINGS}/{fid}", params={"page": 1}, headers=step))
        seen = data(await c.get(f"{READINGS}/{fid}", params={"page": 1}, headers=OPS))
    kept: list[str] = part(real, "facts").get("warnings") or []
    assert len(kept) == len(SHEETS) and all(any(sheet in said for sheet in SHEETS) for said in kept), (
        f"a service reads a warning for each sheet cut short, naming it: {kept}"
    )
    shown: list[Any] = part(seen, "facts").get("warnings") or []
    assert shown == [HIDDEN] * len(kept), (
        f"a masked reader gets each warning as the text that stands for a hidden one, as many as are kept: {shown}"
    )
