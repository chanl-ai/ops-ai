"""Splitting a packet into its documents (/v1/documents/splits), by failure mode: a reviewer's save over a newer one
overwriting it (F1); a partition that loses or doubles a page being saved (F2); a packet split into other pages or kinds
than it holds, or a segment read with another kind's fields (F3); a page that fits no kind being read for fields (F4);
a move that re-reads every document, or that blanks the old reading while the new one runs (F5); a person without
documents.edit moving pages (F6); an oversize packet spending model calls instead of being refused (F7).

The model is the only fake: it answers a split from a scripted partition and a segment's read from the segment's own
kind. The two are told apart by the schema asked for, as test_classify tells a classification from a read. Every
partition goes through the real routes, store and extractor on the test database."""

from __future__ import annotations

import asyncio
import io
import re
import time
from collections.abc import Callable
from typing import Any

import httpx
import pdfplumber
import pytest
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_access.catalogue import encode_grid
from ops_documents.picture_reading import PictureReading

from .conftest import OPS, Make
from .test_document_types import Prices, data
from .test_extractions import Floor
from .test_loan_packet import packet
from .test_picture_reading import DIAGRAM, Policy, Seeing, read_all
from .test_picture_reading import pdf as drawn_pdf
from .test_structured_extraction import as_checker, code
from .test_vision_reader import need

Partition = list[tuple[str | None, list[int]]]

PDF = "application/pdf"
KINDS = ("bank_statement", "pay_stub", "wage_form")
# Pages 1-4 are a bank statement, 5-6 a pay stub and 7 a W-2: page 5 is the pay stub's first page.
INITIAL: Partition = [("bank_statement", [1, 2, 3, 4]), ("pay_stub", [5, 6]), ("wage_form", [7])]
# Page 12 is the pay stub's last page, with a two-page W-2 after it, so a refusal that names page 12 is the only way
# to tell the missing or repeated page from a wrong page count.
LONG: Partition = [
    ("bank_statement", [1, 2, 3, 4, 5, 6]),
    ("pay_stub", [7, 8, 9, 10, 11, 12]),
    ("wage_form", [13, 14]),
]


def pdf(*labels: str) -> bytes:
    """One page per label. Each page starts with the fax line the loan packet prints, which holds the page's number, so
    a page's text names the page and the first line is a quote that grounds on that page and no other."""
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=LETTER, invariant=1)
    for n, label in enumerate(labels, start=1):
        canvas.drawString(54, 750, packet.FAX_HEADER.format(page=n))
        canvas.drawString(54, 700, label)
        canvas.showPage()
    canvas.save()
    return buf.getvalue()


def first_lines(body: bytes) -> dict[int, str]:
    with pdfplumber.open(io.BytesIO(body)) as doc:
        return {n: (p.extract_text() or "").splitlines()[0] for n, p in enumerate(doc.pages, start=1)}


class Edge:
    """The model at the edge. A split is answered with `partition`, each segment quoting its first page's first line.
    A segment read is answered for the kind whose field it was asked for, citing the first page it was shown; `reads`
    records each as (kind, the pages whose text was in the prompt). `hold` parks reads until set."""

    def __init__(self, body: bytes, partition: Partition) -> None:
        self.quotes = first_lines(body)
        self.partition = partition
        self.splits = 0
        self.shown = ""
        self.reads: list[tuple[str, tuple[int, ...]]] = []
        self.hold = asyncio.Event()
        self.hold.set()

    async def structured(
        self,
        system: str,
        user: str,
        schema: dict[str, Any],
        *,
        run: str,
        step: str,
        tenant: str,
        usage: Any = None,
        images: Any = (),
    ) -> Any:
        properties = schema["properties"]
        if "segments" in properties:
            self.splits += 1
            self.shown = user
            return {
                "segments": [
                    {"typeId": kind or "unknown", "pages": pages, "quote": self.quotes[pages[0]]}
                    for kind, pages in self.partition
                ]
            }
        key = next(iter(properties))
        seen = tuple(int(n) for n in re.findall(r"PAGE (\d{3})", user))
        page = seen[0] if seen else 1
        self.reads.append((key.removesuffix("_ref"), seen))
        await self.hold.wait()
        return {key: {"value": f"PAGE {page:03d}", "quote": self.quotes[page], "page": page}}


