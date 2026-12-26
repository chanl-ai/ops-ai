"""What a person in a team that masks personal data (the aiStepsMaskPersonalData policy) reads beyond a read's fields,
a reading and a layout, by failure mode: a split's quotes, a document type's samples, a test run's values and a
classification's reason are masked, and a service token reads them as stored. test_masked_structure_only.py and
test_masked_route_sweep.py use this file's samples and helpers.

The values are the ones ops_pii masks: a lettered account id only the name of its field or the label before it marks
as personal data, an SSN and a phone number a pattern finds wherever they read. The phone sits under a field whose name
says nothing, so only the pattern can find it there. Masking changes what a value says, never an id, a status, a count,
a field's key or whether two values matched.

The model is the only fake, told apart by the schema asked for as test_splits.py and test_classify.py tell it; the
team's policy is faked as test_masked_reads.py fakes it."""

from __future__ import annotations

import io
from typing import Any, cast

import httpx
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_identity import dev_service_signer
from ops_identity.testing import service_token

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extractions import Floor
from .test_masked_reads import Masking
from .test_splits import PDF, Edge, Partition, all_read, move, settled, start, teach

ACCOUNT, SSN, PHONE = "BUS-7781", "123-45-6789", "(212) 555-0148"
REAL = [ACCOUNT, SSN, PHONE]
# A number no pattern and no label beside it says is personal data, in words with no field to judge by.
UNLABELLED = "ZQ-4410"

# A customer's record: the account id is personal data by its field's name, the phone only by how it is written.
FIELDS = [
    {"key": "account_number", "label": "Account number", "type": "text", "required": True},
    {"key": "payer_ssn", "label": "SSN", "type": "text"},
    {"key": "contact", "label": "Contact", "type": "text"},
]
RECORD = {"id": "customer_record", "name": "Customer record", "fields": FIELDS}
VALUES = {"account_number": ACCOUNT, "payer_ssn": SSN, "contact": PHONE}
PAGE = f"Customer record\nAccount id {ACCOUNT}\nSSN {SSN}\nPhone {PHONE}\n".encode()
TYPE_URL = "/v1/document-types/customer_record"

# A packet of three one-page documents, each opening with a line of personal data.
KINDS = ("bank_statement", "pay_stub", "wage_form")
OPENINGS = (f"Account id {ACCOUNT}", f"SSN {SSN}", f"Phone {PHONE} {UNLABELLED}")
PARTITION: Partition = [(kind, [n]) for n, kind in enumerate(KINDS, start=1)]

# What the model says of the file's kind, repeating two of its lines.
REASON = f"It says SSN {SSN} and account id {ACCOUNT} beside {UNLABELLED}."


def packet() -> bytes:
    """One page per opening line, with the page's number under it so each document is read from its own page."""
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=LETTER, invariant=1)
    for n, opening in enumerate(OPENINGS, start=1):
        canvas.drawString(54, 750, opening)
        canvas.drawString(54, 700, f"PAGE {n:03d}")
        canvas.showPage()
    canvas.save()
    return buf.getvalue()


PACKET = packet()


class Scripted:
    """The model: a split of the packet and each of its documents' reads as test_splits.py answers them, a
    classification with a reason that repeats the file, and a record's fields each quoted as printed."""

    def __init__(self) -> None:
        self.edge = Edge(PACKET, PARTITION)

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        if "segments" in asked or next(iter(asked)).endswith("_ref"):
            return await self.edge.structured(system, user, schema, **kwargs)
        if "typeId" in asked:
            return {"typeId": RECORD["id"], "confidence": 0.95, "reason": REASON}
        return {k: {"value": v, "quote": v, "page": 1} for k, v in VALUES.items() if k in asked}


class Told:
    """The model answering what a test tells it: the fields it proposes for a file of no known type, when asked for
    them, and each field's value quoted as printed."""

    def __init__(self, values: dict[str, str], proposal: dict[str, Any] | None = None) -> None:
        self.values = values
        self.proposal = proposal

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        if self.proposal is not None and set(asked) == {"name", "fields"}:
            return self.proposal
        return {k: {"value": v, "quote": v, "page": 1} for k, v in self.values.items() if k in asked}


def service(make: Make) -> Service:
    """The service with the team reading real values, as each test starts."""
    s = make(Scripted(), Floor(0.5), Prices())
    s.extractor.masking = Masking(False)
    return s


def a_step(s: Service) -> dict[str, str]:
    """A workflow step's service token for the team."""
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:run"], team_id="team_ops",
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


def refused(answers: dict[str, httpx.Response]) -> dict[str, str]:
    return {route: r.text[:300] for route, r in answers.items() if r.status_code not in (200, 202)}


def held(answers: dict[str, httpx.Response]) -> dict[str, list[str]]:
    """Each answer that carries a real value, with the values it carries."""
    found = {route: [v for v in (*REAL, UNLABELLED) if v in r.text] for route, r in answers.items()}
    return {route: values for route, values in found.items() if values}


