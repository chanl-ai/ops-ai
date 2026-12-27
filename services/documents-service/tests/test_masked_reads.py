"""What a team that sees personal data masked (the aiStepsMaskPersonalData policy) reads back from the extraction and
reading routes, by failure mode: the reading route serving page Markdown the Fields tab masks (the route does not mask
free text, so the Markdown is withheld with a reason); the Files panel's list serving every value, both readers' values,
the judge's pick, list cells and quotes in full, on any row and not only the first; a single extraction read, and every
answer a correction, a confirmation, a new row, a removed row or a new read gives, doing the same, with a correction's
original and corrected value shown as typed (a cell by the name of its column, a removed row by its columns); the
masking changing an id, a status, a revision or who corrected and when; a masked placeholder saved back as a value; a
policy that cannot be read showing real values; a service or an API key masked when it reads the same routes.

The reads are of a document type the team saved, whose field names say which value is personal data; what such a
person is answered of a read with no saved type is test_masked_answers.py's.

All of them go through the extraction and reading routes with models-service faked at its edge, as
test_vision_reader.py fakes it, and the team's policy faked as test_type_examples.py fakes it. The scan tests run the
real Tesseract: a machine without it skips them, and CI, which installs it, fails instead.

The withheld reason is served as `markdownWithheld` (a sentence) beside pages that carry no `markdown`."""

from __future__ import annotations

import json
from typing import Any, cast

import httpx

from ops_documents.extraction import PlatformMasking
from ops_identity import ServiceUnreachable, dev_service_signer
from ops_identity.testing import service_token

from .conftest import OPS, Make, Service
from .test_structured_extraction import leaf, read, row, typed
from .test_vision_reader import PDF, Allow, Models, need, scan_pdf, service


class Masking:
    """The team's aiStepsMaskPersonalData policy, on or off."""

    def __init__(self, on: bool) -> None:
        self.on = on

    async def masks(self, tenant: str, team: str) -> bool:
        return self.on


class Unreadable:
    """platform-service not answering the policy's read."""

    async def get(self, path: str) -> Any:
        raise ServiceUnreachable("platform-service did not answer")


# Three readers' values for one SSN field, a number each, and a list cell, as a return prints them. The account number
# is a lettered id: no pattern finds it, only the name of its field says it is personal data, so a correction (which
# names the field in a column of its own) shows it unless it is masked as the field it names.
SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER = "123-45-6789", "987-65-4321", "555-12-3456", "222-33-4444"
ACCOUNT, ACCOUNT_FIXED = "BUS-7781", "BUS-9902"
SSN_TYPED = "444-55-6666"
# Lettered ids a person types into the SSN column of a list: only the column's name says they are personal data.
CELL_FIXED, CELL_ADDED = "ITIN-QW42", "ITIN-ZX81"
REAL = [SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER, ACCOUNT, ACCOUNT_FIXED]
# What a new read of the same file holds: the account number is not yet corrected.
READ = [SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER, ACCOUNT]

RETURN = "\n".join(
    [
        f"Payer SSN {SSN_FIRST}",
        f"Spouse SSN {SSN_SECOND}",
        f"Co-payer SSN {SSN_JUDGE}",
        f"Owner A Osei {SSN_OWNER}",
        f"Account id {ACCOUNT}",
    ]
)
FIELDS: list[dict[str, Any]] = [
    {"key": "payer_ssn", "type": "text"},
    {
        "key": "owners",
        "type": "list",
        "fields": [{"key": "name", "type": "text"}, {"key": "ssn", "type": "text"}],
    },
    {"key": "account_number", "type": "text"},
]
# What identifies an answer and who changed it: a masking of values leaves every one of these as it is.
ENVELOPE = ("id", "fileId", "status", "revision", "outcome")
CHANGED = ("field", "action", "record", "correctedBy", "correctedAt")


def reading(ssn: str, line: str) -> dict[str, Any]:
    return {
        "payer_ssn": leaf(ssn, line),
        "owners": {"rows": [row(f"Owner A Osei {SSN_OWNER}", 1, name="A Osei", ssn=SSN_OWNER)]},
        "account_number": leaf(ACCOUNT, f"Account id {ACCOUNT}"),
    }


def personal_data_service(make: Make) -> Service:
    """Two readers that disagree on the SSN, so the judge settles it; the list and the account number they agree on."""
    models = Models(
        extract=reading(SSN_FIRST, f"Payer SSN {SSN_FIRST}"),
        extract_second=reading(SSN_SECOND, f"Spouse SSN {SSN_SECOND}"),
        extract_judge={"payer_ssn": leaf(SSN_JUDGE, f"Co-payer SSN {SSN_JUDGE}")},
    )
    return service(make, models)


