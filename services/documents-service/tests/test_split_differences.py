"""What the page of a file holding several documents reads, by failure mode: a file's splits not found from the file, or
an older one shown first; a split of an earlier version still taken for the file's own, and changed against pages it
never saw; one value written two ways reported as a difference; two values that differ missed, or shown without their
page; a masked value printed where values are compared."""

from __future__ import annotations

from typing import Any

import httpx

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extractions import Floor
from .test_masked_reads import Masking
from .test_splits import INITIAL, KINDS, PDF, Edge, all_read, code, move, pdf, settled, start, teach

BODY = pdf(*["Bank statement"] * 4, *["Pay stub"] * 2, "W-2")
FIELDS = [
    {"key": "employer", "label": "Employer", "type": "text"},
    {"key": "income", "label": "Monthly income", "type": "money"},
    {"key": "started", "label": "Start date", "type": "date"},
    {"key": "ssn", "label": "Social security number", "type": "text"},
    {"key": "note", "label": "Note", "type": "text"},
]
# What each document prints, by its first page. Income and the start date are one value written differently; the note is
# on one document only.
PRINTED: dict[int, dict[str, str | None]] = {
    1: {"employer": "Brightwater Dental Group", "income": "$6,400.00", "started": "2021-03-04", "ssn": "219-09-9999"},
    5: {"employer": "Brightwater Dental LLC", "income": "6400", "started": "March 4, 2021", "ssn": "219-09-9998"},
    7: {"employer": "BRIGHTWATER  dental llc", "income": None, "started": None, "ssn": None, "note": "Copy C"},
}


class Several(Edge):
    """The split as `Edge` answers it; each document's read answers every field asked for, from `PRINTED`."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> Any:
        found = await super().structured(system, user, schema, **kw)
        if "segments" in schema["properties"]:
            return found
        page = next(iter(found.values()))["page"]
        said = PRINTED[page]
        return {
            key: {"value": said.get(key), "quote": said.get(key), "page": page if said.get(key) else None}
            for key in schema["properties"]
        }


async def several_read(s: Service, c: httpx.AsyncClient) -> dict[str, Any]:
    """The packet split, with each of its documents read."""
    fid = await s.stored(BODY, name="packet.pdf", mime=PDF)
    for kind in KINDS:
        body = {"id": kind, "name": kind, "fields": FIELDS}
        data(await c.post("/v1/document-types", json=body, headers=OPS), 201)
    return await settled(c, await start(c, fid), all_read)


async def test_a_file_names_its_splits_and_one_of_an_earlier_version_can_no_longer_be_changed(make: Make) -> None:
    s = make(Edge(BODY, INITIAL), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(BODY, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        done = await settled(c, sid, all_read)
        only = data(await c.get("/v1/documents/splits", params={"fileId": fid}, headers=OPS))
        # Files keeps one id for every version of a file; the digest is what a new version changes.
        s.files.files[fid]["digest"] = "0" * 64
        old = data(await c.get(f"/v1/documents/splits/{sid}", headers=OPS))
        moved = await move(c, sid, done["revision"], INITIAL)
        again = await c.post(f"/v1/documents/splits/{sid}/segments/{done['segments'][0]['id']}/read", headers=OPS)
        newer = await start(c, fid)
        both = data(await c.get("/v1/documents/splits", params={"fileId": fid}, headers=OPS))
    assert only["data"] == [done], only
    assert (done["current"], old["current"]) == (True, False), old
    assert [(r.status_code, code(r)) for r in (moved, again)] == [(409, "conflict")] * 2, (moved.text, again.text)
    assert [(r["id"], r["current"]) for r in both["data"]] == [(newer, True), (sid, False)], both


async def test_values_that_differ_between_documents_are_named_with_their_page_and_the_same_value_is_not(
    make: Make,
) -> None:
    s = make(Several(BODY, INITIAL), Floor(0.8), Prices())
    async with s.client as c:
        done = await several_read(s, c)
        url = f"/v1/documents/splits/{done['id']}/differences"
        shown = data(await c.get(url, headers=OPS))
        s.extractor.masking = Masking(True)
        masked = data(await c.get(url, headers=OPS))
    ids = [seg["id"] for seg in done["segments"]]
    assert shown["documentsRead"] == 3, shown
    assert [(d["field"], d["label"], d["masked"]) for d in shown["differences"]] == [
        ("employer", "Employer", False),
        ("ssn", "Social security number", False),
    ], shown
    assert shown["differences"][0]["values"] == [
        {"segmentId": ids[0], "typeId": "bank_statement", "page": 1, "value": "Brightwater Dental Group"},
        {"segmentId": ids[1], "typeId": "pay_stub", "page": 5, "value": "Brightwater Dental LLC"},
        {"segmentId": ids[2], "typeId": "wage_form", "page": 7, "value": "BRIGHTWATER  dental llc"},
    ], shown
    hidden = masked["differences"][1]
    assert (hidden["field"], hidden["masked"]) == ("ssn", True), masked
    assert [(v["page"], v["value"]) for v in hidden["values"]] == [(1, None), (5, None)], masked