def leaks(found: dict[str, list[str]]) -> str:
    """What a failed check says of the answers that carry real values."""
    shown = "; ".join(f"{route} shows {values}" for route, values in found.items())
    return f"{shown} to a team that masks personal data"


def frame(node: Any, *values: str) -> Any:
    """An answer without what it holds under the names in `values`: the ids, statuses, counts, keys and flags that
    masking leaves as they are."""
    if isinstance(node, dict):
        return {k: frame(v, *values) for k, v in cast(dict[str, Any], node).items() if k not in values}
    if isinstance(node, list):
        return [frame(v, *values) for v in cast(list[Any], node)]
    return node


def of(r: httpx.Response) -> Any:
    return r.json()["data"]


async def split_packet(s: Service, c: httpx.AsyncClient) -> dict[str, Any]:
    """The packet split into its three documents, each read."""
    fid = await s.stored(PACKET, name="packet.pdf", mime=PDF)
    await teach(c, *KINDS)
    done = await settled(c, await start(c, fid), all_read)
    assert all_read(done), done
    return done


async def sampled_record(s: Service, c: httpx.AsyncClient) -> str:
    """The record's type with one sample of the values its file holds, and a finished test run of it: the run's id."""
    data(await c.post("/v1/document-types", json=RECORD, headers=OPS), 201)
    sample = {"fileId": await s.stored(PAGE, name="record.txt"), "expected": VALUES}
    data(await c.post(f"{TYPE_URL}/samples", json=sample, headers=OPS), 201)
    started = data(await c.post(f"{TYPE_URL}/versions/1/test-runs", headers=OPS), 202)
    await s.types.drain()
    return str(started["id"])


async def test_a_split_shows_a_masking_team_no_real_value_in_the_first_line_of_a_document(make: Make) -> None:
    s = service(make)
    async with s.client as c:
        done = await split_packet(s, c)
        url = f"/v1/documents/splits/{done['id']}"
        shown = await c.get(url, headers=OPS)
        s.extractor.masking = Masking(True)
        masked = {"GET /v1/documents/splits/{id}": await c.get(url, headers=OPS)}
        # A person's own save of the same documents, and a new read of the first, answer with the split too.
        masked["PUT /v1/documents/splits/{id}/segments"] = await move(c, done["id"], done["revision"], PARTITION)
        again = f"{url}/segments/{done['segments'][0]['id']}/read"
        masked["POST /v1/documents/splits/{id}/segments/{segmentId}/read"] = await c.post(again, headers=OPS)
    assert not refused({**masked, "shown": shown}), refused({**masked, "shown": shown})
    real = of(shown)
    quotes = sorted(str(seg["quote"]) for seg in real["segments"])
    assert quotes == sorted(OPENINGS), f"a team that masks nothing reads each document's first line: {quotes}"

    assert not held(masked), leaks(held(masked))
    seen = of(masked["GET /v1/documents/splits/{id}"])
    assert frame(seen, "quote") == frame(real, "quote"), (
        "masking changes what a first line says, never the split's id, status, revision, documents, pages or reads"
    )
    labels = [str(seg["quote"]).split()[0] for seg in seen["segments"]]
    assert sorted(labels) == ["Account", "Phone", "SSN"], f"masking takes personal data only; the lines begin {labels}"


async def test_a_types_samples_and_a_test_run_show_a_masking_team_no_expected_or_read_value(make: Make) -> None:
    s = service(make)
    async with s.client as c:
        run = await sampled_record(s, c)
        shown = {
            "type": await c.get(TYPE_URL, headers=OPS),
            "run": await c.get(f"{TYPE_URL}/test-runs/{run}", headers=OPS),
        }
        s.extractor.masking = Masking(True)
        masked = {
            "GET /v1/document-types/{id}": await c.get(TYPE_URL, headers=OPS),
            "GET /v1/document-types/{id}/test-runs/{testId}": await c.get(f"{TYPE_URL}/test-runs/{run}", headers=OPS),
        }
    assert not refused({**masked, **shown}), refused({**masked, **shown})
    kind, ran = of(shown["type"]), of(shown["run"])
    assert [sample["expected"] for sample in kind["samples"]] == [VALUES], kind["samples"]
    [row] = ran["result"]["samples"]
    compared = {key: [(cell["expected"], cell["got"], cell["match"]) for cell in row["fields"][key]] for key in VALUES}
    assert compared == {key: [(value, value, True)] for key, value in VALUES.items()}, (
        f"a team that masks nothing reads each expected value and the value read for it: {compared}"
    )

    assert not held(masked), leaks(held(masked))
    assert frame(of(masked["GET /v1/document-types/{id}"]), "expected") == frame(kind, "expected"), (
        "masking changes what a sample expects, never the type, its versions, or a sample's id, file and field keys"
    )
    seen = of(masked["GET /v1/document-types/{id}/test-runs/{testId}"])
    assert frame(seen, "expected", "got") == frame(ran, "expected", "got"), (
        "masking changes the values compared, never the run's id, status, counts, accuracy, field keys or matches"
    )
    [sample] = of(masked["GET /v1/document-types/{id}"])["samples"]
    assert set(sample["expected"]) == set(VALUES), f"a masked sample names the fields it expects: {sample}"


