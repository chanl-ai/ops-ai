"""A document type's routes for a person who may not read a file its samples, test runs or examples came from, by
failure mode: a person refused a knowledge base's file (knowledge.view taken off their role) still read the sample
made from it on the type, what a test read from it, and the line and corrected value a correction of its read taught
in the examples; a suggestion drawn from a read by its id used that read's values the same way; the items such a person
is not shown must be counted, with the rest of the answer kept; a person who may read every file must lose nothing
and see none counted; an item whose file Files cannot find, or has not scanned clean, is hidden and counted the same
way, never shown; and a Files outage must answer an error, never hide or show items as if it had refused them."""

from __future__ import annotations

from typing import Any, NamedTuple

import httpx

from .conftest import OPS, Make, Service
from .test_extractions import Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_template_suggestions import INVOICES, Reader
from .test_templates import INVOICE_LABELS, INVOICE_TYPE, form
from .test_type_examples import TYPE, Model, correct, data, page

BILL = "/v1/document-types/bill"
INVOICE = "/v1/document-types/supplier_invoice"
# Reads of knowledge-base files, which a person without knowledge.view cannot open; the team's own file is 8.
KB = (7, 9)
OWN = 8


class Built(NamedTuple):
    run: str
    # What names an item made from a knowledge-base file: its invoice number, file name and file id.
    held: list[str]


def leaked(r: httpx.Response, held: list[str]) -> list[str]:
    return [v for v in held if v in r.text]


def counted(r: httpx.Response, key: str, *, in_data: bool = False) -> int | None:
    """What a 200 answer counts under `key`, in `data` or beside it. None for any other answer, so a refused route
    fails on its status and not on a missing key."""
    if r.status_code != 200:
        return None
    body: dict[str, Any] = r.json()
    holder: dict[str, Any] = body["data"] if in_data else body
    return holder.get(key)


async def knowledge_file(s: Service, body: bytes, name: str, mime: str = "text/plain") -> str:
    """A knowledge base's file in team_ops, scanned clean: Files shows it only to a person who may read knowledge."""
    kb = await s.files.client().write(
        s.tenant, "team_ops", body, name=name, mime=mime, purpose="knowledge_source", uploaded_by="kb"
    )
    await s.files.client(service="scanner", scopes=["files:decide"]).report_scan(
        s.tenant, kb.file.id, status="clean", engine="clamav"
    )
    return kb.file.id


async def build(s: Service, c: httpx.AsyncClient, kb: tuple[int, ...]) -> Built:
    """Type `bill` with, for each file, a sample, a read corrected into an example and a test over the samples. Every
    file reads to its own invoice number; the numbers in `kb` are knowledge-base files, the other is the team's own."""
    data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
    held: list[str] = []
    for n in (*kb, OWN):
        number = f"INV-{n:04d}"
        name = f"board-minutes-{n}.txt" if n in kb else f"bill-{n}.txt"
        if n in kb:
            fid = await knowledge_file(s, page(n), name)
            held += [number, name, fid]
        else:
            fid = await s.stored(page(n), name=name)
        sample = {"fileId": fid, "expected": {"invoice_no": number}}
        data(await c.post(f"{BILL}/samples", json=sample, headers=OPS), 201)
        asked = {"fileId": fid, "documentTypeId": "bill"}
        read = data(await c.post("/v1/documents/extractions", json=asked, headers=OPS))
        await correct(c, read["id"], "invoice_no", number)
    started = data(await c.post(f"{BILL}/versions/1/test-runs", headers=OPS), 202)
    await s.types.drain()
    done = data(await c.get(f"{BILL}/test-runs/{started['id']}", headers=OPS))
    listed = data(await c.get(BILL, headers=OPS))["samples"], data(await c.get(f"{BILL}/examples", headers=OPS))
    made = (len(listed[0]), len(listed[1]))
    assert (done["status"], len(done["result"]["samples"]), made) == ("done", len(kb) + 1, (len(kb) + 1,) * 2), done
    return Built(started["id"], held)


async def seen(c: httpx.AsyncClient, run: str) -> tuple[httpx.Response, httpx.Response, httpx.Response]:
    """The type, one of its test runs and its examples, as the caller sees them."""
    return (
        await c.get(BILL, headers=OPS),
        await c.get(f"{BILL}/test-runs/{run}", headers=OPS),
        await c.get(f"{BILL}/examples", headers=OPS),
    )


async def test_a_person_who_lost_a_samples_file_sees_none_of_the_sample_on_the_type(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, (7,))
        unticked_knowledge(s)
        shown = await c.get(BILL, headers=OPS)
    assert (shown.status_code, leaked(shown, built.held)) == (200, []), shown.text[:300]


async def test_a_person_who_lost_a_samples_file_sees_none_of_what_a_test_read_from_it(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, (7,))
        unticked_knowledge(s)
        shown = await c.get(f"{BILL}/test-runs/{built.run}", headers=OPS)
    assert (shown.status_code, leaked(shown, built.held)) == (200, []), shown.text[:300]


