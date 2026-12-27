"""What a person in a team that masks personal data (the aiStepsMaskPersonalData policy) reads of the answers made of a
document's own words or the model's, beyond what test_masked_answers.py proves, one case per failure mode: a template
suggestion, a proposing read that failed (declined, or a reply that never fits, in the current and an older form),
the examples a type's corrections teach, the anchor words of a saved template (GET a type, GET a version and both
saves, which answer the saved type), the anchors a typed read says its page lacks, a quote of a whole line under a
field named as personal data in each of several records, a read in an older form, what a failed
read's row holds beside its code, a saved field named as personal data by its label alone, and a sample saved to
expect the text a hidden value is shown as.

Of a template suggestion such a reader gets the structure: counts, flags, boxes, ids and the field keys a saved version
of a document type already has. A service and a person in a team that masks nothing read each answer as it is kept,
change a proposal as before, and are never refused for what their text looks like.

That a read with no saved document type answers such a reader its envelope only, whatever the read holds (one record or
many, fields unread, a correction, keys of the model's own at any depth), and that their change to it is refused, are
cases of test_masked_answers.py, which uses this file's samples and helpers. That each route of an answer the product's
table marks masks it is test_masked_route_sweep.py.

Every string and number here is marked and none is written the way personal data is, so no pattern finds one: only
leaving each of them out, or replacing it, can hide them. The model is the only fake, and the team's policy is faked
as test_masked_reads.py fakes it.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents import masking
from ops_documents.store.extractions import extractions
from ops_extract import templates
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_store import isolation

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extraction_error_codes import WORDS, stored
from .test_extractions import Floor
from .test_incomplete_replies import Replies, Rule, declined, part, whole
from .test_masked_other_reads import (
    PDF,
    VISIT,
    VISIT_SUGGEST,
    Line,
    Told,
    a_step,
    anchors_of,
    frame,
    of,
    printed,
    reads_of,
    refused,
)
from .test_masked_reads import Masking

# What the page prints and the model reads from it.
VALUE, PERSON, OPTION, SECOND_VALUE = "ZQ-MARKED-VALUE-7781", "Zq Marked Person", "zq-marked-option-a", "ZQ-MARKED-9902"
# A failed read's row in an older form.
DECLINED_ROW = (
    "The model declined to read this file. Read it on another model alias, or have a person read it. It said: "
)
REPLIED = "The model alias extract replied: "
# The model's own words for the fields it proposes. One key names a person, one holds a number, and one is the name an
# older form gave a key it would not keep.
KEYS = ["zq_marked_key_one", "john_smith_ssn", "field_1", "acct_4410998877"]
NAME = "Zq marked document name"
LABELS = ["Zq marked label one", "Zq marked label two", "Zq marked label three", "Zq marked label four"]
DESCRIPTION, OTHER_OPTION = "zq marked description of the customer", "zq-marked-option-b"
PROPOSED: dict[str, Any] = {
    "name": NAME,
    "fields": [
        {"key": KEYS[0], "label": LABELS[0], "type": "text", "description": DESCRIPTION},
        {"key": KEYS[1], "label": LABELS[1], "type": "enum", "options": [OPTION, OTHER_OPTION]},
        {"key": KEYS[2], "label": LABELS[2], "type": "text"},
        {"key": KEYS[3], "label": LABELS[3], "type": "text"},
    ],
}
VALUES = dict(zip(KEYS, [VALUE, OPTION, PERSON, SECOND_VALUE], strict=True))
PAGE = f"Zq record\nRef {VALUE}\nPlan {OPTION}\nName {PERSON}\nAccount {SECOND_VALUE}\n".encode()
PROPOSAL_MARKS = frozenset({*KEYS, NAME, *LABELS, DESCRIPTION, OPTION, OTHER_OPTION, *VALUES.values()})

# A visit's record over two pages, each value printed right of a marked word; the second file prints one word more.
ANCHORS = ["ZqMarkedAnchorOne", "ZqMarkedAnchorTwo"]
ODD_WORD = "ZqMarkedOddWord"
FIRST: list[Line] = [(72, 0, ANCHORS[0]), (300, 0, VALUE)]
SECOND: list[Line] = [(72, 32, ANCHORS[1]), (300, 32, PERSON)]
ODD_LINE: list[Line] = [(72, 300, ODD_WORD)]
SUGGESTION_MARKS = frozenset({*ANCHORS, VALUE, PERSON})

# What the model says in place of proposing: a refusal in its own words, and a reply that is no list of fields.
REFUSAL, REPLY_START = "zq marked refusal words", "zq marked reply start"
UNFIT = {"name": NAME, "fields": REPLY_START}

MARKS = PROPOSAL_MARKS | SUGGESTION_MARKS | {ODD_WORD, REFUSAL, REPLY_START}

SERVICE, PLAIN, MASKED = "a service", "a person in a team that masks nothing", "a person in a team that masks"
READ_AS_KEPT = (SERVICE, PLAIN)
EXTRACTIONS = "/v1/documents/extractions"
# What a read's answer holds that is not of its file's fields: which read it is, how it ended and how it was made. A
# masked reader of a read with no saved document type gets nothing else.
ENVELOPE = frozenset(
    {"id", "revision", "fileId", "status", "error", "pages", "pagesRead", "readPages", "readingTier", "valuesHidden"}
)
# What such a reader's change to such a read is refused with, whatever it names.
NOTHING_TO_CHANGE = (
    "This read shows you no fields, so there is nothing to change. Read the file with a saved document type."
)
VERSIONS = f"/v1/document-types/{VISIT['id']}/versions"

Ask = Callable[[dict[str, str]], Awaitable[httpx.Response]]
Wrong = list[str]


class Paged(Told):
    """The model as told, reading a visit's record over two pages: the visit on the first, the plan on the second. A
    field it is asked for under a name it never proposed is answered with the last value of the page."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        found = {"visit": (VALUE, 1), "plan": (PERSON, 2)}
        if set(asked) & set(found):
            return {k: {"value": v, "quote": v, "page": n} for k, (v, n) in found.items() if k in asked}
        answer = await super().structured(system, user, schema, **kwargs)
        if set(asked) == {"name", "fields"}:
            return answer
        return {k: answer.get(k, {"value": SECOND_VALUE, "quote": SECOND_VALUE, "page": 1}) for k in asked}


@dataclass(frozen=True)
class Answers:
    """One route's answer to each reader, with the marked strings a reader of the kept answer finds there and what the
    route answers with: a template suggestion (None), or a failed read's code."""

    route: str
    by: dict[str, httpx.Response]
    marks: frozenset[str]
    kept: str | None = None


def a_builders_step(s: Service) -> dict[str, str]:
    """A workflow step's service token that may also draft a template for the team."""
    token = service_token(
        dev_service_signer(),
        service="agents",
        audience="documents",
        tenant_id=s.tenant,
        scopes=["documents:view", "documents:run", "documents:edit"],
        team_id="team_ops",
    )
    return {"Authorization": f"Bearer {token}"}


