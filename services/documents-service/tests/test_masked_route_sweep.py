"""Every route that answers a model the product's table marks (`ops_documents.masking.MARKS`), called as a person in a
team that masks personal data (the aiStepsMaskPersonalData policy), against data that holds a marked value where the
table says such a reader gets none: a field's value, a text of the document or the model, a hidden word.

test_masked_route_table.py proves that every place of every answer model has a mark. A mark does nothing on a route
that answers the stored record without reading the table, so this file calls each route. The routes are read from the
app's own route table, as that file reads them; what is written here is only how to call each one (`SWEPT`, by the
sample that makes its data). A route of a marked model that has no call here fails by name, and so does a call for a
route the app no longer has: a new route gets a call in the sample that fits it.

Each call is made twice, by the same person: while their team masks nothing, where the answer must hold a marked value
(or the call proves nothing), and while it masks, where the answer must hold none. `NOTHING_READ_YET` names a route
whose answer holds no value at the moment it is called, and why, and `REFUSED` one that refuses a person in a team that
masks.

The samples are the ones the masking cases use: a read of a saved type with a field named as personal data, a packet
split into its documents and a file classified, a type with a template drafted from a read, and a type with a sample,
a finished test run, a finished try and an example a correction left. The model is the only fake, and the team's
policy is faked as test_masked_reads.py fakes it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extractions import Floor
from .test_masked_other_reads import PAGE, PARTITION, REAL, RECORD, VISIT, of, printed, split_packet
from .test_masked_other_reads import service as packet_service
from .test_masked_reads import Masking
from .test_masked_route_table import EXTRACTIONS, TYPE, TYPES, covered, root, table
from .test_masked_structure_only import (
    ACCOUNT_FIELD,
    ANCHORS,
    FIRST,
    HOLDER,
    OLD_ID,
    PERSON,
    SECOND,
    VALUE,
    VERSIONS,
    proposing,
    saying,
    suggest,
    visits_read,
)
from .test_split_differences import BODY, PRINTED, Several, several_read
from .test_splits import INITIAL, all_read, move, settled

SPLITS = "/v1/documents/splits"
READ = f"{EXTRACTIONS}/{{extraction_id}}"
SPLIT = f"{SPLITS}/{{split_id}}"

# The two readers each call is answered to: the same person, while their team masks nothing and while it masks.
SHOWN, MASKED = "a person in a team that masks nothing", "a person in a team that masks personal data"
Pair = dict[str, httpx.Response]
# One sample's calls: each route it calls, as the app's route table names it, with the answer to each reader.
Calls = dict[str, Pair]
# Every call one reader makes of a sample, by route.
Asks = Callable[[httpx.AsyncClient], Awaitable[dict[str, httpx.Response]]]


async def by_each(s: Service, c: httpx.AsyncClient, asks: Asks) -> Calls:
    """`asks` made by the person while their team masks nothing, then while it masks. The team is left masking."""
    out: Calls = {}
    for reader, masks in ((SHOWN, False), (MASKED, True)):
        s.extractor.masking = Masking(masks)
        for route, r in (await asks(c)).items():
            out.setdefault(route, {})[reader] = r
    return out


# ── a read of a saved type ──

ACCOUNT_KEY = str(ACCOUNT_FIELD["key"])
# A statement: its account number is personal data by its field's name; the rest are words a person may change.
STATEMENT: dict[str, Any] = {
    "id": "zq_swept_statement",
    "name": "Zq swept statement",
    "fields": [
        ACCOUNT_FIELD,
        {"key": "plan", "label": "Plan", "type": "text"},
        {"key": "tier", "label": "Tier", "type": "text"},
        {"key": "note", "label": "Note", "type": "text"},
        {
            "key": "lines",
            "label": "Lines",
            "type": "list",
            "fields": [{"key": "item", "label": "Item", "type": "text"}],
        },
    ],
}
STATEMENT_PAGE = f"Account number {OLD_ID}\nPlan Gold\nTier First\nNote Paid\nBolts"
STATEMENT_SAID: dict[str, Any] = {
    ACCOUNT_KEY: {"value": OLD_ID, "quote": f"Account number {OLD_ID}", "page": 1},
    "plan": {"value": "Gold", "quote": "Plan Gold", "page": 1},
    "tier": {"value": "First", "quote": "Tier First", "page": 1},
    "note": {"value": "Paid", "quote": "Note Paid", "page": 1},
    "lines": {"rows": [{"quote": "Bolts", "page": 1, "cells": {"item": "Bolts"}}]},
}


async def a_read(make: Make) -> Calls:
    """A read of the statement asked for by each reader, then changed by them in each way a read is changed, fetched
    and listed. Every answer is the read, with its account number."""
    s, _ = saying(make, STATEMENT_SAID)

    async def asks(c: httpx.AsyncClient) -> dict[str, httpx.Response]:
        asked = {"fileId": fid, "documentTypeId": STATEMENT["id"]}
        made = await c.post(EXTRACTIONS, json=asked, headers=OPS)
        url = f"{EXTRACTIONS}/{of(made)['id']}"
        out = {f"POST {EXTRACTIONS}": made}

        async def change(route: str, verb: str, under: str, body: dict[str, Any], *, revised: bool = True) -> None:
            # Against the read's revision as this reader last got it, which every answer of a read carries.
            against = {"revision": of(list(out.values())[-1])["revision"]} if revised else {}
            out[route] = await c.request(verb, f"{url}{under}", json={**body, **against}, headers=OPS)
            assert out[route].status_code == 200, f"{route}: {out[route].status_code} {out[route].text[:300]}"

        await change(f"PATCH {READ}/fields/{{key}}", "PATCH", "/fields/plan", {"value": "Silver"})
        typed = {"corrections": [{"field": "tier", "value": "Second"}]}
        await change(f"POST {READ}/corrections", "POST", "/corrections", typed, revised=False)
        await change(f"POST {READ}/confirm", "POST", "/confirm", {"paths": ["note"]})
        await change(f"POST {READ}/rows", "POST", "/rows", {"list": "lines", "index": 1, "cells": {"item": "Nuts"}})
        await change(f"POST {READ}/rows/remove", "POST", "/rows/remove", {"list": "lines", "index": 1})
        out[f"GET {READ}"] = await c.get(url, headers=OPS)
        out[f"GET {EXTRACTIONS}"] = await c.get(EXTRACTIONS, params={"fileId": fid}, headers=OPS)
        return out

    async with s.client as c:
        data(await c.post(TYPES, json=STATEMENT, headers=OPS), 201)
        fid = await s.stored(STATEMENT_PAGE.encode(), name="statement.txt")
        return await by_each(s, c, asks)


# ── a packet split into its documents, and a file classified ──


async def a_split_and_a_classification(make: Make) -> Calls:
    """The packet of test_masked_other_reads.py, split and each document read, then asked for again, fetched, saved as
    it is and one document read again by each reader; and the record's file classified. Each document's first line
    and the model's reason repeat the file."""
    s = packet_service(make)

    async def asks(c: httpx.AsyncClient) -> dict[str, httpx.Response]:
        url = f"{SPLITS}/{split['id']}"
        out = {
            "POST /v1/documents/classifications": await c.post(
                "/v1/documents/classifications", json={"fileId": fid}, headers=OPS
            ),
            f"POST {SPLITS}": await c.post(SPLITS, json={"fileId": split["fileId"]}, headers=OPS),
            f"GET {SPLITS}": await c.get(SPLITS, params={"fileId": split["fileId"]}, headers=OPS),
            f"GET {SPLIT}": await c.get(url, headers=OPS),
        }
        revision = int(of(out[f"GET {SPLIT}"])["revision"])
        out[f"PUT {SPLIT}/segments"] = await move(c, split["id"], revision, PARTITION)
        again = f"{url}/segments/{split['segments'][0]['id']}/read"
        out[f"POST {SPLIT}/segments/{{segment_id}}/read"] = await c.post(again, headers=OPS)
        # The document is read again in the background: the next reader finds the split done.
        assert all_read(await settled(c, split["id"], all_read)), "the split is done again after one document's read"
        return out

    async with s.client as c:
        split = await split_packet(s, c)
        data(await c.post(TYPES, json=RECORD, headers=OPS), 201)
        fid = await s.stored(PAGE, name="record.txt")
        return await by_each(s, c, asks)


