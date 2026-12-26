"""A correction that sends a read back as a person in a team that masks personal data (the aiStepsMaskPersonalData
policy) was shown it, by failure mode: the whole record sent back with one field changed refused because another field
is shown as a placeholder; the same for a row of a list sent back with one cell changed beside a masked cell; and the
guard that must stay, a placeholder saved as a value (sent as the masked field's only change, typed into a field that
shows something else, or typed into a field that is not masked).

A sent value equal to what the masked view shows for the stored value is the stored value, untouched: it is not a
correction, so the field keeps its real value and gets no correction row. A service token, which is never masked, reads
what was stored.

That rule is for a reader of masked values alone. A service reads the stored value, so what it sends is what it
means: text that happens to be how a masked reader is shown the stored value is saved as sent, with its correction row,
and is never left out or refused. A person in a team that masks nothing saves text that holds a placeholder among other
words the same way.

A value from a person that is a placeholder and nothing else (spaces around it aside) is never a value, whatever the
team shows its people when it is saved: a person who read the masked view and sends it back after the team stopped
masking is refused on every route that saves a value, and nothing is saved.

Each read is of a document type the team saved, masked by the names of the type's fields: the invoice's account number
reads [account], and the owner's SSN reads as a placeholder under its column's name. Such a person changes nothing of a
read with no saved type (test_masked_answers.py).

Two industries: a freight invoice (an account number beside the carrier) and the tax return of test_masked_reads.py (an
SSN column in a list of owners). models-service and the team's policy are faked at their edges as that file fakes them.
The route corrects a list one cell at a time (a list sent whole as one field's value is refused for every team), so the
row goes back through POST .../corrections, a cell per value."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ops_documents.extraction import PLACEHOLDER_VALUE
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_pii import PLACEHOLDERS

from .conftest import OPS, Make, Service
from .test_masked_reads import SSN_OWNER, Masking, personal_data_service, seeded
from .test_structured_extraction import leaf, read, typed
from .test_vision_reader import Models, service

# A freight invoice whose carrier was misread: the one field a person fixes. The account number is personal data.
ACCOUNT = "000123456789"
MISREAD, CARRIER = "Northwind Frieght", "Northwind Freight"
INVOICE = "\n".join(["Invoice NWF-88213", f"Carrier {MISREAD}", f"Account number {ACCOUNT}", "Amount due 1940.00"])
INVOICE_FIELDS: list[dict[str, Any]] = [
    {"key": "invoice", "type": "text"},
    {"key": "carrier", "type": "text"},
    {"key": "accountNumber", "type": "text"},
    {"key": "amountDue", "type": "text"},
]
INVOICE_READ: dict[str, Any] = {
    "invoice": leaf("NWF-88213", "Invoice NWF-88213"),
    "carrier": leaf(MISREAD, f"Carrier {MISREAD}"),
    "accountNumber": leaf(ACCOUNT, f"Account number {ACCOUNT}"),
    "amountDue": leaf("1940.00", "Amount due 1940.00"),
}
OWNER_FIXED = "A. Osei"


def as_a_service(s: Service) -> dict[str, str]:
    """A service token: it reads what is stored, whatever the team shows people."""
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant, scopes=["documents:view"],
        team_id="team_ops",
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


def an_editing_service(s: Service) -> dict[str, str]:
    """A workflow step's service token that may save typed values for the team."""
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:edit"], team_id="team_ops",
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


async def invoice_read(s: Service, c: httpx.AsyncClient) -> str:
    """The freight invoice read while the team shows real values, by a document type the team saved with its fields;
    the path of its extraction."""
    s.extractor.masking = Masking(False)
    fid = await s.stored(INVOICE.encode(), name="invoice.txt")
    done = await read(c, fid, documentTypeId=await typed(c, INVOICE_FIELDS))
    assert done["status"] == "done", done
    return f"/v1/documents/extractions/{done['id']}"


