"""The loan packet accuracy measurement (scripts/make_loan_packet.py, scripts/measure_loan_packet.py), by failure
mode: the committed ground truth drifting from what the generator draws (F1); a field whose page was never read, or
a right value cited from another document, scored as correct (F2); a stack on the scripted model passing as a real
measurement (F3); a generator whose output changes between runs, so two measurements read different packets (F4)."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pdfplumber

from ops_documents.document_types import matches
from ops_extract.checks import fold

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


packet = script("make_loan_packet")
measure = script("measure_loan_packet")


def test_f1_truth_is_what_the_generator_draws_on_each_page() -> None:
    # The committed answer key is the generator's own output, and every value in it is printed on the page it names.
    assert packet.TRUTH.read_text() == packet.truth_text(packet.build().truth), "run make_loan_packet.py --write-truth"
    small = packet.build(small=True)
    with pdfplumber.open(io.BytesIO(small.pdf)) as doc:
        printed = {n: fold(p.extract_text() or "") for n, p in enumerate(doc.pages, start=1)}
    absent = [
        f"{d['id']}.{f['field']} p{f['page']}"
        for d in small.truth["documents"]
        for f in d["fields"]
        if f["field"] != "signed_date" and fold(f["value"]) not in printed[f["page"]]
    ]
    assert not absent, absent
    assert len(small.truth["documents"]) == 14 and small.truth["pages"] == len(printed)


TRUTH: dict[str, Any] = {
    "types": {"guarantee": {"many": False}},
    "fax": {"faint": []},
    "documents": [
        {
            "id": "guarantee",
            "type": "guarantee",
            "pages": [5, 7],
            "fields": [
                {"field": "guarantor", "value": "Marisol Vasquez-Lund", "page": 5},
                {"field": "signed_date", "value": "11/19/2026", "page": 7},
            ],
        }
    ],
}
FIELDS: dict[str, list[dict[str, Any]]] = {
    "guarantee": [{"key": "guarantor", "type": "text"}, {"key": "signed_date", "type": "date"}]
}


def read(*texts: tuple[int, str]) -> dict[str, Any]:
    return {"pages": [{"number": n, "text": t} for n, t in texts]}


def answer(page: int, **extra: Any) -> dict[str, Any]:
    fields = {
        "guarantor": {"value": "Marisol Vasquez-Lund", "citation": {"page": page}},
        "signed_date": {"value": "2026-11-19", "citation": {"page": 7}},
    }
    return {"status": "done", "fields": fields, **extra}


def statuses(reading: dict[str, Any], extraction: dict[str, Any]) -> dict[str, str]:
    result = measure.score(TRUTH, reading, {"guarantee": extraction}, FIELDS, matches)
    return {r["field"]: r["status"] for r in result["fields"]}


def test_f2_a_page_never_read_is_never_correct() -> None:
    # Both values are right in each case below; only the pages differ.
    assert statuses(read((5, "Guarantor"), (7, "Date")), answer(5)) == {
        "guarantor": "correct",
        "signed_date": "correct",
    }
    # OCR read nothing on page 7: its value cannot have come from the page.
    assert statuses(read((5, "Guarantor"), (7, "")), answer(5))["signed_date"] == "unread"
    # The read stopped after page 6.
    assert statuses(read((5, "Guarantor"), (7, "Date")), answer(5, readPages=6))["signed_date"] == "unread"
    # A failed read, and a read that never ran, score every field unread.
    assert set(statuses(read((5, "G"), (7, "D")), {"status": "failed"}).values()) == {"unread"}
    assert set(measure.score(TRUTH, read((5, "G")), {}, FIELDS, matches)["byType"]["guarantee"].items()) >= {
        ("unread", 2),
        ("correct", 0),
    }
    # The right name cited from page 40, outside the guarantee's pages 5 to 7, is wrong.
    assert statuses(read((5, "Guarantor"), (7, "Date")), answer(40))["guarantor"] == "wrong"


def models_stack(alias: dict[str, Any] | None, provider: dict[str, Any] | None) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models/aliases":
            wanted = request.url.params.get("ids")
            rows = [alias] if alias and alias["name"] == wanted else []
            return httpx.Response(200, json={"success": True, "data": {"data": rows}})
        if request.url.path == "/v1/models/providers":
            return httpx.Response(200, json={"success": True, "data": {"data": [provider] if provider else []}})
        return httpx.Response(403, json={"success": False})

    return httpx.Client(base_url="http://models.test", transport=httpx.MockTransport(handle))


def test_f3_a_scripted_or_unproven_model_says_fake_model() -> None:
    real = {"name": "extract", "modelId": "gpt-5-mini", "providerId": "p1", "version": 2}
    cases = {
        "fake rules": (
            {**real, "modelId": "extract"},
            {"id": "p1", "baseUrl": "http://127.0.0.1:8746/v1"},
        ),
        "loopback": (real, {"id": "p1", "baseUrl": "http://localhost:8746/v1"}),
        "connection not visible": (real, None),
        "no alias": (None, None),
    }
    for name, (alias, provider) in cases.items():
        with models_stack(alias, provider) as client:
            found = measure.model_in_use(client)
        assert found["fake"] and found["line"].startswith("fake model"), (name, found)
    with models_stack(real, {"id": "p1", "baseUrl": "https://api.openai.com/v1"}) as client:
        found = measure.model_in_use(client)
    assert not found["fake"] and found["line"].startswith("real model gpt-5-mini"), found


def test_f4_the_same_seed_draws_the_same_packet() -> None:
    first, again, other = packet.build(small=True), packet.build(small=True), packet.build(7, small=True)
    assert json.dumps(first.truth) == json.dumps(again.truth)
    assert packet.fax(first.pdf, first.truth) == packet.fax(again.pdf, again.truth)
    assert packet.fax(first.pdf, first.truth) != packet.fax(other.pdf, other.truth)