async def seeded(s: Service, c: httpx.AsyncClient) -> tuple[str, str]:
    """The file and its extraction, read by a document type the team saved with FIELDS and then corrected (the account
    number) while the team shows real values."""
    s.extractor.masking = Masking(False)
    fid = await s.stored(RETURN.encode(), name="return.txt")
    done = await read(c, fid, documentTypeId=await typed(c, FIELDS))
    assert done["status"] == "done", done
    fixed = await c.patch(
        f"/v1/documents/extractions/{done['id']}/fields/account_number", json={"value": ACCOUNT_FIXED}, headers=OPS
    )
    assert fixed.status_code == 200, fixed.text
    return fid, str(done["id"])


def held(body: str, values: list[str] = REAL) -> list[str]:
    """The real values that `body` carries."""
    return [v for v in values if v in body]


def envelope(answer: dict[str, Any]) -> dict[str, Any]:
    corrections: list[dict[str, Any]] = answer.get("corrections") or []
    return {
        **{k: answer.get(k) for k in ENVELOPE},
        "corrections": [{k: c.get(k) for k in CHANGED} for c in corrections],
    }


async def test_a_team_that_sees_personal_data_masked_gets_no_page_markdown_and_is_told_why(make: Make) -> None:
    need("tesseract")
    models = Models({1: "Rate **3.9%**"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="rate.pdf", mime=PDF)
    async with s.client as c:
        s.extractor.masking = Masking(False)
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
        assert r.status_code == 200, r.text
        shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        s.extractor.masking = Masking(True)
        masked = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert shown["pages"][0].get("markdown") == "Rate **3.9%**", "a team that turned masking off reads its Markdown"
    masked_pages: list[dict[str, Any]] = masked.get("pages") or []
    leaked = [p["number"] for p in masked_pages if p.get("markdown")]
    assert not leaked, f"pages {leaked} still carry Markdown for a team that sees personal data masked"
    assert masked.get("markdownWithheld"), "the reading says why the Markdown is not there"


async def test_the_files_panel_list_shows_a_team_that_masks_no_real_value_on_any_row_and_changes_no_id(
    make: Make,
) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        fid, _ = await seeded(s, c)
        await read(c, fid, documentTypeId="invoice")
        s.extractor.masking = Masking(False)
        shown = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
        s.extractor.masking = Masking(True)
        masked = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
    assert (shown.status_code, masked.status_code) == (200, 200), (shown.text, masked.text)
    real: list[dict[str, Any]] = shown.json()["data"]["data"]
    seen: list[dict[str, Any]] = masked.json()["data"]["data"]
    assert len(real) == 2, "the file has two reads, newest first"
    for r in real:
        absent = [v for v in READ if v not in held(json.dumps(r), READ)]
        assert not absent, f"a team that turned masking off reads every value; the row lacks {absent}: {r}"
    assert [envelope(r) for r in seen] == [envelope(r) for r in real], "masking changes values, not ids or status"
    leaked = [held(json.dumps(r)) for r in seen]
    assert not any(leaked), f"a team that sees personal data masked reads {leaked} in the Files panel's list, by row"


async def test_one_extraction_and_the_answer_of_a_correction_show_a_team_that_masks_no_real_value(make: Make) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        _, eid = await seeded(s, c)
        s.extractor.masking = Masking(False)
        shown = await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)
        s.extractor.masking = Masking(True)
        got = await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)
        fixed = await c.patch(
            f"/v1/documents/extractions/{eid}/fields/payer_ssn", json={"value": SSN_TYPED}, headers=OPS
        )
        s.extractor.masking = PlatformMasking(lambda tenant, team: cast(Any, Unreadable()))
        blind = await c.get(f"/v1/documents/extractions/{eid}", headers=OPS)
    codes = (shown.status_code, got.status_code, fixed.status_code, blind.status_code)
    assert codes == (200, 200, 200, 200), (shown.text, got.text, fixed.text, blind.text)
    absent = [v for v in REAL if v not in held(shown.text)]
    assert not absent, f"a team that turned masking off reads every value; the read lacks {absent}: {shown.text}"
    real: dict[str, Any] = shown.json()["data"]
    assert real["corrections"], "the account number's correction is on the read"
    assert envelope(got.json()["data"]) == envelope(real), "masking changes values, not ids, revision or who corrected"
    leaked = {
        "GET": held(got.text, REAL),
        "PATCH": held(fixed.text, [*REAL, SSN_TYPED]),
        "GET with the policy unreadable": held(blind.text, REAL),
    }
    assert not any(leaked.values()), f"a team that sees personal data masked reads real values back: {leaked}"