async def test_a_person_who_lost_the_file_of_a_correction_sees_none_of_its_line_or_value_in_the_examples(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, (7,))
        unticked_knowledge(s)
        shown = await c.get(f"{BILL}/examples", headers=OPS)
    assert (shown.status_code, leaked(shown, built.held)) == (200, []), shown.text[:300]


async def test_a_suggestion_drawn_from_a_read_of_a_file_the_caller_lost_shows_and_uses_none_of_it(make: Make) -> None:
    model = Reader()
    s = make(model, Floor())
    lost = INVOICES[1]
    async with s.client as c:
        data(await c.post("/v1/document-types", json=INVOICE_TYPE, headers=OPS), 201)
        own = await s.stored(form(INVOICES[0], INVOICE_LABELS), name="inv.pdf", mime="application/pdf")
        theirs = await knowledge_file(s, form(lost, INVOICE_LABELS), "kb-invoice.pdf", "application/pdf")
        ids: list[str] = []
        for fid, values in ((own, INVOICES[0]), (theirs, lost)):
            model.queue.append(values)
            asked = {"fileId": fid, "documentTypeId": "supplier_invoice"}
            ids.append(str(data(await c.post("/v1/documents/extractions", json=asked, headers=OPS))["id"]))
        unticked_knowledge(s)
        suggest = f"{INVOICE}/templates/suggest"
        alone = await c.post(suggest, json={"extractionIds": [ids[0]]}, headers=OPS)
        both = await c.post(suggest, json={"extractionIds": ids}, headers=OPS)
    # Refused, or answered without that read: either way none of its values and no check of it.
    used: list[Any] = both.json()["data"]["checks"] if both.status_code == 200 else []
    assert alone.status_code == 200, alone.text[:200]
    assert both.status_code in (200, 403, 404), both.text[:200]
    assert (leaked(both, [str(v) for v in lost.values()]), ids[1] in [ch["extractionId"] for ch in used]) == (
        [],
        False,
    ), both.text[:300]


async def test_each_sample_and_example_a_person_is_not_shown_is_counted_and_the_rest_stays(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        unticked_knowledge(s)
        on_type, on_run, on_examples = await seen(c, built.run)
    counts = (
        on_type.json()["data"].get("hiddenSamples"),
        on_run.json()["data"].get("hiddenSamples"),
        on_examples.json().get("hiddenExamples"),
    )
    kept = [f"INV-{OWN:04d}" in r.text for r in (on_type, on_run, on_examples)]
    statuses = [r.status_code for r in (on_type, on_run, on_examples)]
    assert (statuses, kept, counts) == ([200] * 3, [True] * 3, (2, 2, 2)), (built.held, counts)


async def test_a_person_who_can_read_every_file_loses_nothing_and_sees_none_counted(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        on_type, on_run, on_examples = await seen(c, built.run)
    numbers = [f"INV-{n:04d}" for n in (*KB, OWN)]
    counts = (
        on_type.json()["data"].get("hiddenSamples"),
        on_run.json()["data"].get("hiddenSamples"),
        on_examples.json().get("hiddenExamples"),
    )
    lost = [[v for v in numbers if v not in r.text] for r in (on_type, on_run, on_examples)]
    assert (lost, counts) == ([[], [], []], (0, 0, 0))


async def test_a_sample_whose_file_files_cannot_find_or_has_not_scanned_is_hidden_and_counted_never_shown(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        # The person may read both knowledge-base files, so a refusal of knowledge is not what hides them: Files no
        # longer finds the first and has not scanned the second. Both change only after the samples were attached,
        # which needs a clean file.
        s.files.files.pop(built.held[2])
        s.files.files[built.held[5]]["scan"] = {"status": "pending"}
        shown = await seen(c, built.run)
    counts = (
        counted(shown[0], "hiddenSamples", in_data=True),
        counted(shown[1], "hiddenSamples", in_data=True),
        counted(shown[2], "hiddenExamples"),
    )
    statuses = [r.status_code for r in shown]
    kept = [f"INV-{OWN:04d}" in r.text for r in shown]
    seen_held = [leaked(r, built.held) for r in shown]
    assert (statuses, kept, seen_held, counts) == ([200] * 3, [True] * 3, [[]] * 3, (2, 2, 2)), (
        [r.text[:200] for r in shown],
        counts,
    )


async def test_a_files_outage_makes_the_type_routes_answer_an_error_and_neither_hides_nor_shows_items(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        s.files.refuse = 503
        shown = await seen(c, built.run)
    numbers = [f"INV-{n:04d}" for n in (*KB, OWN)]
    items = [[v for v in numbers if v in r.text] for r in shown]
    errors = [r.status_code >= 500 for r in shown]
    assert (errors, items) == ([True] * 3, [[]] * 3), [(r.status_code, r.text[:200]) for r in shown]
