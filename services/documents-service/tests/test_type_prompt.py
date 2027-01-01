"""The prompt a document type's version shows (`GET /v1/document-types/{type_id}/versions/{version}/prompt`), by
failure mode: the prompt shown is not the one a read by that version sends (its system text, its question with the
fields, the instructions and people's corrections, or its answer's schema), so a builder edits the type from words no
model was given; a correction made on a file the caller may not read is shown, or left out and not counted; a person in
a team that masks personal data reads a correction's printed line or corrected value; and a version the type does not
have, or a type of another team, answers anything but 404."""

from __future__ import annotations

from typing import Any

import httpx

from ops_documents import masking
from ops_documents.document_types import DOCUMENT_HERE

from .conftest import OPS, Make
from .test_extractions import Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_type_examples import FIELDS, TYPE, Masking, Model, correct, data, read
from .test_type_file_access import KB, OWN, build, leaked

INSTRUCTIONS = "The invoice number never includes the word no."
# Where the document starts in the question: a one-page file's text is all that follows.
DOCUMENT = "Document:\nPage 1:\n"


class Asked(Model):
    """The model of test_type_examples.py, keeping the system text and the schema of each ask as well."""

    def __init__(self) -> None:
        super().__init__()
        self.asks: list[tuple[str, str, dict[str, Any]]] = []

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        self.asks.append((system, user, schema))
        return await super().structured(system, user, schema, **kwargs)


async def prompt(c: httpx.AsyncClient, version: int = 1, headers: dict[str, str] = OPS) -> httpx.Response:
    return await c.get(f"/v1/document-types/bill/versions/{version}/prompt", headers=headers)


async def test_the_prompt_shown_is_the_one_a_read_by_that_version_sends_but_for_the_documents_text(make: Make) -> None:
    model = Asked()
    s = make(model, Floor(0.5))
    async with s.client as c:
        data(await c.post("/v1/document-types", json={**TYPE, "instructions": INSTRUCTIONS}, headers=OPS), 201)
        # A newer version that asks for less, so a prompt of the newest version is not the one compared.
        data(await c.post("/v1/document-types/bill/versions", json={"fields": FIELDS[:1]}, headers=OPS), 201)
        first = await read(s, c, 1, version=1)
        await correct(c, first["id"], "invoice_no", "INV-0001")
        model.asks.clear()
        await read(s, c, 2, version=1)
        shown = data(await prompt(c))
    [(system, user, schema)] = model.asks
    before, text = user.split(DOCUMENT)
    assert INSTRUCTIONS in before and 'is "INV-0001"' in before, f"the read is told both: {before}"
    assert "INV-0002" in text, f"the read is given its document: {text}"
    assert shown == {
        "typeId": "bill",
        "version": 1,
        "system": system,
        "user": f"{before}{DOCUMENT}{DOCUMENT_HERE}",
        "answerSchema": schema,
        "examples": 1,
        "hiddenExamples": 0,
    }


async def test_a_correction_made_on_a_file_the_caller_may_not_read_is_left_out_of_the_prompt_and_counted(
    make: Make,
) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        built = await build(s, c, KB)
        everyone = data(await prompt(c))
        unticked_knowledge(s)
        got = await prompt(c)
    shown = data(got)
    assert (everyone["examples"], everyone["hiddenExamples"]) == (len(KB) + 1, 0), everyone
    assert leaked(got, built.held) == [], shown["user"]
    assert f'is "INV-{OWN:04d}"' in shown["user"], f"the correction of the team's own file stays: {shown['user']}"
    assert (shown["examples"], shown["hiddenExamples"]) == (1, len(KB)), shown


async def test_a_person_in_a_masking_team_reads_each_correction_in_the_prompt_hidden(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    # The corrections are typed by someone who is shown real values: one typed by a masked reader teaches nothing.
    s.extractor.masking = Masking(on=False)
    async with s.client as c:
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        got = await read(s, c, 1)
        await correct(c, got["id"], "invoice_no", "INV-0001")
        await correct(c, got["id"], "payer_ssn", "123-45-6789")
        real = data(await prompt(c))["user"]
        s.extractor.masking = Masking(on=True)
        shown = data(await prompt(c))
    told = [
        'invoice_no: printed "Invoice no INV-0001" is "INV-0001"',
        'payer_ssn: printed "Payer SSN 123-45-6789" is "123-45-6789"',
    ]
    assert [line for line in told if line not in real] == [], f"a team that masks nothing reads both: {real}"
    assert [v for v in ("INV-0001", "123-45-6789") if v in shown["user"]] == [], shown["user"]
    hidden = f'printed "{masking.HIDDEN_TEXT}" is "{masking.HIDDEN_TEXT}"'
    assert (shown["user"].count(hidden), shown["examples"], shown["hiddenExamples"]) == (2, 2, 0), shown


async def test_the_prompt_of_an_unknown_version_or_of_another_teams_type_is_not_found(make: Make) -> None:
    s = make(Model(), Floor(0.5))
    async with s.client as c:
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        answers = {
            "its version": await prompt(c),
            "a version it does not have": await prompt(c, version=2),
            "another team": await prompt(c, headers={"X-Team-Id": "team_fraud"}),
        }
    assert {who: r.status_code for who, r in answers.items()} == {
        "its version": 200,
        "a version it does not have": 404,
        "another team": 404,
    }, {who: r.text[:200] for who, r in answers.items()}
