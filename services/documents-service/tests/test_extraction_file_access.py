"""An extraction's routes for a person who may not read its file, by failure mode: documents.view and documents.edit
open the extraction routes, so a person refused the file (a knowledge base's, with knowledge.view taken off their
role) read its fields by the extraction's id, corrected a field or confirmed, added or removed a row (each answer
returns the whole extraction), or replayed a detected read by its Idempotency-Key after losing the file."""

from __future__ import annotations

from typing import Annotated

import httpx
import pytest
from fastapi import Header, Request

from ops_access import BUILTIN_GRIDS, encode_grid
from ops_identity import Principal, current_caller, current_principal
from ops_store import isolation

from .conftest import OPS, Make, Service, sign_in
from .test_classify import Models as ClassifyModels
from .test_document_types import TYPE, Prices, data
from .test_extractions import NOTICE, Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_structured_extraction import INVOICE, INVOICE_MD, INVOICE_PAGES, INVOICE_READ, read, typed
from .test_vision_reader import Models, service

# Values the invoice's read holds; an answer to a person refused the file must carry none of them.
HELD = ["INV-77", "Bolts"]
INVOICE_TEXT = "\n".join(INVOICE_PAGES[0] + INVOICE_PAGES[1]).encode()


async def knowledge_file(s: Service, body: bytes, name: str) -> str:
    """A knowledge base's file in team_ops, scanned clean: Files shows it only to a person who may read knowledge."""
    kb = await s.files.client().write(
        s.tenant, "team_ops", body, name=name, mime="text/plain", purpose="knowledge_source", uploaded_by="kb"
    )
    await s.files.client(service="scanner", scopes=["files:decide"]).report_scan(
        s.tenant, kb.file.id, status="clean", engine="clamav"
    )
    return kb.file.id


def as_lena(svc: Service, *, knowledge: bool) -> None:
    """The same person (so the same actor, which an Idempotency-Key is bound to) with knowledge.view on their role, or
    after an admin took it off."""
    grid = [g for g in BUILTIN_GRIDS["builder"] if knowledge or (g[0], g[1]) != ("knowledge", "view")]

    async def person(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        p = Principal(
            kind="person", sub="usr_lena", email="lena@harborpine.example", name="lena", tenant_id=svc.tenant,
            team_id="team_ops", team_ids=["team_ops"], roles={"team_ops": "builder"}, scopes=[],
            auth_method="session", security_team="team_security",
            access={"team_ops": ["builder"]}, grids={"builder": encode_grid(grid)},
        )  # fmt: skip
        isolation.enter_caller(p, dev=False)
        return p

    svc.app.dependency_overrides[current_caller] = person
    svc.app.dependency_overrides[current_principal] = person


def leaked(r: httpx.Response) -> list[str]:
    return [v for v in HELD if v in r.text]


async def invoice_read(c: httpx.AsyncClient, s: Service) -> tuple[str, int]:
    """The extraction id and revision of the invoice's read, made while the person may still read the file."""
    fid = await knowledge_file(s, INVOICE_TEXT, "invoice.txt")
    done = await read(c, fid, documentTypeId=await typed(c, INVOICE))
    return done["id"], done["revision"]


async def test_a_person_who_cannot_read_the_file_reads_none_of_its_fields_by_extraction_id(make: Make) -> None:
    s = service(make, Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ))
    async with s.client as c:
        eid, _ = await invoice_read(c, s)
        base = f"/v1/documents/extractions/{eid}"
        mine = await c.get(base, headers=OPS)
        unticked_knowledge(s)
        theirs = await c.get(base, headers=OPS)
    assert (mine.status_code, mine.json()["data"]["fields"]["invoice"]["value"]) == (200, "INV-77"), mine.text[:200]
    assert (theirs.status_code in (403, 404), leaked(theirs)) == (True, []), theirs.text[:200]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "/fields/line_items", {"path": "line_items[0].amount", "value": "5.50"}),
        ("POST", "/confirm", {"paths": ["invoice"]}),
        ("POST", "/rows", {"list": "line_items", "index": 4, "cells": {"description": "Fee", "amount": "-1.00"}}),
        ("POST", "/rows/remove", {"list": "line_items", "index": 1}),
    ],
    ids=["correct-field", "confirm", "add-row", "remove-row"],
)
async def test_a_person_who_cannot_read_the_file_changes_and_reads_nothing_of_it_through_a_correction(
    make: Make, method: str, path: str, body: dict[str, object]
) -> None:
    s = service(make, Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ))
    async with s.client as c:
        eid, rev = await invoice_read(c, s)
        base = f"/v1/documents/extractions/{eid}"
        unticked_knowledge(s)
        refused = await c.request(method, base + path, json={**body, "revision": rev}, headers=OPS)
        sign_in(s.app, s.tenant, "builder")
        after = (await c.get(base, headers=OPS)).json()["data"]
    assert (refused.status_code in (403, 404), leaked(refused)) == (True, []), refused.text[:200]
    assert (after["revision"], after["corrections"]) == (rev, []), after


async def test_a_person_who_lost_the_file_replays_none_of_its_detected_read_with_the_same_key(make: Make) -> None:
    s = make(ClassifyModels("invoice_notice", 0.95), Floor(0.8), Prices())
    asked = {"fileId": await knowledge_file(s, NOTICE, "notice.txt"), "detect": True}
    key = {"Idempotency-Key": "run_1:read:0"}
    async with s.client as c:
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        as_lena(s, knowledge=True)
        first = data(await c.post("/v1/documents/extractions", json=asked, headers={**OPS, **key}))
        as_lena(s, knowledge=False)
        again = await c.post("/v1/documents/extractions", json=asked, headers={**OPS, **key})
    assert first["fields"]["invoice"]["value"] == "INV-2207", first
    assert (again.status_code in (403, 404), "INV-2207" in again.text) == (True, False), again.text[:200]