# ── a packet whose documents do not agree ──


async def a_packet_that_differs(make: Make) -> Calls:
    """The packet of test_split_differences.py, whose documents print two social security numbers: the values that
    differ, asked for by each reader."""
    s = make(Several(BODY, INITIAL), Floor(0.8), Prices())

    async def asks(c: httpx.AsyncClient) -> dict[str, httpx.Response]:
        return {f"GET {SPLIT}/differences": await c.get(f"{SPLITS}/{split['id']}/differences", headers=OPS)}

    async with s.client as c:
        split = await several_read(s, c)
        return await by_each(s, c, asks)


# ── a type with a template drafted from a read ──


async def a_drafted_template(make: Make) -> Calls:
    """The visit's type of test_masked_structure_only.py with one read of its printed form: a template drafted from
    the read, saved as a version and with a new type by each reader, and the saved version fetched. The draft is
    anchored on the marked words the page prints."""
    s = proposing(make)
    made = 0

    async def asks(c: httpx.AsyncClient) -> dict[str, httpx.Response]:
        nonlocal made
        made += 1
        new_type = {**VISIT, "id": f"zq_swept_visit_{made}", "name": f"Zq swept visit {made}", "templates": [draft]}
        saved = await c.post(VERSIONS, json={"fields": VISIT["fields"], "templates": [draft]}, headers=OPS)
        return {
            f"POST {TYPE}/templates/suggest": await suggest(c, ids)(OPS),
            f"POST {TYPE}/versions": saved,
            f"POST {TYPES}": await c.post(TYPES, json=new_type, headers=OPS),
            f"GET {TYPE}/versions/{{version}}": await c.get(f"{VERSIONS}/{of(saved)['version']}", headers=OPS),
        }

    async with s.client as c:
        ids = await visits_read(s, c, printed(FIRST, SECOND))
        draft: dict[str, Any] = data(await suggest(c, ids)(OPS))["template"]
        return await by_each(s, c, asks)


