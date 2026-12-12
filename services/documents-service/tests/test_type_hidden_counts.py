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

from .conftest import OPS, Make, Service
from .test_extractions import Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_template_suggestions import INVOICES, Reader, read_invoice
from .test_templates import INVOICE_LABELS, INVOICE_TYPE, STATEMENT_LABELS, form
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


async def read_lost(
    s: Service, c: httpx.AsyncClient, model: Reader, values: dict[str, str], labels: list[tuple[str, str]]
) -> str:
    """A read of a knowledge-base file, which the person is later refused: its extraction id."""
    fid = await knowledge_file(s, form(values, labels), "board-pack.pdf", "application/pdf")
    model.queue.append(values)
    asked = {"fileId": fid, "documentTypeId": "supplier_invoice"}
    return str(data(await c.post("/v1/documents/extractions", json=asked, headers=OPS))["id"])


async def test_template_offers_leave_out_each_read_of_a_file_the_caller_lost_and_keep_the_rest_of_its_group(
    make: Make,
) -> None:
    model = Reader()
    s = make(model, Floor())
    async with s.client as c:
        data(await c.post("/v1/document-types", json={**INVOICE_TYPE, "offerAt": 3}, headers=OPS), 201)
        own = [await read_invoice(s, c, model, v) for v in INVOICES[:3]]
        # One layout holds the three reads of the team's own files and, newest, one read of a file the person lost;
        # the other layout is read only from files they lost.
        lost = [await read_lost(s, c, model, INVOICES[4], INVOICE_LABELS)]
        lost += [await read_lost(s, c, model, v, STATEMENT_LABELS) for v in INVOICES[3:6]]
        unticked_knowledge(s)
        offers = await c.get(f"{INVOICE}/template-offers", headers=OPS)
    listed = [(o["count"], sorted(o["extractionIds"])) for o in data(offers)] if offers.status_code == 200 else None
    # The group keeps its three readable reads and the count of them; the group of lost reads is not offered.
    assert (offers.status_code, leaked(offers, lost), listed) == (200, [], [(3, sorted(own))]), offers.text[:300]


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
        # Files no longer finds the file: it is not refused to the person, and its id is why the run failed.
        s.files.files.pop(fid)
        gone = await c.get(url, headers=OPS)

    def view(r: httpx.Response) -> tuple[int, bool, bool]:
        """The status, whether the reply has an `error` and whether the file's id shows anywhere in it."""
        body: dict[str, Any] = r.json()["data"] if r.status_code == 200 else {}
        return r.status_code, "error" in body, fid in r.text

    assert reader["status"] == "failed", reader
    # A person who may read the file sees the error; one who lost it sees none, with the sample there or removed;
    # once Files cannot find the file, the error is shown again.
    assert [view(r) for r in (refused, removed, gone)] == [(200, False, False), (200, False, False), (200, True, True)]
    assert fid in str(reader.get("error")), reader


async def test_a_files_timeout_makes_the_type_routes_answer_an_error_and_neither_hides_nor_shows_items(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        s.types.files.client = timing_out()
        shown = [*await seen(c, built.run), await c.get(f"{BILL}/template-offers", headers=OPS)]
    numbers = [f"INV-{n:04d}" for n in (*KB, OWN)]
    items = [[v for v in numbers if v in r.text] for r in shown]
    errors = [r.status_code >= 500 for r in shown]
    assert (errors, items) == ([True] * 4, [[]] * 4), [(r.status_code, r.text[:200]) for r in shown]
