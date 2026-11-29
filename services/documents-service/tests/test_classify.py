"""Classify per file (model first), by failure mode: a detected file read with the wrong type's fields, or not
read at all (F1); an unknown or doubtful kind read anyway instead of going to a person (F2); a retried step paying for
a second classification (F3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_documents.models import reading_words
from ops_service_kit.model_calls import ModelCallError

from .conftest import OPS, Make
from .test_document_types import READ, TYPE, Prices, data
from .test_extractions import NOTICE, Floor


class Models:
    """The model: a classification when asked for a typeId, else the invoice's fields."""

    def __init__(self, kind: str, confidence: float, ended: str | None = None) -> None:
        self.kind, self.confidence, self.ended = kind, confidence, ended
        self.steps: list[str] = []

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
        self.steps.append(step)
        if self.ended is not None:
            raise ModelCallError("the reply held no answer", code=self.ended)
        if "typeId" in schema["properties"]:
            return {"typeId": self.kind, "confidence": self.confidence, "reason": "The page says Invoice."}
        return {k: v for k, v in READ.items() if k in schema["properties"]}


async def detect(c: httpx.AsyncClient, fid: str, key: str | None = None) -> dict[str, Any]:
    headers = {**OPS, **({"Idempotency-Key": key} if key else {})}
    return data(await c.post("/v1/documents/extractions", json={"fileId": fid, "detect": True}, headers=headers))


async def test_a_detected_file_is_read_with_the_kind_found(make: Make) -> None:
    models = Models("invoice_notice", 0.95)
    s = make(models, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        read = await detect(c, fid)
        asked = data(await c.post("/v1/documents/classifications", json={"fileId": fid}, headers=OPS))
    assert read["outcome"] in ("ok", "review") and read["documentType"] == {
        "id": "invoice_notice",
        "version": 1,
        "name": "Invoice notice",
    }, read
    assert read["classification"]["typeId"] == "invoice_notice" and read["fields"]["invoice"]["value"] == "INV-2207"
    assert (asked["typeId"], asked["needsReview"], asked["name"]) == ("invoice_notice", False, "Invoice notice"), asked
    assert models.steps == ["classify", "extract", "classify"]


async def test_an_unknown_or_doubtful_kind_goes_to_a_person_unread(make: Make) -> None:
    for kind, confidence in (("unknown", 0.9), ("invoice_notice", 0.5)):
        models = Models(kind, confidence)
        s = make(models, Floor(0.8), Prices())
        async with s.client as c:
            fid = await s.stored(NOTICE)
            made = await c.post("/v1/document-types", json=TYPE, headers=OPS)
            assert made.status_code in (201, 409), made.text  # the second pass shares the first's tenant
            read = await detect(c, fid)
        assert (read["status"], read["outcome"], read["needsReview"]) == ("done", "unknown", ["documentType"]), read
        assert read["fields"] == {} and read["classification"]["needsReview"] is True, read
        assert models.steps == ["classify"], f"{kind} was read anyway"


@pytest.mark.parametrize("ended", ["reply_cut_off", "reply_empty"])
async def test_a_classification_whose_reply_held_no_answer_names_no_type_and_goes_to_a_person(
    make: Make, ended: str
) -> None:
    s = make(Models("invoice_notice", 0.95, ended=ended), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        asked = data(await c.post("/v1/documents/classifications", json={"fileId": fid}, headers=OPS))
        read = await detect(c, fid)
    assert (asked["typeId"], asked["needsReview"]) == (None, True) and asked["reason"], asked
    assert (read["status"], read["outcome"]) == ("done", "unknown"), read


async def test_a_retried_detect_reads_the_first_answer(make: Make) -> None:
    models = Models("invoice_notice", 0.95)
    s = make(models, Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        first = await detect(c, fid, key="run_1:read:0")
        again = await detect(c, fid, key="run_1:read:0")
    assert again["id"] == first["id"] and models.steps == ["classify", "extract"], models.steps


SCANNED = Path(__file__).resolve().parents[3] / "packages" / "ops_ingest" / "tests" / "fixtures" / "scanned.pdf"


async def test_a_scan_to_detect_with_no_ocr_installed_ends_unreadable_with_its_reason(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tesseract missing: a detect read of a scan classifies it first, which reads it. That is the same Unreadable end
    a broken file takes, with the reader's words, not a 500 the run page can only call a server error; the layout and
    classification routes answer 422 with the code."""
    s = make(Models("invoice_notice", 0.95), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(SCANNED.read_bytes(), name="scanned.pdf", mime="application/pdf")
        data(await c.post("/v1/document-types", json=TYPE, headers=OPS), 201)
        monkeypatch.setenv("PATH", "")
        read = await c.post("/v1/documents/extractions", json={"fileId": fid, "detect": True, "ocr": True}, headers=OPS)
        layout = await c.post("/v1/documents/layout", json={"fileId": fid, "ocr": True}, headers=OPS)
        classified = await c.post("/v1/documents/classifications", json={"fileId": fid, "ocr": True}, headers=OPS)
    body = read.json()["data"]
    assert read.status_code == 200 and body["outcome"] == "unreadable", read.text
    assert body["reason"] == {"code": "ocr_unavailable", "message": reading_words("ocr_unavailable")}, body
    for route in (layout, classified):
        assert route.status_code == 422 and route.json()["error"]["code"] == "ocr_unavailable", route.text