# ── a type with a sample, a test run and an example ──

LEDGER: dict[str, Any] = {
    "id": "zq_swept_ledger",
    "name": "Zq swept ledger",
    "fields": [ACCOUNT_FIELD, {"key": "holder", "label": "Holder", "type": "text"}],
}
LEDGER_URL = f"{TYPES}/{LEDGER['id']}"
LEDGER_PAGE = f"Account number {OLD_ID}\nHolder {HOLDER}"
# The reader copies a word too many, so a person corrects the number and the correction is kept as an example.
LEDGER_SAID: dict[str, Any] = {
    ACCOUNT_KEY: {"value": f"no {OLD_ID}", "quote": f"Account number {OLD_ID}", "page": 1},
    "holder": {"value": HOLDER, "quote": f"Holder {HOLDER}", "page": 1},
}
LEDGER_EXPECTED = {ACCOUNT_KEY: OLD_ID, "holder": HOLDER}


async def a_taught_type(make: Make) -> Calls:
    """The ledger's type with a read a person corrected, a sample of what its file should read, a finished test
    run and a finished try: the type, its examples, its prompt, the run and the try fetched, and a sample added, a run
    and a try started by each reader."""
    s, _ = saying(make, LEDGER_SAID)

    async def a_file(c: httpx.AsyncClient, name: str) -> str:
        return await s.stored(LEDGER_PAGE.encode(), name=name)

    async def asks(c: httpx.AsyncClient) -> dict[str, httpx.Response]:
        sample = {"fileId": await a_file(c, "another.txt"), "expected": LEDGER_EXPECTED}
        out = {
            f"GET {TYPE}": await c.get(LEDGER_URL, headers=OPS),
            f"GET {TYPE}/examples": await c.get(f"{LEDGER_URL}/examples", headers=OPS),
            f"GET {TYPE}/versions/{{version}}/prompt": await c.get(f"{LEDGER_URL}/versions/1/prompt", headers=OPS),
            f"GET {TYPE}/test-runs/{{test_id}}": await c.get(f"{LEDGER_URL}/test-runs/{run}", headers=OPS),
            f"POST {TYPE}/samples": await c.post(f"{LEDGER_URL}/samples", json=sample, headers=OPS),
            f"POST {TYPE}/versions/{{version}}/test-runs": await c.post(
                f"{LEDGER_URL}/versions/1/test-runs", headers=OPS
            ),
            f"POST {TYPE}/tries": await c.post(f"{LEDGER_URL}/tries", json=trial, headers=OPS),
            f"GET {TYPE}/tries/{{try_id}}": await c.get(f"{LEDGER_URL}/tries/{tried}", headers=OPS),
        }
        await s.types.drain()
        await s.extractor.drain()
        return out

    async with s.client as c:
        data(await c.post(TYPES, json=LEDGER, headers=OPS), 201)
        fid = await a_file(c, "ledger.txt")
        read = data(await c.post(EXTRACTIONS, json={"fileId": fid, "documentTypeId": LEDGER["id"]}, headers=OPS))
        fixed = {"value": OLD_ID}
        data(await c.patch(f"{EXTRACTIONS}/{read['id']}/fields/{ACCOUNT_KEY}", json=fixed, headers=OPS))
        data(await c.post(f"{LEDGER_URL}/samples", json={"fileId": fid, "expected": LEDGER_EXPECTED}, headers=OPS), 201)
        run = str(data(await c.post(f"{LEDGER_URL}/versions/1/test-runs", headers=OPS), 202)["id"])
        await s.types.drain()
        trial = {"version": {"fields": LEDGER["fields"]}, "fileIds": [fid]}
        tried = str(data(await c.post(f"{LEDGER_URL}/tries", json=trial, headers=OPS), 202)["id"])
        await s.extractor.drain()
        return await by_each(s, c, asks)


