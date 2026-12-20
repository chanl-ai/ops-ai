"""What a team that sees personal data masked (the aiStepsMaskPersonalData policy) reads back from the extraction and
reading routes, by failure mode: the reading route serving page Markdown the Fields tab masks (the route does not mask
free text, so the Markdown is withheld with a reason); the Files panel's list serving every value, both readers' values,
the judge's pick, list cells and quotes in full; a single extraction read, and the answer of a correction, doing the
same, with a correction's original and corrected value shown as typed; a service (a workflow step, indexing) masked
when it reads the same routes.

All of them go through the extraction and reading routes with models-service faked at its edge, as
test_vision_reader.py fakes it, and the team's policy faked as test_type_examples.py fakes it. The scan test runs the
real Tesseract: a machine without it skips it, and CI, which installs it, fails instead.

The withheld reason is served as `markdownWithheld` (a sentence) beside pages that carry no `markdown`."""

from __future__ import annotations

from typing import Any

import httpx

from ops_identity import dev_service_signer, mint_service_token

from .conftest import OPS, Make, Service
from .test_structured_extraction import leaf, read, row
from .test_vision_reader import PDF, Allow, Models, need, scan_pdf, service


class Masking:
    """The team's aiStepsMaskPersonalData policy, on or off."""

    def __init__(self, on: bool) -> None:
        self.on = on

    async def masks(self, tenant: str, team: str) -> bool:
        return self.on


# Three readers' values for one SSN field, a number each, and a list cell, as a return prints them. The account number
# is a lettered id: no pattern finds it, only the name of its field says it is personal data, so a correction (which
# names the field in a column of its own) shows it unless it is masked as the field it names.
SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER = "123-45-6789", "987-65-4321", "555-12-3456", "222-33-4444"
ACCOUNT, ACCOUNT_FIXED = "BUS-7781", "BUS-9902"
SSN_TYPED = "444-55-6666"
REAL = [SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER, ACCOUNT, ACCOUNT_FIXED]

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
    """The file and its extraction, read and then corrected (the account number) while the team shows real values."""
    s.extractor.masking = Masking(False)
    fid = await s.stored(RETURN.encode(), name="return.txt")
    done = await read(c, fid, fields=FIELDS)
    assert done["status"] == "done", done
    fixed = await c.patch(
        f"/v1/documents/extractions/{done['id']}/fields/account_number", json={"value": ACCOUNT_FIXED}, headers=OPS
    )
    assert fixed.status_code == 200, fixed.text
    return fid, str(done["id"])


def held(body: str, values: list[str] = REAL) -> list[str]:
    """The real values that `body` carries."""
    return [v for v in values if v in body]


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


async def test_the_files_panel_list_shows_a_team_that_masks_no_real_value_and_a_team_that_does_not_every_one(
    make: Make,
) -> None:
    s = personal_data_service(make)
    async with s.client as c:
        fid, _ = await seeded(s, c)
        s.extractor.masking = Masking(False)
        shown = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
        s.extractor.masking = Masking(True)
        masked = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
    assert (shown.status_code, masked.status_code) == (200, 200), (shown.text, masked.text)
    absent = [v for v in REAL if v not in held(shown.text)]
    assert not absent, f"a team that turned masking off reads every value; the list lacks {absent}: {shown.text}"
    leaked = held(masked.text)
    assert not leaked, f"a team that sees personal data masked reads {leaked} in the Files panel's list"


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
    codes = (shown.status_code, got.status_code, fixed.status_code)
    assert codes == (200, 200, 200), (shown.text, got.text, fixed.text)
    absent = [v for v in REAL if v not in held(shown.text)]
    assert not absent, f"a team that turned masking off reads every value; the read lacks {absent}: {shown.text}"
    leaked = {"GET": held(got.text, REAL), "PATCH": held(fixed.text, [*REAL, SSN_TYPED])}
    assert not any(leaked.values()), f"a team that sees personal data masked reads real values back: {leaked}"


async def test_a_service_token_reads_real_values_and_page_markdown_though_the_team_masks(make: Make) -> None:
    need("tesseract")
    printed = f"Payer SSN {SSN_FIRST}"
    models = Models({1: f"{printed} **paid**"}, extract={"payer_ssn": leaf(SSN_FIRST, printed)})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="return.pdf", mime=PDF)
    token = mint_service_token(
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