async def stored(c: httpx.AsyncClient, base: str, step: dict[str, str]) -> dict[str, Any]:
    r = await c.get(base, headers=step)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def corrected(answer: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Each corrected field of `answer` with its original and corrected value."""
    rows: list[dict[str, Any]] = answer.get("corrections") or []
    return {c["field"]: (c["original"], c["corrected"]) for c in rows}


async def test_a_correction_that_carries_an_untouched_masked_value_beside_a_changed_field_is_saved(make: Make) -> None:
    s = service(make, Models(extract=INVOICE_READ, extract_second=INVOICE_READ))
    async with s.client as c:
        # The account number is masked by the name of its field.
        base = await invoice_read(s, c)
        s.extractor.masking = Masking(True)
        shown = (await c.get(base, headers=OPS)).json()["data"]["fields"]
        assert shown["accountNumber"]["value"] == "[account]", f"the person is shown the account masked: {shown}"
        record = [{"field": k, "value": CARRIER if k == "carrier" else v["value"]} for k, v in shown.items()]
        r = await c.post(f"{base}/corrections", json={"corrections": record}, headers=OPS)
        kept = await stored(c, base, as_a_service(s))
    assert r.status_code == 200, f"a record sent back with one field changed is refused: {r.status_code}"
    assert kept["fields"]["carrier"]["value"] == CARRIER, f"the changed field is saved: {kept['fields']['carrier']}"
    account = kept["fields"]["accountNumber"]
    assert account["value"] == ACCOUNT, f"the untouched masked field lost its stored value: {account['value']}"
    assert not account.get("corrected"), f"the untouched masked field is marked corrected: {account}"
    rows = corrected(kept)
    assert rows.get("carrier") == (MISREAD, CARRIER), f"the changed field has its correction: {rows}"
    assert "accountNumber" not in rows, f"a correction was written for the untouched masked field: {rows}"
    answer = r.json()["data"]
    assert answer["fields"]["accountNumber"]["value"] == "[account]", "the person's answer still shows the placeholder"
    assert ACCOUNT not in r.text, "the person's answer carries the real account number"


async def test_a_row_sent_back_with_one_cell_changed_beside_an_untouched_masked_cell_is_saved(make: Make) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        _, eid = await seeded(s, c)
        base = f"/v1/documents/extractions/{eid}"
        s.extractor.masking = Masking(True)
        # The owner's SSN is masked by the name of its column.
        cells = (await c.get(base, headers=OPS)).json()["data"]["fields"]["owners"]["rows"][0]["cells"]
        assert cells["ssn"]["value"] == "[SSN]", f"the person is shown the owner's SSN masked: {cells}"
        row = [
            {"field": "owners[0].name", "value": OWNER_FIXED},
            {"field": "owners[0].ssn", "value": cells["ssn"]["value"]},
        ]
        r = await c.post(f"{base}/corrections", json={"corrections": row}, headers=OPS)
        kept = await stored(c, base, as_a_service(s))
    assert r.status_code == 200, f"a row sent back with one cell changed is refused: {r.status_code}"
    owner = kept["fields"]["owners"]["rows"][0]["cells"]
    assert owner["name"]["value"] == OWNER_FIXED, f"the changed cell is saved: {owner['name']}"
    assert owner["ssn"]["value"] == SSN_OWNER, f"the untouched masked cell lost its stored value: {owner['ssn']}"
    assert not owner["ssn"].get("corrected"), f"the untouched masked cell is marked corrected: {owner['ssn']}"
    rows = corrected(kept)
    assert rows.get("owners[0].name") == ("A Osei", OWNER_FIXED), f"the changed cell has its correction: {rows}"
    assert "owners[0].ssn" not in rows, f"a correction was written for the untouched masked cell: {rows}"
    seen = r.json()["data"]["fields"]["owners"]["rows"][0]["cells"]["ssn"]["value"]
    assert seen == "[SSN]", f"the person's answer still shows the placeholder: {seen}"
    assert SSN_OWNER not in r.text, "the person's answer carries the owner's real SSN"


async def test_a_placeholder_sent_as_the_new_value_of_the_masked_field_itself_is_still_refused(make: Make) -> None:
    s = service(make, Models(extract=INVOICE_READ, extract_second=INVOICE_READ))
    real_change = {"field": "carrier", "value": CARRIER}
    sent: dict[str, list[dict[str, Any]]] = {
        "the masked field's own placeholder, alone": [{"field": "accountNumber", "value": "[account]"}],
        "a placeholder the field does not show, beside a real change": [
            real_change,
            {"field": "accountNumber", "value": "[SSN]"},
        ],
        "a placeholder in a field that is not masked, beside a real change": [
            {"field": "amountDue", "value": "1490.00"},
            {"field": "carrier", "value": "[account]"},
        ],
    }
    async with s.client as c:
        base = await invoice_read(s, c)
        before = await stored(c, base, as_a_service(s))
        s.extractor.masking = Masking(True)
        answers = {
            name: await c.post(f"{base}/corrections", json={"corrections": values}, headers=OPS)
            for name, values in sent.items()
        }
        after = await stored(c, base, as_a_service(s))
    accepted = {n: r.status_code for n, r in answers.items() if r.status_code != 400}
    assert not accepted, f"a placeholder is saved as a value: {accepted}"
    said = {n: r.json()["error"]["message"] for n, r in answers.items()}
    assert set(said.values()) == {PLACEHOLDER_VALUE}, f"the refusal says what a placeholder is: {said}"
    kept = (after["revision"], after["fields"], after["corrections"])
    assert kept == (before["revision"], before["fields"], before["corrections"]), "a refused value changes nothing"


# Who reads real values, and whether their team masks personal data for its people.
A_SERVICE, AN_UNMASKED_PERSON = "a service in a team that masks", "a person in a team that masks nothing"
# Text a reader of real values sends for the account number. A service sends exactly how a masked reader is shown the
# stored one; a person sends words of their own that hold it.
SHOWN_MASKED = "[account]"
SENT_BY = {A_SERVICE: SHOWN_MASKED, AN_UNMASKED_PERSON: f"see {SHOWN_MASKED} on file"}


@pytest.mark.parametrize("caller", list(SENT_BY))
async def test_a_service_saves_a_placeholder_as_sent_and_an_unmasked_person_a_text_that_holds_one_among_other_words(
    make: Make, caller: str
) -> None:
    s = service(make, Models(extract=INVOICE_READ, extract_second=INVOICE_READ))
    text = SENT_BY[caller]
    sent = [{"field": "accountNumber", "value": text}]
    async with s.client as c:
        base = await invoice_read(s, c)
        s.extractor.masking = Masking(caller == A_SERVICE)
        headers = an_editing_service(s) if caller == A_SERVICE else OPS
        r = await c.post(f"{base}/corrections", json={"corrections": sent}, headers=headers)
        kept = await stored(c, base, as_a_service(s))
    assert r.status_code == 200, f"{caller} sends a value and it is refused: {r.status_code} {r.text[:300]}"
    account = kept["fields"]["accountNumber"]
    assert (account["value"], account.get("corrected")) == (text, True), (
        f"the value {caller} sent is saved as sent: {account}"
    )
    assert corrected(kept).get("accountNumber") == (ACCOUNT, text), (
        f"the value {caller} sent has its correction, from the stored value to the text sent: {corrected(kept)}"
    )


def shown_values(fields: dict[str, Any]) -> list[dict[str, Any]]:
    """Every value of a read's fields as its reader is shown it, as the corrections that send it back: a field by its
    key, a cell of a list by its row and column."""
    sent: list[dict[str, Any]] = []
    for key, cell in fields.items():
        listed: list[dict[str, Any]] | None = cell.get("rows")
        if listed is None:
            sent.append({"field": key, "value": cell["value"]})
            continue
        for n, row in enumerate(listed):
            sent += [{"field": f"{key}[{n}].{column}", "value": held["value"]} for column, held in row["cells"].items()]
    return sent


# Each way a person sends back what the masked view showed them, as (verb, route under the read, body) from the fields
# they were shown and the read's revision.
SENT_BACK: dict[str, Callable[[dict[str, Any], int], tuple[str, str, dict[str, Any]]]] = {
    "every value of the read as shown, saved together": lambda shown, revision: (
        "POST",
        "/corrections",
        {"corrections": shown_values(shown)},
    ),
    "one field as shown": lambda shown, revision: (
        "PATCH",
        "/fields/account_number",
        {"value": shown["account_number"]["value"], "revision": revision},
    ),
    "a new row with a cell as the row above shows it": lambda shown, revision: (
        "POST",
        "/rows",
        {
            "list": "owners",
            "index": 1,
            "cells": {"name": "B Mensah", "ssn": shown["owners"]["rows"][0]["cells"]["ssn"]["value"]},
            "revision": revision,
        },
    ),
    "the text that stands for a hidden one, with spaces around it": lambda shown, revision: (
        "PATCH",
        "/fields/payer_ssn",
        {"value": f"  {PLACEHOLDERS[-1]} ", "revision": revision},
    ),
}


@pytest.mark.parametrize("sent", list(SENT_BACK))
async def test_a_person_who_sends_back_a_placeholder_alone_after_the_team_stops_masking_is_refused_and_saves_nothing(
    make: Make, sent: str
) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        _, eid = await seeded(s, c)
        base = f"/v1/documents/extractions/{eid}"
        before = await stored(c, base, as_a_service(s))
        # The person reads the masked view; the team stops masking; the person sends back what they read.
        s.extractor.masking = Masking(True)
        shown = (await c.get(base, headers=OPS)).json()["data"]
        s.extractor.masking = Masking(False)
        verb, under, body = SENT_BACK[sent](shown["fields"], shown["revision"])
        r = await c.request(verb, f"{base}{under}", json=body, headers=OPS)
        after = await stored(c, base, as_a_service(s))
    placeholders = [v["value"] for v in shown_values(shown["fields"]) if str(v["value"]).strip() in PLACEHOLDERS]
    assert len(placeholders) == 3, (
        f"the person was shown the SSN, the owner's SSN and the account number masked: {shown}"
    )
    error: dict[str, Any] = r.json().get("error") or {}
    assert (r.status_code, error.get("code")) == (400, "validation_failed"), (
        f"a value from a person that is a placeholder alone is refused (400, validation_failed) whatever the team "
        f"shows its people when it is saved; {sent}: {r.status_code}, {error.get('code')!r}"
    )
    kept = (after["revision"], after["fields"], after["corrections"])
    assert kept == (before["revision"], before["fields"], before["corrections"]), "a refused value changes nothing"