# ── the sweep ──

Sample = Callable[[Make], Awaitable[Calls]]
# Each sample with the marked values its data holds where the table says a masked reader gets none.
SAMPLES: dict[str, tuple[Sample, frozenset[str]]] = {
    "a read of a saved type": (a_read, frozenset({OLD_ID})),
    "a split and a classification": (a_split_and_a_classification, frozenset(REAL)),
    "a packet that differs": (a_packet_that_differs, frozenset(str(p["ssn"]) for p in PRINTED.values() if p["ssn"])),
    "a drafted template": (a_drafted_template, frozenset({*ANCHORS, VALUE, PERSON})),
    "a taught type": (a_taught_type, frozenset({OLD_ID})),
}
# How the sweep calls each route of a marked model: the sample whose calls hold it.
SWEPT: dict[str, str] = {
    f"POST {EXTRACTIONS}": "a read of a saved type",
    f"GET {EXTRACTIONS}": "a read of a saved type",
    f"GET {READ}": "a read of a saved type",
    f"PATCH {READ}/fields/{{key}}": "a read of a saved type",
    f"POST {READ}/corrections": "a read of a saved type",
    f"POST {READ}/confirm": "a read of a saved type",
    f"POST {READ}/rows": "a read of a saved type",
    f"POST {READ}/rows/remove": "a read of a saved type",
    "POST /v1/documents/classifications": "a split and a classification",
    f"POST {SPLITS}": "a split and a classification",
    f"GET {SPLITS}": "a split and a classification",
    f"GET {SPLIT}": "a split and a classification",
    f"GET {SPLIT}/differences": "a packet that differs",
    f"PUT {SPLIT}/segments": "a split and a classification",
    f"POST {SPLIT}/segments/{{segment_id}}/read": "a split and a classification",
    f"POST {TYPES}": "a drafted template",
    f"POST {TYPE}/versions": "a drafted template",
    f"GET {TYPE}/versions/{{version}}": "a drafted template",
    f"POST {TYPE}/templates/suggest": "a drafted template",
    f"GET {TYPE}": "a taught type",
    f"GET {TYPE}/examples": "a taught type",
    f"GET {TYPE}/versions/{{version}}/prompt": "a taught type",
    f"POST {TYPE}/samples": "a taught type",
    f"GET {TYPE}/test-runs/{{test_id}}": "a taught type",
    f"POST {TYPE}/versions/{{version}}/test-runs": "a taught type",
    f"POST {TYPE}/tries": "a taught type",
    f"GET {TYPE}/tries/{{try_id}}": "a taught type",
}
# A route whose answer holds no value of a file at the moment it is called, so no reader finds a marked one there.
NOTHING_READ_YET: dict[str, str] = {
    f"POST {TYPE}/versions/{{version}}/test-runs": (
        "a run just started has read no sample; its results are answered by GET .../test-runs/{test_id}"
    ),
    f"POST {TYPE}/tries": "a try just started has read no file; its values are answered by GET .../tries/{try_id}",
}
# A route that refuses a person in a team that masks, and the status it answers them.
REFUSED: dict[str, int] = {f"POST {TYPE}/tries": 400}


