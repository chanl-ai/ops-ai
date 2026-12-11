"""What a document type's routes still tell a person who may not read some of the files behind it, beyond the items
themselves (test_type_file_access.py), by failure mode: a test run's accuracy figures counted the samples the person
is not shown, so the figures did not add up to the rows they see; the template offers took no account of a read of
a file the person lost, listing it or refusing the whole route; a failed run's error that names a file the person lost
was dropped only while the sample still named that file; and a Files timeout, which is not a refusal, must answer an
error as an outage does, never hide or show items."""

from __future__ import annotations

from typing import Any

import httpx

from ops_files_client import FilesClient
from ops_identity import ServiceClient, dev_service_signer

from .conftest import OPS, Make
from .test_extractions import Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_template_suggestions import INVOICES, Reader, read_invoice
from .test_templates import INVOICE_TYPE, STATEMENT_LABELS, form
from .test_type_examples import TYPE, Model, data, page
from .test_type_file_access import BILL, INVOICE, KB, OWN, build, knowledge_file, leaked, seen

Figures = tuple[dict[str, tuple[int, int]], float | None]


class Scored(Model):
    """Reads each file's invoice number with its prefix left on the first time (a miss against the sample, which a
    person then corrects) and, when a file is read again in a test run, right for the file `right` names alone."""

    def __init__(self, right: str) -> None:
        super().__init__()
        self.right = right
        self.read: set[str] = set()

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        answer = await super().structured(system, user, schema, **kwargs)
        number = next(w for w in user.split("Document:")[1].split() if w.startswith("INV-"))
        if number == self.right and number in self.read and "invoice_no" in answer:
            answer["invoice_no"] = {"value": number, "quote": f"Invoice no {number}", "page": 1}
        self.read.add(number)
        return answer


def claimed(result: dict[str, Any]) -> Figures:
    """The figures a test result states: each field's matches and misses (a field nothing was compared for left out),
    and the accuracy over all."""
    fields: dict[str, Any] = result.get("fields") or {}
    per = {k: (f["matches"], f["misses"]) for k, f in fields.items() if f["matches"] + f["misses"]}
    return per, result.get("accuracy")


def shown_in(rows: list[dict[str, Any]]) -> Figures:
    """The figures the rows of a test result add up to."""
    compared: dict[str, list[bool]] = {}
    for row in rows:
        for key, cells in row["fields"].items():
            compared.setdefault(key, []).extend(bool(c["match"]) for c in cells)
    per = {k: (sum(v), len(v) - sum(v)) for k, v in compared.items()}
    total = sum(len(v) for v in compared.values())
    return per, round(sum(sum(v) for v in compared.values()) / total, 4) if total else None


def timing_out() -> FilesClient:
    """files-service, which no longer answers: every call times out in transport, as the service client reports it."""

    async def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("files-service did not answer", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(slow), base_url="http://files")
    return FilesClient(ServiceClient(http, dev_service_signer(), "documents", "files", ["files:view"]))


async def test_a_person_who_lost_some_samples_files_gets_a_test_runs_figures_from_the_samples_they_can_read(
    make: Make,
) -> None:
    s = make(Scored(right=f"INV-{OWN:04d}"), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        url = f"{BILL}/test-runs/{built.run}"
        everyone = data(await c.get(url, headers=OPS))["result"]
        unticked_knowledge(s)
        shown = await c.get(url, headers=OPS)
    # The team's own file reads right in the run and the two knowledge-base files read wrong, so the figures of the
    # one sample the person is left with differ from the figures of all three.
    assert claimed(everyone) == ({"invoice_no": (1, 2)}, 0.3333), everyone
    assert shown.status_code == 200, shown.text[:300]
    result: dict[str, Any] = shown.json()["data"]["result"]
    # The figures of the rows shown, or none: the figures of all three samples say how the hidden two read.
    assert claimed(result) in [({}, None), shown_in(result["samples"])], (claimed(result), result["samples"])


async def test_template_offers_leave_out_reads_of_files_the_caller_lost_and_answer_with_the_rest(make: Make) -> None:
    model = Reader()
    s = make(model, Floor())
    async with s.client as c:
        data(await c.post("/v1/document-types", json={**INVOICE_TYPE, "offerAt": 3}, headers=OPS), 201)
        own = [await read_invoice(s, c, model, v) for v in INVOICES[:3]]
        lost: list[str] = []
        for values in INVOICES[3:6]:
            fid = await knowledge_file(s, form(values, STATEMENT_LABELS), "board-statement.pdf", "application/pdf")
            model.queue.append(values)
            asked = {"fileId": fid, "documentTypeId": "supplier_invoice"}
            lost.append(str(data(await c.post("/v1/documents/extractions", json=asked, headers=OPS))["id"]))
        unticked_knowledge(s)
        offers = await c.get(f"{INVOICE}/template-offers", headers=OPS)
    listed = [sorted(o["extractionIds"]) for o in data(offers)] if offers.status_code == 200 else None
    # One layout is read from files the person may read, the other from files they lost.
    assert (offers.status_code, leaked(offers, lost), listed) == (200, [], [sorted(own)]), offers.text[:300]


async def test_a_failed_runs_error_naming_a_file_the_caller_lost_stays_out_of_the_run_after_the_sample_is_removed(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        fid = await knowledge_file(s, page(7), "board-minutes-7.txt")
        sample = data(
            await c.post(f"{BILL}/samples", json={"fileId": fid, "expected": {"invoice_no": "INV-0007"}}, headers=OPS),
            201,
        )
        # Attached while clean; the run fails on it when Files has not scanned it, and the error names the file.
        s.files.files[fid]["scan"] = {"status": "pending"}
        started = data(await c.post(f"{BILL}/versions/1/test-runs", headers=OPS), 202)
        await s.types.drain()
        url = f"{BILL}/test-runs/{started['id']}"
        reader = data(await c.get(url, headers=OPS))
        unticked_knowledge(s)
        refused = await c.get(url, headers=OPS)
        data(await c.delete(f"{BILL}/samples/{sample['id']}", headers=OPS), 204)
        removed = await c.get(url, headers=OPS)
    named = (
        reader["status"] == "failed" and fid in str(reader.get("error")),
        refused.status_code == 200 and fid in refused.text,
        removed.status_code == 200 and fid in removed.text,
    )
    # A person who may read the file sees the error; one who lost it sees none, with the sample there or removed.
    assert named == (True, False, False), (named, refused.text[:200], removed.text[:200])


async def test_a_files_timeout_makes_the_type_routes_answer_an_error_and_neither_hides_nor_shows_items(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        s.types.files.client = timing_out()
        shown = await seen(c, built.run)
    numbers = [f"INV-{n:04d}" for n in (*KB, OWN)]
    items = [[v for v in numbers if v in r.text] for r in shown]
    errors = [r.status_code >= 500 for r in shown]
    assert (errors, items) == ([True] * 3, [[]] * 3), [(r.status_code, r.text[:200]) for r in shown]