def kind(type_id: str) -> dict[str, Any]:
    """A team document type with one text field, named for the type so a read shows which type's fields it used."""
    return {
        "id": type_id,
        "name": type_id.replace("_", " ").title(),
        "fields": [{"key": f"{type_id}_ref", "type": "text"}],
    }


async def teach(c: httpx.AsyncClient, *type_ids: str) -> None:
    for type_id in type_ids:
        data(await c.post("/v1/document-types", json=kind(type_id), headers=OPS), 201)


async def start(c: httpx.AsyncClient, file_id: str) -> str:
    return str(data(await c.post("/v1/documents/splits", json={"fileId": file_id}, headers=OPS), 202)["id"])


async def settled(
    c: httpx.AsyncClient, split_id: str, until: Callable[[dict[str, Any]], bool], within: float = 20.0
) -> dict[str, Any]:
    """The split as it reads once `until` holds of it (the runner works in the background after the 202), or as it
    reads when `within` seconds pass, so the caller's assertion shows what was there."""
    end = time.monotonic() + within
    while True:
        body: dict[str, Any] = data(await c.get(f"/v1/documents/splits/{split_id}", headers=OPS))
        if until(body) or time.monotonic() > end:
            return body
        await asyncio.sleep(0.05)


def all_read(body: dict[str, Any]) -> bool:
    typed = [s for s in body["segments"] if s["typeId"]]
    return body["status"] == "done" and bool(typed) and all(s["extractionId"] for s in typed)


def layout(body: dict[str, Any]) -> Partition:
    return [(s["typeId"], s["pages"]) for s in sorted(body["segments"], key=lambda s: s["pages"][0])]


def by_kind(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["typeId"]: s for s in body["segments"] if s["typeId"]}


async def move(
    c: httpx.AsyncClient, split_id: str, revision: int, partition: Partition, headers: dict[str, str] = OPS
) -> httpx.Response:
    segments = [{"typeId": kind, "pages": pages} for kind, pages in partition]
    return await c.put(
        f"/v1/documents/splits/{split_id}/segments", json={"revision": revision, "segments": segments}, headers=headers
    )