async def each_reader(s: Service, ask: Ask, step: dict[str, str] | None = None) -> dict[str, httpx.Response]:
    """`ask` answered to a service and to a person while the team masks, and to a person while it masks nothing. The
    team is left masking nothing."""
    by: dict[str, httpx.Response] = {}
    for reader, masks in ((SERVICE, True), (MASKED, True), (PLAIN, False)):
        s.extractor.masking = Masking(masks)
        by[reader] = await ask((step or a_step(s)) if reader == SERVICE else OPS)
    return by


async def rewritten(engine: AsyncEngine, s: Service, extraction_id: str, **columns: str) -> None:
    """The read's row with `columns` in an older form."""
    with isolation.tenant_wide("test: a read in an older form", tenant_id=s.tenant):
        async with isolation.isolated_tx(engine) as conn:
            done = await conn.execute(sa.update(extractions).where(extractions.c.id == extraction_id).values(**columns))
    assert done.rowcount == 1, f"the read {extraction_id} is kept"


def propose(c: httpx.AsyncClient, file_id: str) -> Ask:
    return lambda headers: c.post(EXTRACTIONS, json={"fileId": file_id, "read": "propose"}, headers=headers)


def fetched(c: httpx.AsyncClient, extraction_id: str) -> Ask:
    return lambda headers: c.get(f"{EXTRACTIONS}/{extraction_id}", headers=headers)


def listed(c: httpx.AsyncClient, file_id: str) -> Ask:
    return lambda headers: c.get(EXTRACTIONS, params={"fileId": file_id}, headers=headers)