async def test_a_classifications_reason_shows_a_masking_team_no_line_of_the_file(make: Make) -> None:
    s = service(make)
    classify, extractions = "/v1/documents/classifications", "/v1/documents/extractions"
    async with s.client as c:
        data(await c.post("/v1/document-types", json=RECORD, headers=OPS), 201)
        fid = await s.stored(PAGE, name="record.txt")
        shown = {
            "classification": await c.post(classify, json={"fileId": fid}, headers=OPS),
            "read": await c.post(extractions, json={"fileId": fid, "detect": True}, headers=OPS),
        }
        eid = str(of(shown["read"])["id"])
        s.extractor.masking = Masking(True)
        masked = {
            f"POST {classify}": await c.post(classify, json={"fileId": fid}, headers=OPS),
            f"POST {extractions} (detect)": await c.post(
                extractions, json={"fileId": fid, "detect": True}, headers=OPS
            ),
            f"GET {extractions}/{{id}}": await c.get(f"{extractions}/{eid}", headers=OPS),
            f"GET {extractions}?fileId=": await c.get(extractions, params={"fileId": fid}, headers=OPS),
        }
    assert not refused({**masked, **shown}), refused({**masked, **shown})
    found, read = of(shown["classification"]), of(shown["read"])
    assert (found["reason"], read["classification"]["reason"]) == (REASON, REASON), (
        f"a team that masks nothing reads the model's reason on a classification and on a read: {found}, {read}"
    )

    assert not held(masked), leaks(held(masked))
    seen = of(masked[f"POST {classify}"])
    assert frame(seen, "reason") == frame(found, "reason"), (
        "masking changes what the reason says, never the type found, its name, the confidence or the floor"
    )
    assert str(seen["reason"]).startswith("It says SSN"), f"masking takes personal data only: {seen['reason']}"
    kept = of(masked[f"GET {extractions}/{{id}}"])
    assert (kept["id"], kept["status"], kept["outcome"], kept["documentType"]) == (
        eid,
        read["status"],
        read["outcome"],
        read["documentType"],
    ), kept
    assert frame(kept["classification"], "reason") == frame(found, "reason"), kept["classification"]


async def test_a_service_token_reads_a_split_a_types_samples_and_a_test_run_as_read_though_the_team_masks(
    make: Make,
) -> None:
    s = service(make)
    step = a_step(s)
    async with s.client as c:
        done = await split_packet(s, c)
        run = await sampled_record(s, c)
        s.extractor.masking = Masking(True)
        answers = {
            "GET /v1/documents/splits/{id}": await c.get(f"/v1/documents/splits/{done['id']}", headers=step),
            "GET /v1/document-types/{id}": await c.get(TYPE_URL, headers=step),
            "GET /v1/document-types/{id}/test-runs/{testId}": await c.get(f"{TYPE_URL}/test-runs/{run}", headers=step),
        }
    assert not refused(answers), refused(answers)
    lost = {route: [v for v in REAL if v not in r.text] for route, r in answers.items()}
    lost = {route: values for route, values in lost.items() if values}
    assert not lost, f"a service reads values as read, whatever the team shows people; lost: {lost}"


def anchors_of(suggestion: dict[str, Any]) -> list[dict[str, Any]]:
    return [anchor for page in suggestion["template"]["pages"] for anchor in page["anchors"]]


def reads_of(r: httpx.Response) -> list[dict[str, Any]]:
    """Each read an answer carries: one read, or a page of a file's list of them."""
    found = of(r)
    reads: list[dict[str, Any]] = found["data"] if isinstance(found.get("data"), list) else [found]
    return reads


# A visit's record, whose field names say nothing of personal data.
VISIT = {
    "id": "visit_record",
    "name": "Visit record",
    "fields": [
        {"key": "visit", "label": "Visit", "type": "text"},
        {"key": "plan", "label": "Plan", "type": "text"},
    ],
}
Line = tuple[float, float, str]
VISIT_SUGGEST = f"/v1/document-types/{VISIT['id']}/templates/suggest"


def printed(*pages: list[Line]) -> bytes:
    """A file of one printed page per list of lines, each line placed as the intake form places its own."""
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=LETTER, invariant=1)
    for lines in pages:
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawString(72, LETTER[1] - 70, "VISIT RECORD")
        canvas.setFont("Helvetica", 12)
        for x, down, line in lines:
            canvas.drawString(x, LETTER[1] - 130 - down, line)
        canvas.showPage()
    canvas.save()
    return buf.getvalue()
