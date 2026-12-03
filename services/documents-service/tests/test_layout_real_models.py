"""The layout pipeline's real models in the measured run (scripts/layout_models.py), by failure mode: a call sent
although its worst case could take the run past its budget, since the key has no cap of its own (1); a refused or
empty reply scored as fields the model missed instead of a failed document (2); a region cut from the wrong part of
its page, which would read as a bad model (3). models-service is faked at the HTTP edge; Docling is not used."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import sys
from pathlib import Path
from typing import Any

import httpx
from PIL import Image
from reportlab.pdfgen import canvas

from ops_documents.layout.words import Box, Page, Region, Word
from ops_service_kit.model_calls import ModelCalls

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def script(name: str) -> Any:
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lm = script("layout_models")


def caller(reply: httpx.Response, spent: float, budget: float) -> tuple[Any, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return reply

    loop = asyncio.new_event_loop()
    http = httpx.AsyncClient(base_url="http://models", transport=httpx.MockTransport(answer))
    meter = lm.Meter(lambda: spent, budget, (1.0, 10.0))
    return lm.Caller(ModelCalls(http, "mk_test", "extract"), meter, "tenant-1", loop), sent


def tool_reply(arguments: str) -> httpx.Response:
    call = {"function": {"name": "final_result", "arguments": arguments}}
    body = {"choices": [{"message": {"tool_calls": [call]}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}  # fmt: skip
    return httpx.Response(200, json=body)


WORDS = [{"id": "p1w0", "page": 1, "text": "INV-7", "box": [0, 0, 10, 5], "struck": False, "handwritten": False}]
DEFS = [{"field": "invoice_no", "key": "invoice_no", "label": "Invoice number", "type": "text"}]


def test_1_a_call_that_could_pass_the_budget_is_never_sent() -> None:
    # Output cap 8000 tokens at $10 a million is $0.08 worst case; $9.95 already spent leaves $0.05.
    c, sent = caller(tool_reply('{"invoice_no": ["p1w0"]}'), spent=9.95, budget=10)
    try:
        lm.RealLanguage(c, "invoice-1").map(DEFS, WORDS)
        raise AssertionError("the call was not stopped")
    except lm.Stopped as e:
        assert "invoice-1" in str(e)
    assert sent == []
    c2, sent2 = caller(tool_reply('{"invoice_no": ["p1w0"]}'), spent=1.0, budget=10)
    assert lm.RealLanguage(c2, "invoice-1").map(DEFS, WORDS) == {"invoice_no": ["p1w0"]}
    assert len(sent2) == 1 and c2.meter.calls == 1


def test_2_a_refused_or_empty_reply_fails_the_document_rather_than_missing_its_fields() -> None:
    ml = script("measure_layout")
    page = Page(1, [Word("p1w0", 1, "INV-7", Box(0, 0, 10, 5))], [], [], width=100, height=100)
    truth = {"id": "invoice-1", "type": "invoice", "pages": 1,
             "fields": [{"field": "invoice_no", "page": 1, "value": "INV-7"}]}  # fmt: skip
    refused = httpx.Response(400, json={"error": {"code": "content_policy", "message": "no"}})
    for reply in (refused, tool_reply("{}")):
        c, _ = caller(reply, spent=0, budget=10)
        got = ml.layout_document([page], DEFS, lm.RealVision(c, "invoice-1", b"", "application/pdf"),
                                 lm.RealLanguage(c, "invoice-1"), {1: "INV-7"})  # fmt: skip
        assert got["status"] == "failed" and got["error"]
        rows = ml.mes.score_document(truth, DEFS, {"status": "done", "pages": [{"number": 1, "text": "INV-7"}]}, got)
        assert [r["status"] for r in rows] == ["unread"]


def test_3_a_region_is_cut_from_where_the_reader_found_it() -> None:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=(400, 200))
    pdf.rect(200, 200 - 150, 100, 50, fill=1, stroke=0)  # reportlab measures y from the bottom: top 100, bottom 150
    pdf.save()
    page = Page(1, [], [], [], width=400, height=200)
    shot = lm.crop(buf.getvalue(), "application/pdf", page, Region("p1chart0", 1, "chart", Box(200, 100, 300, 150)))
    image = Image.open(io.BytesIO(shot.png)).convert("L")
    dark = sum(image.histogram()[:128]) / (image.width * image.height)
    assert dark > 0.6, dark
    png = io.BytesIO()
    drawn = Image.new("RGB", (800, 400), "white")
    drawn.paste((0, 0, 0), (400, 200, 600, 300))
    drawn.save(png, format="PNG")
    shot = lm.crop(png.getvalue(), "image/png", page, Region("p1chart0", 1, "chart", Box(200, 100, 300, 150)))
    image = Image.open(io.BytesIO(shot.png)).convert("L")
    assert sum(image.histogram()[:128]) / (image.width * image.height) > 0.6