async def test_a_save_based_on_an_older_revision_is_refused_and_changes_nothing(make: Make) -> None:
    body = pdf(*["Bank statement"] * 4, *["Pay stub"] * 2, "W-2")
    edge = Edge(body, INITIAL)
    s = make(edge, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        first = await settled(c, sid, all_read)
        # Page 5 leaves the pay stub for the bank statement, so no page sits in two segments.
        first_mover = await move(
            c, sid, first["revision"], [("bank_statement", [1, 2, 3, 4, 5]), ("pay_stub", [6]), INITIAL[2]]
        )
        kept = await settled(c, sid, all_read)
        # The second reviewer opened the same revision the first did. Their partition is whole, so the revision is
        # the only thing wrong with it.
        elsewhere: Partition = [("bank_statement", [1, 2, 3]), ("pay_stub", [4, 5, 6]), INITIAL[2]]
        second_mover = await move(c, sid, first["revision"], elsewhere)
        after = await settled(c, sid, all_read)
    assert first_mover.status_code == 200, first_mover.text
    assert kept["revision"] != first["revision"], "the first save left the revision where it was"
    assert second_mover.status_code == 409, second_mover.text
    assert (layout(after), after["revision"]) == (layout(kept), kept["revision"]), after


@pytest.mark.parametrize(("before", "policy", "calls"), [(False, True, 1), (True, True, 1), (False, False, 0)])
async def test_a_page_with_no_text_is_described_before_the_split_is_decided(
    make: Make, before: bool, policy: bool, calls: int
) -> None:
    """A page of pictures is described for the split, or taken from the knowledge read that already described it; a
    team that sends no page pictures still gets its split."""
    need("tesseract")
    edge = Edge(pdf("Claims", "Diagram"), [("bank_statement", [1]), ("pay_stub", [2])])
    edge.quotes[2] = DIAGRAM
    model = Seeing()
    s = make(edge, Floor(0.8), Prices(), pictures=PictureReading(model, Policy(policy)))
    async with s.client as c:
        fid = await s.stored(drawn_pdf("text", "picture"), name="packet.pdf", mime=PDF)
        await teach(c, "bank_statement", "pay_stub")
        if before:
            await read_all(s, c, fid, ocr="auto")
        body = await settled(c, await start(c, fid), lambda b: b["status"] in ("done", "failed"))
    assert (body["status"], len(model.calls)) == ("done", calls), body
    assert (DIAGRAM in edge.shown, "(no text on this page)" in edge.shown) == (policy, not policy), edge.shown
    assert by_kind(body)["pay_stub"]["confidence"] == ("high" if policy else "low"), body["segments"]


async def test_a_partition_that_leaves_out_or_repeats_a_page_is_refused_naming_it(make: Make) -> None:
    body = pdf(*["Bank statement"] * 6, *["Pay stub"] * 6, *["W-2"] * 2)
    s = make(Edge(body, LONG), Floor(0.8), Prices())
    leaves_out: Partition = [LONG[0], ("pay_stub", [7, 8, 9, 10, 11]), LONG[2]]
    repeats: Partition = [LONG[0], LONG[1], ("wage_form", [12, 13, 14])]
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        first = await settled(c, sid, all_read)
        refused = [await move(c, sid, first["revision"], bad) for bad in (leaves_out, repeats)]
        after = await settled(c, sid, all_read)
    assert [r.status_code for r in refused] == [422, 422], [r.text for r in refused]
    assert all("12" in r.json()["error"]["message"] for r in refused), [r.text for r in refused]
    assert (layout(after), after["revision"]) == (LONG, first["revision"]), after


async def test_the_loan_packet_splits_to_its_ground_truth_and_each_document_is_read_with_its_own_type(
    make: Make,
) -> None:
    built = packet.build(small=True)
    # A team type id is three or more characters, so the packet's two-character "w2" is the team's "w2_form".
    team = {"w2": "w2_form"}
    truth: Partition = [
        (team.get(d["type"], d["type"]), list(range(d["pages"][0], d["pages"][1] + 1)))
        for d in built.truth["documents"]
    ]
    s = make(Edge(built.pdf, truth), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(built.pdf, name="loan-packet.pdf", mime=PDF)
        await teach(c, *sorted({kind for kind, _ in truth if kind}))
        sid = await start(c, fid)
        done = await settled(c, sid, all_read)
        read = {
            seg["id"]: data(await c.get(f"/v1/documents/extractions/{seg['extractionId']}", headers=OPS))
            for seg in done["segments"]
            if seg["extractionId"]
        }
    assert layout(done) == truth, done
    # Every quote is the first line of its own first page, so no segment is in doubt and none waits for a person.
    doubtful = [seg["pages"] for seg in done["segments"] if seg["confidence"] == "low"]
    assert doubtful == [], f"documents left for a person though their quotes are on their pages: {doubtful}"
    assert len(read) == len(truth), "a document was not read"
    wrong = [
        (seg["typeId"], seg["pages"], read[seg["id"]]["documentType"]["id"])
        for seg in done["segments"]
        if read[seg["id"]]["documentType"]["id"] != seg["typeId"]
    ]
    assert wrong == [], f"a document was read with another type's fields: {wrong}"


async def test_a_page_that_fits_no_type_waits_for_review_and_is_not_read_for_fields(make: Make) -> None:
    body = pdf("Bank statement", "Bank statement", "Grocery list: eggs, rice, tea")
    edge = Edge(body, [("bank_statement", [1, 2]), (None, [3])])
    s = make(edge, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        done = await settled(c, sid, all_read)
    [stray] = [seg for seg in done["segments"] if seg["typeId"] is None]
    assert stray["pages"] == [3], done
    assert (stray["readState"], stray["extractionId"]) == ("review", None), stray
    assert [pages for _, pages in edge.reads if 3 in pages] == [], f"page 3 was read for fields: {edge.reads}"


async def test_moving_a_page_reads_again_only_the_two_documents_it_changes_and_keeps_the_old_reads_until_then(
    make: Make,
) -> None:
    body = pdf(*["Bank statement"] * 4, *["Pay stub"] * 2, "W-2")
    edge = Edge(body, INITIAL)
    s = make(edge, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        first = await settled(c, sid, all_read)
        reads_before, old = len(edge.reads), by_kind(first)
        edge.hold.clear()
        try:
            # Page 5 leaves the pay stub for the bank statement.
            try:
                moved = await asyncio.wait_for(
                    move(
                        c, sid, first["revision"], [("bank_statement", [1, 2, 3, 4, 5]), ("pay_stub", [6]), INITIAL[2]]
                    ),
                    timeout=15,
                )
            except TimeoutError:
                pytest.fail("the move waited for the new reads instead of returning while they ran")
            await settled(c, sid, lambda _: len(edge.reads) > reads_before, within=10.0)
            during = await settled(c, sid, lambda _: True)
        finally:
            edge.hold.set()
        after = await settled(
            c,
            sid,
            lambda b: all_read(b) and all(by_kind(b)[k]["extractionId"] != old[k]["extractionId"] for k in KINDS[:2]),
        )
    assert moved.status_code == 200, moved.text
    now = by_kind(during)
    assert now["bank_statement"]["pages"] == [1, 2, 3, 4, 5], during
    assert {k: v["extractionId"] for k, v in now.items()} == {k: v["extractionId"] for k, v in old.items()}, (
        "the earlier reads were not kept while the new ones ran"
    )
    new = by_kind(after)
    assert new["bank_statement"]["extractionId"] not in (None, old["bank_statement"]["extractionId"]), after
    assert new["pay_stub"]["extractionId"] not in (None, old["pay_stub"]["extractionId"]), after
    assert new["wage_form"]["extractionId"] == old["wage_form"]["extractionId"], (
        "a document the move did not touch was read again"
    )


async def test_a_member_without_the_edit_cell_sees_the_segments_and_cannot_move_pages(make: Make) -> None:
    body = pdf(*["Bank statement"] * 4, *["Pay stub"] * 2, "W-2")
    s = make(Edge(body, INITIAL), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        first = await settled(c, sid, all_read)
        # From here the person signed in holds a role with documents.view and documents.run only.
        as_checker(
            s.app, s.tenant, "role_checker", encode_grid([("documents", "view", "all"), ("documents", "run", "all")])
        )
        seen = await settled(c, sid, lambda _: True)
        refused = await move(
            c, sid, first["revision"], [("bank_statement", [1, 2, 3, 4, 5]), ("pay_stub", [6]), INITIAL[2]]
        )
        after = await settled(c, sid, lambda _: True)
    assert layout(seen) == INITIAL, seen
    assert (refused.status_code, code(refused)) == (403, "role_required"), refused.text
    assert (layout(after), after["revision"]) == (INITIAL, first["revision"]), after


async def test_a_packet_past_the_page_cap_is_refused_with_a_reason_and_no_model_call(make: Make) -> None:
    body = pdf(*["Bank statement"] * 260)
    edge = Edge(body, [("bank_statement", list(range(1, 261)))])
    s = make(edge, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(body, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        asked = await c.post("/v1/documents/splits", json={"fileId": fid}, headers=OPS)
        # A refusal at the door, or a split that fails with the reason: either tells the person why.
        if asked.status_code == 202:
            failed = await settled(c, str(asked.json()["data"]["id"]), lambda b: b["status"] in ("done", "failed"))
            assert failed["status"] == "failed", failed
            reason = failed["error"]["message"]
        else:
            assert 400 <= asked.status_code < 500 and asked.status_code != 404, asked.text
            reason = asked.json()["error"]["message"]
    assert "page" in reason.lower(), reason
    assert edge.splits == 0, "an oversize packet was sent to the model"