async def test_every_answer_a_person_in_a_masking_team_gets_masks_a_cell_a_new_row_and_a_removed_row(
    make: Make,
) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        fid, eid = await seeded(s, c)
        base = f"/v1/documents/extractions/{eid}"
        rev = (await c.get(base, headers=OPS)).json()["data"]["revision"]
        s.extractor.masking = Masking(True)
        answers: dict[str, httpx.Response] = {}
        changes = [
            ("PATCH a cell", "PATCH", f"{base}/fields/owners", {"path": "owners[0].ssn", "value": CELL_FIXED}),
            # Of a value this person is shown (a hidden one is refused, test_masked_answers.py): the answer is still the
            # whole read, with every masked field in it.
            ("confirm", "POST", f"{base}/confirm", {"paths": ["owners[0].name"]}),
            ("rows add", "POST", f"{base}/rows", {"list": "owners", "index": 1, "cells": {"ssn": CELL_ADDED}}),
            ("rows remove", "POST", f"{base}/rows/remove", {"list": "owners", "index": 1}),
        ]
        for name, verb, url, body in changes:
            answers[name] = await c.request(verb, url, json={**body, "revision": rev}, headers=OPS)
            if answers[name].status_code == 200:
                rev = answers[name].json()["data"]["revision"]
        again = {"fileId": fid, "documentTypeId": "invoice"}
        once = {**OPS, "Idempotency-Key": "return-1"}
        answers["POST"] = await c.post("/v1/documents/extractions", json=again, headers=once)
        answers["POST replay"] = await c.post("/v1/documents/extractions", json=again, headers=once)
        answers["GET"] = await c.get(base, headers=OPS)
    refused = {n: r.status_code for n, r in answers.items() if r.status_code != 200}
    assert not refused, f"a person's own change or read is answered: {refused}"
    watched = [*REAL, CELL_FIXED, CELL_ADDED]
    leaked = {n: held(r.text, watched) for n, r in answers.items() if held(r.text, watched)}
    assert not leaked, f"a person in a team that masks personal data reads real values back from {leaked}"


async def test_a_value_that_is_a_mask_placeholder_is_refused_on_a_correction_and_a_new_row_and_nothing_is_saved(
    make: Make,
) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        _, eid = await seeded(s, c)
        base = f"/v1/documents/extractions/{eid}"
        before = (await c.get(base, headers=OPS)).json()["data"]
        s.extractor.masking = Masking(True)
        rev = before["revision"]
        typed = await c.patch(f"{base}/fields/payer_ssn", json={"value": "[SSN]", "revision": rev}, headers=OPS)
        if typed.status_code == 200:
            rev = typed.json()["data"]["revision"]
        cells = {"name": "B Mensah", "ssn": "[SSN]"}
        added = await c.post(
            f"{base}/rows", json={"list": "owners", "index": 1, "cells": cells, "revision": rev}, headers=OPS
        )
        s.extractor.masking = Masking(False)
        after = (await c.get(base, headers=OPS)).json()["data"]
    assert (typed.status_code, added.status_code) == (400, 400), (typed.text, added.text)
    kept = (after["revision"], after["fields"], after["corrections"])
    assert kept == (before["revision"], before["fields"], before["corrections"]), "a refused value changes nothing"


async def test_a_service_token_reads_real_values_and_page_markdown_though_the_team_masks(make: Make) -> None:
    need("tesseract")
    printed = f"Payer SSN {SSN_FIRST}"
    models = Models({1: f"{printed} **paid**"}, extract={"payer_ssn": leaf(SSN_FIRST, printed)})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="return.pdf", mime=PDF)
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant, scopes=["documents:view"],
        team_id="team_ops",
    )  # fmt: skip
    step = {"Authorization": f"Bearer {token}"}
    async with s.client as c:
        s.extractor.masking = Masking(False)
        made = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "payer_ssn", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
        assert made.status_code == 200, made.text
        s.extractor.masking = Masking(True)
        listed = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=step)
        page = await c.get(f"/v1/documents/readings/{fid}", headers=step)
    assert (listed.status_code, page.status_code) == (200, 200), (listed.text, page.text)
    assert SSN_FIRST in listed.text, f"a service reads the value as read, whatever the team shows people: {listed.text}"
    got: dict[str, Any] = page.json()["data"]
    assert got["pages"][0].get("markdown") == f"{printed} **paid**", "a service reads the page Markdown"
    assert not got.get("markdownWithheld"), "a service is told of no withheld Markdown"


async def test_a_service_token_reads_real_values_on_one_extraction_and_on_its_own_read_though_the_team_masks(
    make: Make,
) -> None:
    s = personal_data_service(make)
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:run"], team_id="team_ops",
    )  # fmt: skip
    step = {"Authorization": f"Bearer {token}"}
    async with s.client as c:
        fid, eid = await seeded(s, c)
        s.extractor.masking = Masking(True)
        one = await c.get(f"/v1/documents/extractions/{eid}", headers=step)
        made = await c.post("/v1/documents/extractions", json={"fileId": fid, "fields": FIELDS}, headers=step)
    assert (one.status_code, made.status_code) == (200, 200), (one.text, made.text)
    assert held(one.text) == REAL, f"a service reads one extraction as it was read: {one.text}"
    assert held(made.text, READ) == READ, f"a service's own read answers with its values: {made.text}"