def marked_routes(make: Make) -> dict[str, list[str]]:
    """Each route of the app whose declared answer is of models the product's table covers, with those models."""
    answers = table(make().app).answers
    models = {route: sorted({root(path) for path in held}) for route, held in answers.items()}
    return {route: found for route, found in sorted(models.items()) if found and set(found) <= covered()}


def test_every_route_that_answers_a_marked_model_has_a_call_in_the_sweep(make: Make) -> None:
    routes = marked_routes(make)
    assert routes, "the app has routes that answer a model the product's table marks"
    wrong = [
        f"no call: {route} answers {', '.join(models)}, and nothing here calls it as a masked reader"
        for route, models in routes.items()
        if route not in SWEPT
    ]
    wrong += [f"a call for a route the app no longer has: {route}" for route in sorted(SWEPT) if route not in routes]
    wrong += [
        f"a call in a sample that does not exist, {SWEPT[r]}: {r}" for r in sorted(SWEPT) if SWEPT[r] not in SAMPLES
    ]
    wrong += [
        f"named as read nothing yet, and no call is made of it: {r}" for r in sorted(NOTHING_READ_YET) if r not in SWEPT
    ]
    assert not wrong, (
        "each route that answers a model the product's table marks (masking.MARKS) is called by the sweep; give a "
        "new one a call in the sample that fits it (SWEPT):\n" + "\n".join(wrong)
    )


@pytest.mark.parametrize("sample", list(SAMPLES))
async def test_a_masked_reader_gets_no_marked_value_from_any_route_that_answers_a_marked_model(
    make: Make, sample: str
) -> None:
    calls, marks = SAMPLES[sample]
    expected = sorted(route for route, of_sample in SWEPT.items() if of_sample == sample)
    answers = await calls(make)
    assert sorted(answers) == expected, (
        f"{sample} calls each route the sweep gives it (SWEPT) and no other: {sorted(set(answers) ^ set(expected))}"
    )
    wrong: list[str] = []
    for route, by in sorted(answers.items()):
        allowed = {SHOWN: (200, 201, 202), MASKED: (REFUSED[route],) if route in REFUSED else (200, 201, 202)}
        refused = {who: f"{r.status_code} {r.text[:200]}" for who, r in by.items() if r.status_code not in allowed[who]}
        assert not refused, f"{route} answers each reader as expected {allowed}: {refused}"
        held = sorted(mark for mark in marks if mark in by[SHOWN].text)
        if not held and route not in NOTHING_READ_YET:
            wrong.append(f"{route}: the answer holds a marked value for {SHOWN}, or the call proves nothing: {held}")
        if held and route in NOTHING_READ_YET:
            wrong.append(f"{route}: named as read nothing yet, and its answer holds {held}")
        if shown := sorted(mark for mark in marks if mark in by[MASKED].text):
            wrong.append(f"{route} shows {MASKED} {shown}")
    assert not wrong, "\n".join(wrong)