def proposing(make: Make) -> Service:
    s = make(Paged(VALUES, PROPOSED), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    return s


async def visits_read(s: Service, c: httpx.AsyncClient, *files: bytes) -> list[str]:
    """The visit's type, and one read of each file as it: the reads' ids."""
    data(await c.post("/v1/document-types", json=VISIT, headers=OPS), 201)
    ids: list[str] = []
    for file in files:
        asked = {"fileId": await s.stored(file, name="visit.pdf", mime=PDF), "documentTypeId": VISIT["id"]}
        ids.append(str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"]))
    return ids


def suggest(c: httpx.AsyncClient, ids: list[str]) -> Ask:
    return lambda headers: c.post(VISIT_SUGGEST, json={"extractionIds": ids}, headers=headers)


async def a_template_suggestion(make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> list[Answers]:
    # A draft from two reads finds its anchors on both, so the read of the file with a word more is said to miss the
    # draft's last anchor.
    found = templates.match

    def one_read_misses(template: Any, layout: Any, **kwargs: Any) -> templates.Match | templates.Miss:
        if any(word["text"] == ODD_WORD for word in layout["words"]):
            last = [str(anchor["text"]) for page in template["pages"] for anchor in page["anchors"]][-1:]
            return templates.Miss(str(template["id"]), 0.5, last)
        return found(template, layout, **kwargs)

    monkeypatch.setattr(templates, "match", one_read_misses)
    s = proposing(make)
    async with s.client as c:
        ids = await visits_read(s, c, printed(FIRST, SECOND), printed(FIRST + ODD_LINE, SECOND))
        by = await each_reader(s, suggest(c, ids), a_builders_step(s))
    return [Answers("POST /v1/document-types/{id}/templates/suggest", by, SUGGESTION_MARKS)]


async def failed_proposing_read(make: Make, engine: AsyncEngine, code: str) -> list[Answers]:
    # A failed read's row in an older form.
    older_rows = {
        "reply_declined": {"error": f"{DECLINED_ROW}{REFUSAL}"},
        "schema_error": {
            "error": WORDS["schema_error"],
            "result": json.dumps({"details": [f"fields: '{REPLY_START}' is not of type 'array'", REPLIED + NAME]}),
        },
    }
    said = {"reply_declined": [declined(REFUSAL)] * 4, "schema_error": [whole(UNFIT)] * 8}
    s = make(Replies(*said[code]).service(), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    s.extractor.retry_policy = Rule(1, "fail")  # pyright: ignore[reportAttributeAccessIssue]
    async with s.client as c:
        fid = await s.stored(PAGE, name="record.txt")
        posted = await each_reader(s, propose(c, fid))
        eid = str(of(await propose(c, fid)(OPS))["id"])
        one, every = await each_reader(s, fetched(c, eid)), await each_reader(s, listed(c, fid))
        await rewritten(engine, s, eid, **older_rows[code])
        row = json.dumps(await stored(engine, s, eid))
        assert any(mark in row for mark in (REFUSAL, REPLY_START)), "the older row holds the model's words"
        old = await each_reader(s, fetched(c, eid))
        old_list = await each_reader(s, listed(c, fid))
    by_route = {
        f"POST {EXTRACTIONS} (propose, {code})": posted,
        f"GET {EXTRACTIONS}/{{id}} ({code})": one,
        f"GET {EXTRACTIONS}?fileId= ({code})": every,
        f"GET {EXTRACTIONS}/{{id}} ({code}, in an older form)": old,
        f"GET {EXTRACTIONS}?fileId= ({code}, in an older form)": old_list,
    }
    # A failed read keeps and serves its code and fixed words alone, so no reader finds a marked string there.
    return [Answers(route, by, frozenset(), code) for route, by in by_route.items()]


async def a_declined_proposing_read(make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> list[Answers]:
    return await failed_proposing_read(make, engine, "reply_declined")


async def a_proposing_read_whose_reply_never_fits(
    make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> list[Answers]:
    return await failed_proposing_read(make, engine, "schema_error")


def marked(r: httpx.Response) -> frozenset[str]:
    return frozenset(mark for mark in MARKS if mark in r.text)


def rows(node: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The list of objects under `key`, or an empty one when the answer has none."""
    found: list[dict[str, Any]] = node.get(key) or []
    return found


def drafted(suggestion: dict[str, Any]) -> list[Any]:
    """A draft's pages by what masking leaves: the page, its zones with their saved field keys, each anchor's box."""
    pages: list[dict[str, Any]] = suggestion["template"]["pages"]
    return [(page["page"], page["zones"], [anchor["box"] for anchor in page["anchors"]]) for page in pages]


def checked(suggestion: dict[str, Any]) -> list[Any]:
    """Each read's check by what masking leaves: the read, whether the draft matched, each saved key's match and how
    many anchors the read misses."""
    checks: list[dict[str, Any]] = suggestion["checks"]
    return [
        (
            check["extractionId"],
            check["matched"],
            {key: cell["match"] for key, cell in part(check, "fields").items()},
            len(rows(check, "missingAnchors")),
        )
        for check in checks
    ]


def suggestion_wrong(a: Answers) -> Wrong:
    real, seen = of(a.by[PLAIN]), of(a.by[MASKED])
    wrong = [
        f"{reader} is told the values are hidden" for reader in READ_AS_KEPT if of(a.by[reader]).get("valuesHidden")
    ]
    texts = [[anchor["text"] for anchor in page["anchors"]] for page in real["template"]["pages"]]
    if texts != [[ANCHORS[0]], [ANCHORS[1]]]:
        wrong.append(f"a person in a team that masks nothing reads a draft of two pages, each anchored: {texts}")
    missed: list[tuple[Any, Any]] = [(c["matched"], rows(c, "missingAnchors")) for c in rows(real, "checks")]
    if missed != [(True, []), (False, [ANCHORS[1]])]:
        wrong.append(
            f"a person in a team that masks nothing reads one read matched and one missing an anchor: {missed}"
        )
    compared: list[dict[str, Any]] = [cell for c in rows(real, "checks") for cell in part(c, "fields").values()]
    if not compared or not all(cell["match"] for cell in compared):
        wrong.append(f"a person in a team that masks nothing reads each value compared and matched: {compared}")
    if seen.get("valuesHidden") is not True:
        wrong.append(f"a masked reader is told the values are hidden: valuesHidden is {seen.get('valuesHidden')!r}")
    if "leftOutPages" in seen:
        wrong.append(f"no page of the draft is left out for a masked reader: {seen['leftOutPages']}")
    if drafted(seen) != drafted(real):
        wrong.append("a masked reader gets every page of the draft, its zones and saved keys, and each anchor's box")
    if checked(seen) != checked(real):
        wrong.append(
            "a masked reader gets each read's id, whether the draft matched it, each saved key's match and how many "
            f"anchors it misses: {checked(seen)} beside {checked(real)}"
        )
    if not all(isinstance(anchor.get("text"), str) and anchor["text"].strip() for anchor in anchors_of(seen)):
        wrong.append("every anchor a masked reader gets has some text in place of its words")
    return wrong


def failure_wrong(a: Answers) -> Wrong:
    told: dict[str, list[tuple[Any, Any]]] = {
        reader: [(read["status"], part(read, "error").get("code")) for read in reads_of(r)]
        for reader, r in a.by.items()
    }
    return [
        f"{reader} reads the failed read and its code, {a.kept}: {reads}"
        for reader, reads in told.items()
        if not reads or set(reads) != {("failed", a.kept)}
    ]


CASES = {
    "a template suggestion": a_template_suggestion,
    "a declined proposing read": a_declined_proposing_read,
    "a proposing read whose reply never fits": a_proposing_read_whose_reply_never_fits,
}


@pytest.mark.parametrize("case", list(CASES))
async def test_a_masked_reader_gets_no_string_of_the_document_or_the_model(
    make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    answers = await CASES[case](make, engine, monkeypatch)
    wrong = Wrong()
    for a in answers:
        assert not refused(a.by), f"{a.route}: {refused(a.by)}"
        for reader in READ_AS_KEPT:
            got = marked(a.by[reader])
            if got != a.marks:
                wrong.append(
                    f"{a.route}: {reader} reads every marked string kept there and no other; "
                    f"not read: {sorted(a.marks - got)}, not expected: {sorted(got - a.marks)}"
                )
        if shown := marked(a.by[MASKED]):
            wrong.append(f"{a.route} shows a person in a team that masks personal data {sorted(shown)}")
        if a.kept is None:
            wrong += [f"{a.route}: {said}" for said in suggestion_wrong(a)]
        else:
            wrong += [f"{a.route}: {said}" for said in failure_wrong(a)]
    assert not wrong, "\n".join(wrong)


# A proposal of typed fields: a text, a number, a true or false and a date, the first under a key that holds a number.
# The page names two records, and every value on it is one no other answer of the service holds.
TYPED_KEYS = ["acct_4410998877", "zq_marked_total", "zq_marked_paid", "zq_marked_day"]
TYPED_LABELS = ["Zq marked reference", "Zq marked total", "Zq marked paid", "Zq marked day"]
TYPED_KINDS = ["text", "number", "boolean", "date"]
TYPED: dict[str, Any] = {
    "name": NAME,
    "fields": [
        {"key": key, "label": label, "type": kind}
        for key, label, kind in zip(TYPED_KEYS, TYPED_LABELS, TYPED_KINDS, strict=True)
    ],
}
REFS, TOTALS, DAYS = ["ZQ-MARKED-REF-1", "ZQ-MARKED-REF-2"], [918273.45, 647382.91], ["2031-07-19", "2032-08-23"]
PAID, PAID_WORDS = [True, False], ["yes", "no"]
RECORDS: list[dict[str, Any]] = [
    dict(zip(TYPED_KEYS, row, strict=True)) for row in zip(REFS, TOTALS, PAID, DAYS, strict=True)
]
TYPED_PAGE = "\n".join(
    f"Ref {ref} total {total} paid {word} day {day}"
    for ref, total, word, day in zip(REFS, TOTALS, PAID_WORDS, DAYS, strict=True)
).encode()


class Typed:
    """The model proposing the typed fields, then reading them: every record the page names when asked for several,
    the first when asked for one. Each value has the type its field has, quoted as printed."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        if set(asked) == {"name", "fields"}:
            return TYPED
        quotes = [
            dict(zip(TYPED_KEYS, row, strict=True))
            for row in zip(REFS, map(str, TOTALS), PAID_WORDS, DAYS, strict=True)
        ]
        read = [
            {key: {"value": value, "quote": quoted[key], "page": 1} for key, value in record.items()}
            for record, quoted in zip(RECORDS, quotes, strict=True)
        ]
        return {"records": read} if "records" in asked else read[0]


def typed(make: Make) -> Service:
    s = make(Typed(), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    return s


def leaves(node: Any, at: str = "") -> list[tuple[str, Any]]:
    """Every key and every value of any type that an answer holds, each with the names leading to it."""
    if isinstance(node, dict):
        inside = cast(dict[str, Any], node)
        found: list[tuple[str, Any]] = []
        for key, value in inside.items():
            found += [(f"{at} (a key)", key), *leaves(value, f"{at}.{key}" if at else key)]
        return found
    if isinstance(node, list):
        return [found for item in cast(list[Any], node) for found in leaves(item, at)]
    return [(at, node)]


def marks_at(node: Any, texts: frozenset[str], numbers: frozenset[float]) -> dict[str, list[str]]:
    """Each of `texts` and `numbers` that `node` holds, as a key or a value at any depth, with where: a number is
    looked for as a number and as text, since a quote prints it."""
    found: dict[str, set[str]] = {}
    for at, leaf in leaves(node):
        if isinstance(leaf, str):
            for mark in texts:
                if mark in leaf:
                    found.setdefault(mark, set()).add(at)
        elif isinstance(leaf, int | float) and not isinstance(leaf, bool) and leaf in numbers:
            found.setdefault(str(leaf), set()).add(at)
    return {mark: sorted(where) for mark, where in sorted(found.items())}


# The routes that change a read, each answering the changed read.
CHANGES = (
    "PATCH {id}/fields/{key}",
    "POST {id}/corrections",
    "POST {id}/confirm",
    "POST {id}/rows",
    "POST {id}/rows/remove",
)
TYPED_OVER = "Typed by a person"


async def change(c: httpx.AsyncClient, url: str, route: str, key: str, headers: dict[str, str]) -> httpx.Response:
    """One change to the read at `url`, sent against its revision as the caller reads it: a value typed over the field
    `key`, the field confirmed as read, a row added to it and a row taken from it."""
    revision = data(await c.get(url, headers=headers))["revision"]
    if route == CHANGES[0]:
        return await c.patch(f"{url}/fields/{key}", json={"value": TYPED_OVER, "revision": revision}, headers=headers)
    bodies: dict[str, dict[str, Any]] = {
        CHANGES[1]: {"corrections": [{"field": key, "value": TYPED_OVER}]},
        CHANGES[2]: {"paths": [key], "revision": revision},
        CHANGES[3]: {"list": key, "index": 0, "cells": {"cell": TYPED_OVER}, "revision": revision},
        CHANGES[4]: {"list": key, "index": 0, "revision": revision},
    }
    return await c.post(f"{url}/{route.split('/', 1)[1]}", json=bodies[route], headers=headers)


async def test_a_reader_of_real_values_changes_a_proposal_as_before_and_is_never_refused_for_who_asks(
    make: Make,
) -> None:
    s = proposing(make)
    taken: dict[str, httpx.Response] = {}
    async with s.client as c:
        fid = await s.stored(PAGE, name="record.txt")
        url = f"{EXTRACTIONS}/{data(await propose(c, fid)(OPS))['id']}"
        # A service while the team masks, then a person in a team that masks nothing.
        for reader, masks, headers in ((SERVICE, True, a_builders_step(s)), (PLAIN, False, OPS)):
            s.extractor.masking = Masking(masks)
            for route in CHANGES:
                taken[f"{route} by {reader}"] = await change(c, url, route, KEYS[0], headers)
        s.extractor.masking = Masking(False)
        changed = data(await c.get(url, headers=OPS))
    wrong = Wrong()
    for what, r in taken.items():
        # A proposal has no list, so a row is refused for what was sent (400), as before; never for who asks.
        expected = 400 if "/rows" in what else 200
        if r.status_code != expected or said_to(r) == NOTHING_TO_CHANGE:
            wrong.append(f"{what}: answered as before ({expected}), never refused for who asks: {r.status_code}")
    if changed["fields"][KEYS[0]]["value"] != TYPED_OVER:
        wrong.append(f"a reader of real values reads the value typed over the field: {changed['fields'][KEYS[0]]}")
    assert not wrong, "\n".join(wrong)


# Text a masked reader is shown in place of a document's words. To anyone else it is text like any other.
SHOWN_TEXTS = {"the dots a hidden value is shown as": f"Rate {masking.HIDDEN_TEXT} table"}


def anchored_on(draft: dict[str, Any], text: str) -> dict[str, Any]:
    """A draft template with every anchor reading `text`."""
    pages: list[dict[str, Any]] = draft["pages"]
    return {**draft, "pages": [{**page, "anchors": [{**a, "text": text} for a in page["anchors"]]} for page in pages]}


def texts_kept(saved: dict[str, Any]) -> list[str]:
    """What a saved type or version keeps where a save puts text: its name, each field's label, each anchor's text."""
    version: dict[str, Any] = saved["versions"][-1] if "versions" in saved else saved
    fields: list[dict[str, Any]] = version.get("fields") or []
    drafts: list[dict[str, Any]] = version.get("templates") or []
    anchors = [str(a["text"]) for draft in drafts for a in anchors_of({"template": draft})]
    return [str(saved.get("name") or ""), *(str(f.get("label") or "") for f in fields), *anchors]


async def test_a_save_by_a_reader_of_real_values_is_never_refused_for_what_its_text_looks_like(make: Make) -> None:
    s = proposing(make)
    types = "/v1/document-types"
    saves: dict[str, tuple[httpx.Response, str]] = {}
    async with s.client as c:
        ids = await visits_read(s, c, printed(FIRST, SECOND))
        draft = data(await suggest(c, ids)(OPS))["template"]
        n = 0
        # A service while the team masks, then a person in a team that masks nothing.
        for reader, masks, headers in ((SERVICE, True, a_builders_step(s)), (PLAIN, False, OPS)):
            s.extractor.masking = Masking(masks)
            for what, text in SHOWN_TEXTS.items():
                n += 1
                field = {"key": "customer", "label": "Customer", "type": "text"}
                asked: dict[str, tuple[str, dict[str, Any], str]] = {
                    "a type named in": (types, {"id": f"zq_named_{n}", "name": f"{text} {n}", "fields": [field]}, text),
                    "a field labelled in": (
                        types,
                        {"id": f"zq_labelled_{n}", "name": f"Zq labelled {n}", "fields": [{**field, "label": text}]},
                        text,
                    ),
                    "a template anchored on": (
                        VERSIONS,
                        {"fields": VISIT["fields"], "templates": [anchored_on(draft, text)]},
                        text,
                    ),
                }
                for save, (url, body, sent) in asked.items():
                    saves[f"{reader} saves {save} {what}"] = (await c.post(url, json=body, headers=headers), sent)
    wrong = Wrong()
    for what, (r, sent) in saves.items():
        if r.status_code != 201:
            wrong.append(f"{what}: taken (201), whatever the text looks like: {r.status_code}, {r.text[:200]}")
        elif not any(sent in kept for kept in texts_kept(r.json()["data"])):
            wrong.append(f"{what}: kept as sent, {sent!r}: {texts_kept(r.json()['data'])}")
    assert not wrong, "\n".join(wrong)


def a_cell(value: Any) -> dict[str, Any]:
    """One value of a row as a read keeps it."""
    return {"value": value, "extractedValue": value, "confidence": 0.9, "needsReview": False, "citation": None}


# A saved type whose fields are named like no personal data, read from a page that prints a lettered id, a number and
# a yes. The reader gets each a little wrong, so a person corrects it and the correction is kept as an example.
LEDGER = {
    "id": "zq_ledger",
    "name": "Zq ledger",
    "fields": [
        {"key": "zq_reference", "label": "Reference", "type": "text"},
        {"key": "zq_total", "label": "Total", "type": "number"},
        {"key": "zq_settled", "label": "Settled", "type": "boolean"},
    ],
}
LETTERED, LEDGER_TOTAL = "BUS-7781", 918273.45
LEDGER_LINES = {
    "zq_reference": f"Reference {LETTERED}",
    "zq_total": f"Total {LEDGER_TOTAL}",
    "zq_settled": "Settled yes",
}
LEDGER_READ: dict[str, Any] = {"zq_reference": f"ref {LETTERED}", "zq_total": 918273.0, "zq_settled": False}
LEDGER_RIGHT: dict[str, Any] = {"zq_reference": LETTERED, "zq_total": LEDGER_TOTAL, "zq_settled": True}
EXAMPLES = f"/v1/document-types/{LEDGER['id']}/examples"


class Misread:
    """The model reading the ledger's fields a little wrong, each quoted with the line it is printed on."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        return {
            key: {"value": value, "quote": LEDGER_LINES[key], "page": 1}
            for key, value in LEDGER_READ.items()
            if key in asked
        }


def taught(r: httpx.Response) -> dict[str, tuple[Any, Any]]:
    """Each example's line and value, by the field it teaches."""
    return {example["field"]: (example["line"], example["value"]) for example in of(r)}


async def test_only_a_masked_reader_gets_each_line_and_value_of_a_types_examples_hidden(make: Make) -> None:
    s = make(Misread(), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    async with s.client as c:
        data(await c.post("/v1/document-types", json=LEDGER, headers=OPS), 201)
        fid = await s.stored("\n".join(LEDGER_LINES.values()).encode(), name="ledger.txt")
        read = data(await c.post(EXTRACTIONS, json={"fileId": fid, "documentTypeId": LEDGER["id"]}, headers=OPS))
        for key, value in LEDGER_RIGHT.items():
            data(await c.patch(f"{EXTRACTIONS}/{read['id']}/fields/{key}", json={"value": value}, headers=OPS))
        by = await each_reader(s, lambda headers: c.get(EXAMPLES, headers=headers))
    assert not refused(by), refused(by)
    kept = {key: (LEDGER_LINES[key], value) for key, value in LEDGER_RIGHT.items()}
    for reader in READ_AS_KEPT:
        assert taught(by[reader]) == kept, (
            f"{reader} reads each example's line and value as kept, whatever the team shows its people: "
            f"{taught(by[reader])}"
        )
    hidden = dict.fromkeys(kept, (masking.HIDDEN_TEXT, masking.HIDDEN_TEXT))
    assert taught(by[MASKED]) == hidden, (
        "a masked reader gets the text shown in place of a hidden value for each example's line and value, whatever "
        f"the value's type: {taught(by[MASKED])}"
    )
    assert frame(of(by[MASKED]), "line", "value") == frame(of(by[PLAIN]), "line", "value"), (
        "hiding changes an example's line and value, never its id, its field, its read, who corrected it or when"
    )


# ── beyond a proposal: saved templates, typed reads, stored rows and the fields a reader writes ──

TYPES = "/v1/document-types"
VISIT_URL = f"{TYPES}/{VISIT['id']}"
# Lettered ids no pattern finds: only the name of the field they are read under says they are personal data.
OLD_ID, NEW_ID = "BUS-7781", "BUS-9902"
HOLDER = "Dana Reyes"
ACCOUNT_FIELD: dict[str, Any] = {"key": "account_number", "label": "Account number", "type": "text"}


class Says:
    """The model answering each field asked for with what a test tells it, as one record or as the only record of
    several, and counting how often it is asked."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.asked = 0

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        self.asked += 1
        asked: dict[str, Any] = schema["properties"]
        if "records" in asked:
            return {"records": [self.answer]}
        return {key: value for key, value in self.answer.items() if key in asked}


def saying(make: Make, answer: dict[str, Any]) -> tuple[Service, Says]:
    """The service with the team reading real values, and the model that reads `answer`."""
    model = Says(answer)
    s = make(model, Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    return s, model


def unanswered(by: dict[str, httpx.Response]) -> dict[str, str]:
    return {who: f"{r.status_code} {r.text[:300]}" for who, r in by.items() if r.status_code not in (200, 201, 202)}


def said_to(r: httpx.Response) -> Any:
    """The sentence a refusal says."""
    error: dict[str, Any] = r.json().get("error") or {}
    return error.get("message")


async def read_on_every_route(
    s: Service, c: httpx.AsyncClient, asked: dict[str, Any], step: dict[str, str] | None = None
) -> dict[str, dict[str, httpx.Response]]:
    """One read as `asked`, answered to each reader by each route that answers a read: asked for anew, fetched by its
    id, and in its file's list."""
    eid = str(data(await c.post(EXTRACTIONS, json=asked, headers=OPS))["id"])
    return {
        f"POST {EXTRACTIONS}": await each_reader(
            s, lambda headers: c.post(EXTRACTIONS, json=asked, headers=headers), step
        ),
        f"GET {EXTRACTIONS}/{{id}}": await each_reader(s, fetched(c, eid), step),
        f"GET {EXTRACTIONS}?fileId=": await each_reader(s, listed(c, str(asked["fileId"])), step),
    }


def cells_of(r: httpx.Response, key: str) -> list[dict[str, Any]]:
    """The answer of the field `key` in each read an answer carries, and in each record of a read of several."""
    return [part(part(held, "fields"), key) for read in reads_of(r) for held in rows(read, "records") or [read]]


def saved_templates(r: httpx.Response) -> list[dict[str, Any]]:
    """Every saved template an answer carries: a version's, or those of each version of a type."""
    found: dict[str, Any] = of(r)
    versions: list[dict[str, Any]] = found.get("versions", [found])
    return [template for version in versions for template in rows(version, "templates")]


def anchor_texts(saved: list[dict[str, Any]]) -> list[str]:
    return [str(anchor["text"]) for template in saved for anchor in anchors_of({"template": template})]


async def a_saved_template(s: Service, c: httpx.AsyncClient) -> dict[str, Any]:
    """The visit's type, one read of it, and the template drafted from that read saved as the type's second version:
    the draft, anchored on the marked words the page prints."""
    ids = await visits_read(s, c, printed(FIRST, SECOND))
    draft: dict[str, Any] = data(await suggest(c, ids)(OPS))["template"]
    data(await c.post(VERSIONS, json={"fields": VISIT["fields"], "templates": [draft]}, headers=OPS), 201)
    return draft


async def test_a_masked_reader_gets_no_anchor_word_of_a_saved_template_from_any_route_that_answers_one(
    make: Make,
) -> None:
    s = proposing(make)
    numbers = iter(range(1, 10))
    async with s.client as c:
        draft = await a_saved_template(s, c)
        step = a_builders_step(s)

        def a_new_type(headers: dict[str, str]) -> Awaitable[httpx.Response]:
            n = next(numbers)
            body = {**VISIT, "id": f"zq_anchored_{n}", "name": f"Zq anchored {n}", "templates": [draft]}
            return c.post(TYPES, json=body, headers=headers)

        sent = {"fields": VISIT["fields"], "templates": [draft]}
        carried = {"fields": VISIT["fields"]}
        answers = {
            f"POST {VERSIONS} (its templates sent)": await each_reader(
                s, lambda headers: c.post(VERSIONS, json=sent, headers=headers), step
            ),
            f"POST {VERSIONS} (its templates carried forward)": await each_reader(
                s, lambda headers: c.post(VERSIONS, json=carried, headers=headers), step
            ),
            f"POST {TYPES}": await each_reader(s, a_new_type, step),
            f"GET {VISIT_URL}": await each_reader(s, lambda headers: c.get(VISIT_URL, headers=headers), step),
            f"GET {VERSIONS}/2": await each_reader(s, lambda headers: c.get(f"{VERSIONS}/2", headers=headers), step),
        }
    wrong = Wrong()
    for route, by in answers.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        for reader in READ_AS_KEPT:
            texts = anchor_texts(saved_templates(by[reader]))
            if not texts or set(texts) != set(ANCHORS):
                wrong.append(f"{route}: {reader} reads each saved anchor's words as kept, {ANCHORS}: {texts}")
        real, seen = saved_templates(by[PLAIN]), saved_templates(by[MASKED])
        shown = anchor_texts(seen)
        if shown != [masking.HIDDEN_TEXT] * len(anchor_texts(real)):
            wrong.append(f"{route}: a masked reader gets the text shown in place of a hidden value for each: {shown}")
        if frame(seen, "text") != frame(real, "text"):
            wrong.append(f"{route}: hiding changes an anchor's words, never a template's id, pages, boxes or zones")
    assert not wrong, "\n".join(wrong)


async def test_a_masked_readers_save_of_the_text_shown_for_a_hidden_anchor_is_refused_and_replaces_no_saved_anchor(
    make: Make,
) -> None:
    s = proposing(make)
    sentence: Any = getattr(masking, "ANCHOR_HIDDEN", None)
    async with s.client as c:
        draft = await a_saved_template(s, c)
        dotted = anchored_on(draft, masking.HIDDEN_TEXT)
        new_type = {**VISIT, "id": "zq_dotted", "name": "Zq dotted", "templates": [dotted]}
        s.extractor.masking = Masking(True)
        refusals = {
            f"POST {VERSIONS}": await c.post(
                VERSIONS, json={"fields": VISIT["fields"], "templates": [dotted]}, headers=OPS
            ),
            f"POST {TYPES}": await c.post(TYPES, json=new_type, headers=OPS),
        }
        s.extractor.masking = Masking(False)
        kept = data(await c.get(VISIT_URL, headers=OPS))
        made = await c.get(f"{TYPES}/{new_type['id']}", headers=OPS)
    wrong = Wrong()
    if not isinstance(sentence, str) or not sentence.strip():
        wrong.append(f"masking.ANCHOR_HIDDEN is the one sentence such a refusal says: {sentence!r}")
    for route, r in refusals.items():
        if r.status_code != 400 or said_to(r) != sentence:
            wrong.append(f"{route}: refused (400) in that one sentence: {r.status_code}, {said_to(r)!r}")
        if marked(r):
            wrong.append(f"{route}: the refusal holds {sorted(marked(r))}")
    versions: list[dict[str, Any]] = kept["versions"]
    latest = max(versions, key=lambda version: int(version["version"]))
    stayed = (kept["latestVersion"], anchor_texts(rows(latest, "templates")))
    if stayed != (2, ANCHORS):
        wrong.append(f"the type keeps its second version and its anchors' words, {ANCHORS}: {stayed}")
    if made.status_code != 404:
        wrong.append(f"no type is made of a refused save: {made.status_code}")
    assert not wrong, "\n".join(wrong)


def missed(read: dict[str, Any]) -> list[Any]:
    """The anchors a typed read says its page lacks."""
    found: list[Any] = part(read, "templateMiss").get("missingAnchors") or []
    return found


async def test_a_masked_reader_gets_no_anchor_word_that_a_typed_read_says_its_page_lacks(make: Make) -> None:
    s = proposing(make)
    async with s.client as c:
        await a_saved_template(s, c)
        # A page of another layout: the type's template does not match it, so the read names the anchors it lacks.
        fid = await s.stored(printed(ODD_LINE), name="other.pdf", mime=PDF)
        answers = await read_on_every_route(s, c, {"fileId": fid, "documentTypeId": VISIT["id"]})
    wrong = Wrong()
    for route, by in answers.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        for reader in READ_AS_KEPT:
            lacks = [missed(read) for read in reads_of(by[reader])]
            if not lacks or not all(names and set(names) <= set(ANCHORS) for names in lacks):
                wrong.append(f"{route}: {reader} reads the words of each anchor the page lacks, of {ANCHORS}: {lacks}")
        real, seen = reads_of(by[PLAIN]), reads_of(by[MASKED])
        if [missed(read) for read in seen] != [[masking.HIDDEN_TEXT] * len(missed(read)) for read in real]:
            wrong.append(
                f"{route}: a masked reader gets the text shown in place of a hidden value for each anchor the page "
                f"lacks, as many as there are: {[missed(read) for read in seen]}"
            )
        if [frame(part(read, "templateMiss"), "missingAnchors") for read in seen] != [
            frame(part(read, "templateMiss"), "missingAnchors") for read in real
        ]:
            wrong.append(f"{route}: hiding changes the anchors' words, never the template's id or its score")
    assert not wrong, "\n".join(wrong)


# A page that prints an account's old id crossed out before its new one. The reader copies both, quoting the new one.
STRUCK_PAGE = f"Account number ~~{OLD_ID}~~ {NEW_ID}"
STRUCK_SAID = {ACCOUNT_FIELD["key"]: {"value": f"{OLD_ID} {NEW_ID}", "quote": NEW_ID, "page": 1}}


# A value quoted with the whole line it is printed on, where nothing before the value says what it is.
QUOTED_LINE = f"Holder {HOLDER} {OLD_ID} Gold"
QUOTED_SAID = {ACCOUNT_FIELD["key"]: {"value": OLD_ID, "quote": QUOTED_LINE, "page": 1}}


async def test_a_masked_reader_gets_no_value_of_a_field_named_as_personal_data_in_a_quote_of_each_of_several_records(
    make: Make,
) -> None:
    s, _ = saying(make, QUOTED_SAID)
    kind = {"id": "zq_quoted", "name": "Zq quoted", "many": True, "fields": [ACCOUNT_FIELD]}
    async with s.client as c:
        data(await c.post(TYPES, json=kind, headers=OPS), 201)
        fid = await s.stored(QUOTED_LINE.encode(), name="holder.txt")
        answers = await read_on_every_route(s, c, {"fileId": fid, "documentTypeId": kind["id"]})
    wrong = Wrong()
    for route, by in answers.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        quotes: dict[str, list[Any]] = {
            reader: [part(cell, "citation").get("quote") for cell in cells_of(r, str(ACCOUNT_FIELD["key"]))]
            for reader, r in by.items()
        }
        for reader in READ_AS_KEPT:
            several = ["records" in read for read in reads_of(by[reader])]
            if not quotes[reader] or set(quotes[reader]) != {QUOTED_LINE} or not all(several):
                wrong.append(f"{route}: {reader} reads the value's quote, its whole line: {quotes[reader]}")
        if len(quotes[MASKED]) != len(quotes[PLAIN]):
            wrong.append(f"{route}: a masked reader gets as many quotes as are kept: {quotes[MASKED]}")
        if shown := [quote for quote in quotes[MASKED] if not isinstance(quote, str) or OLD_ID in quote]:
            wrong.append(f"{route} shows a person in a team that masks personal data the value in its quote: {shown}")
    assert not wrong, "\n".join(wrong)


# A read in an older form, with pages.
FULL_TEXT = f"Zq record\nRef {VALUE}\nName {PERSON}"
FULL_TEXT_REQUEST: dict[str, Any] = {"fields": [], "many": False, "ocr": True, "reviewBelow": None, "read": "text"}


def full_text(file_id: str) -> dict[str, Any]:
    cells = [{"row": 0, "col": 0, "text": "Ref"}, {"row": 0, "col": 1, "text": VALUE}]
    return {
        "fileId": file_id,
        "text": FULL_TEXT,
        "pages": [{"number": 1, "text": FULL_TEXT, "tables": [{"cells": cells}]}],
    }


async def test_a_masked_reader_gets_no_text_of_a_read_in_an_older_form(make: Make, engine: AsyncEngine) -> None:
    s = proposing(make)
    async with s.client as c:
        fid = await s.stored(PAGE, name="record.txt")
        eid = str(data(await propose(c, fid)(OPS))["id"])
        was = full_text(fid)
        await rewritten(engine, s, eid, request=json.dumps(FULL_TEXT_REQUEST), result=json.dumps(was))
        answers = {
            f"GET {EXTRACTIONS}/{{id}}": await each_reader(s, fetched(c, eid)),
            f"GET {EXTRACTIONS}?fileId=": await each_reader(s, listed(c, fid)),
        }
    wrong = Wrong()
    for route, by in answers.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        for reader in READ_AS_KEPT:
            held: list[tuple[Any, Any]] = [(read.get("text"), read.get("pages")) for read in reads_of(by[reader])]
            if held != [(was["text"], was["pages"])]:
                wrong.append(f"{route}: {reader} reads the text and each page's text and tables as kept: {held}")
        if shown := marks_at(by[MASKED].json(), frozenset({VALUE, PERSON}), frozenset()):
            wrong.append(f"{route} shows a person in a team that masks personal data {shown}")
        if [read.get("id") for read in reads_of(by[MASKED])] != [eid]:
            wrong.append(f"{route}: a masked reader is answered the same read, {eid}")
    assert not wrong, "\n".join(wrong)


# A failed read's row by its code, and what its answer holds beside the code.
REJECTED_BY = "zq_runs"
REJECTED_WORDS = "A check of the document type rejected this read."
DECLINED_WORDS = DECLINED_ROW.removesuffix(" It said: ")
FAILED_ROWS: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "reply_declined": (f"{DECLINED_ROW}{REFUSAL}", {}, {"message": DECLINED_WORDS}),
    "schema_error": (
        WORDS["schema_error"],
        {"details": [f"fields: '{REPLY_START}' is not of type 'array'", REPLIED + NAME]},
        {"message": WORDS["schema_error"]},
    ),
    "check_rejected": (
        REJECTED_WORDS,
        {
            "details": [REJECTED_BY],
            "text": f"Ref {VALUE}",
            "fields": {KEYS[0]: a_cell(VALUE)},
            "zq_marked_extra": PERSON,
        },
        {"message": REJECTED_WORDS, "details": [REJECTED_BY]},
    ),
}
FAILED_MARKS = frozenset({VALUE, PERSON, KEYS[0], "zq_marked_extra", REFUSAL, REPLY_START, NAME})


@pytest.mark.parametrize("code", list(FAILED_ROWS))
async def test_a_failed_reads_error_holds_its_code_its_sentence_and_the_check_named_and_nothing_else_of_its_row(
    make: Make, engine: AsyncEngine, code: str
) -> None:
    sentence, result, answered = FAILED_ROWS[code]
    s = proposing(make)
    # Asked through a client that does not hold an answer to the documented shape, so the case says what the error
    # holds in its own words.
    plain_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url="http://documents")
    async with s.client as c, plain_client as unchecked:
        [eid] = await visits_read(s, c, printed(FIRST, SECOND))
        fid = str(data(await fetched(c, eid)(OPS))["fileId"])
        columns = {"status": "failed", "error_code": code, "error": sentence, "result": json.dumps(result)}
        await rewritten(engine, s, eid, **columns)
        before = await stored(engine, s, eid)
        answers = {
            f"GET {EXTRACTIONS}/{{id}}": await each_reader(s, fetched(unchecked, eid)),
            f"GET {EXTRACTIONS}?fileId=": await each_reader(s, listed(unchecked, fid)),
        }
        after = await stored(engine, s, eid)
    wrong = Wrong()
    for route, by in answers.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        for reader, r in by.items():
            errors = [{k: v for k, v in part(read, "error").items() if v is not None} for read in reads_of(r)]
            if errors != [{"code": code, **answered}]:
                wrong.append(f"{route}: {reader} reads the code, the sentence and the check named, alone: {errors}")
            elif shown := marks_at(r.json(), FAILED_MARKS, frozenset()):
                wrong.append(f"{route} shows {reader} what the failed row holds beside them: {shown}")
    assert not wrong, "\n".join(wrong)
    assert after == before, f"reading a failed row leaves it as stored: {after}"


# Fields whose names say nothing of personal data: a key that says nothing over a marked text, and a number. The page
# prints an older text crossed out, so the first field's answer carries a reason too.
WRITTEN: list[dict[str, Any]] = [
    {"key": "x", "label": "Zq typed label", "type": "text"},
    {"key": "zq_typed_total", "label": "Zq typed total", "type": "number"},
]
WRITTEN_KEYS = [str(f["key"]) for f in WRITTEN]
WRITTEN_PAGE = f"Ref ~~{SECOND_VALUE}~~ {VALUE} total {TOTALS[0]}"
WRITTEN_SAID = {
    "x": {"value": f"{SECOND_VALUE} {VALUE}", "quote": WRITTEN_PAGE, "page": 1},
    "zq_typed_total": {"value": TOTALS[0], "quote": f"total {TOTALS[0]}", "page": 1},
}


# A saved type whose keys say nothing: only a field's label says its value is personal data. One holds a lettered id,
# one a number, and a list has a column labelled so.
LABELLED_CODE = 918273
LABELLED: dict[str, Any] = {
    "id": "zq_labelled",
    "name": "Zq labelled",
    "fields": [
        {"key": "ref", "label": "Account number", "type": "text"},
        {"key": "code", "label": "Tax ID", "type": "number"},
        {
            "key": "lines",
            "label": "Lines",
            "type": "list",
            "fields": [
                {"key": "who", "label": "Holder", "type": "text"},
                {"key": "col", "label": "Account number", "type": "text"},
            ],
        },
    ],
}
LABELLED_URL = f"{TYPES}/{LABELLED['id']}"
LABELLED_PAGE = f"Reference {OLD_ID}\nCode {LABELLED_CODE}\nRow {HOLDER} {NEW_ID}"
LABELLED_SAID = {
    "ref": {"value": OLD_ID, "quote": OLD_ID, "page": 1},
    "code": {"value": LABELLED_CODE, "quote": str(LABELLED_CODE), "page": 1},
    "lines": {"rows": [{"quote": f"Row {HOLDER} {NEW_ID}", "page": 1, "cells": {"who": HOLDER, "col": NEW_ID}}]},
}
LABELLED_EXPECTED: dict[str, Any] = {"ref": OLD_ID, "code": LABELLED_CODE}
LABELLED_REAL: dict[str, Any] = {**LABELLED_EXPECTED, "col": NEW_ID}


def labelled_values(read: dict[str, Any]) -> dict[str, list[Any]]:
    """Each value a read of the labelled type holds for its two fields and its list's column: as scored, as read, and
    in the list's plain rows."""
    fields = part(read, "fields")
    listing = part(fields, "lines")
    [row] = rows(listing, "rows") or [{}]
    [plain] = rows(listing, "value") or [{}]
    column = part(part(row, "cells"), "col")
    return {
        "ref": [part(fields, "ref").get(name) for name in ("value", "extractedValue")],
        "code": [part(fields, "code").get(name) for name in ("value", "extractedValue")],
        "col": [column.get("value"), column.get("extractedValue"), plain.get("col")],
    }


def real_among(values: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """The values that are still the real ones, by field."""
    held = {key: [v for v in found if v == LABELLED_REAL[key]] for key, found in values.items()}
    return {key: found for key, found in held.items() if found}


async def test_a_masked_reader_gets_no_value_of_a_saved_field_that_only_its_label_names_as_personal_data(
    make: Make,
) -> None:
    s, _ = saying(make, LABELLED_SAID)
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=LABELLED, headers=OPS), 201)
        fid = await s.stored(LABELLED_PAGE.encode(), name="labelled.txt")
        reads = await read_on_every_route(s, c, {"fileId": fid, "documentTypeId": LABELLED["id"]}, step)
    wrong = Wrong()
    for route, by in reads.items():
        assert not unanswered(by), f"{route}: {unanswered(by)}"
        for reader in READ_AS_KEPT:
            for read in reads_of(by[reader]):
                if any(set(found) != {LABELLED_REAL[key]} for key, found in labelled_values(read).items()):
                    wrong.append(f"{route}: {reader} reads each value as kept: {labelled_values(read)}")
        for read in reads_of(by[MASKED]):
            if shown := real_among(labelled_values(read)):
                wrong.append(f"{route} shows a person in a team that masks personal data {shown}")
            [row] = rows(part(part(read, "fields"), "lines"), "rows") or [{}]
            if part(part(row, "cells"), "who").get("value") != HOLDER:
                wrong.append(f"{route}: a column no name marks as personal data is read: {row}")
    assert not wrong, "\n".join(wrong)


# ── a sample's expected values ──

# How a masked reader is shown the labelled type's reference: text that stands for the value, which no file prints.
SHOWN_REFERENCE = "[account]"
AMONG_WORDS = f"see {SHOWN_REFERENCE} on file"
# A sample whose expected reference is not a value, by who sends it: whether their team masks, and the text.
NOT_A_VALUE: dict[str, tuple[bool, str]] = {
    "a masked reader expects words that hold the text a hidden value is shown as": (True, AMONG_WORDS),
    "a person in a team that masks nothing expects that text and nothing else": (False, f" {SHOWN_REFERENCE} "),
}


def expecting(file_id: str, reference: str) -> dict[str, Any]:
    return {"fileId": file_id, "expected": {**LABELLED_EXPECTED, "ref": reference}}


@pytest.mark.parametrize("sent", list(NOT_A_VALUE))
async def test_a_sample_that_expects_the_text_a_hidden_value_is_shown_as_is_refused_and_keeps_no_sample_and_no_file(
    make: Make, sent: str
) -> None:
    masks, reference = NOT_A_VALUE[sent]
    s, _ = saying(make, LABELLED_SAID)
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=LABELLED, headers=OPS), 201)
        fid = await s.stored(LABELLED_PAGE.encode(), name="labelled.txt")
        # A second file of other bytes: the same bytes stored again are the same file, which the first sample holds.
        other = await s.stored(f"{LABELLED_PAGE}\nZq second copy".encode(), name="labelled-again.txt")
        # A sample the type already has, so the list a refusal leaves alone is not empty.
        data(await c.post(f"{LABELLED_URL}/samples", json=expecting(fid, OLD_ID), headers=OPS), 201)
        before = rows(data(await c.get(LABELLED_URL, headers=step)), "samples")
        held = {file: set(refs) for file, refs in s.files.references.items()}
        s.extractor.masking = Masking(masks)
        r = await c.post(f"{LABELLED_URL}/samples", json=expecting(other, reference), headers=OPS)
        after = rows(data(await c.get(LABELLED_URL, headers=step)), "samples")
    error: dict[str, Any] = r.json().get("error") or {}
    assert (r.status_code, error.get("code")) == (400, "validation_failed"), (
        f"{sent}: a sample is refused (400, validation_failed) as a typed value is: {r.status_code}, "
        f"{error.get('code')!r}"
    )
    assert len(before) == 1 and after == before, f"a refused sample leaves the type's samples as kept: {after}"
    assert other != fid and list(held) == [fid], f"the two files differ and only the first sample's is held: {held}"
    now = {file: refs for file, refs in s.files.references.items() if refs}
    assert now == held, f"no file is held for a refused sample; held before {held}, and after {now}"


# Who still saves such text as an expected value: a service whatever it sends, and a person in a team that masks
# nothing when the text stands among words of their own.
A_VALUE: dict[str, tuple[bool, str]] = {SERVICE: (True, SHOWN_REFERENCE), PLAIN: (False, AMONG_WORDS)}


@pytest.mark.parametrize("reader", list(A_VALUE))
async def test_a_sample_from_a_reader_of_real_values_keeps_what_it_expects_as_sent(make: Make, reader: str) -> None:
    masks, reference = A_VALUE[reader]
    s, _ = saying(make, LABELLED_SAID)
    step = a_builders_step(s)
    async with s.client as c:
        data(await c.post(TYPES, json=LABELLED, headers=OPS), 201)
        fid = await s.stored(LABELLED_PAGE.encode(), name="labelled.txt")
        s.extractor.masking = Masking(masks)
        headers = step if reader == SERVICE else OPS
        r = await c.post(f"{LABELLED_URL}/samples", json=expecting(fid, reference), headers=headers)
        kept = rows(data(await c.get(LABELLED_URL, headers=step)), "samples")
    assert r.status_code == 201, (
        f"{reader} saves a sample, whatever its text looks like: {r.status_code} {r.text[:300]}"
    )
    assert [part(sample, "expected").get("ref") for sample in kept] == [reference], (
        f"the sample keeps what {reader} sent it to expect: {kept}"
    )
    assert s.files.references.get(fid), "the sample's file is held while the sample names it"
