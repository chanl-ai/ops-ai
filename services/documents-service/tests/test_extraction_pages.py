"""A read of some pages of a file, by failure mode: `pages` refused as a field the route does not know, so a packet's
one notice cannot be read apart from its neighbours; a read that names pages but sends the others to the model, or
does not say which it read; a page the file does not have read as empty, or refused only after a model call; a
malformed list accepted; and a file read in the background that never says the page is missing."""

from __future__ import annotations

from typing import Any

import pytest

from ops_documents import extraction

from .conftest import OPS, Make
from .test_extractions import FIELDS, Floor
from .test_reads import THREE, Prompts, pdf, read


async def test_pages_reads_only_the_pages_named_and_the_reply_says_which(make: Make) -> None:
    models = Prompts()
    s = make(models, Floor())
    async with s.client as c:
        fid = await s.stored(pdf(*THREE), name="packet.pdf", mime="application/pdf")
        r = await read(c, fid, fields=FIELDS, pages=[3, 1])
    body = r.json()["data"]
    assert r.status_code == 200 and body["status"] == "done", r.text
    assert (body["pagesRead"], body["readPages"]) == ([1, 3], 2), body
    assert "Invoice INV-2207" in models.prompts[0] and "Terms and conditions" in models.prompts[0], models.prompts[0]
    assert "Remittance advice" not in models.prompts[0], "page 2 was not asked for, so it is not sent"


async def test_a_page_the_file_does_not_have_is_refused_and_never_reaches_the_model(make: Make) -> None:
    models = Prompts()
    s = make(models, Floor())
    async with s.client as c:
        fid = await s.stored(pdf(*THREE), name="packet.pdf", mime="application/pdf")
        r = await read(c, fid, fields=FIELDS, pages=[2, 4])
        listed = await c.get("/v1/documents/extractions", params={"fileId": fid}, headers=OPS)
    error = r.json()["error"]
    assert r.status_code == 400 and error["code"] == "page_out_of_range", r.text
    assert "4" in error["message"] and "3 pages" in error["message"], error
    [kept] = listed.json()["data"]["data"]
    assert models.calls == [], "the model is never asked about a file with a page missing"
    assert kept["status"] == "failed" and kept["error"]["code"] == "page_out_of_range", kept


async def test_a_malformed_page_list_is_refused_naming_pages(make: Make) -> None:
    s = make(Prompts(), Floor())
    async with s.client as c:
        fid = await s.stored(pdf(*THREE), name="packet.pdf", mime="application/pdf")
        asked: list[Any] = [[], [0], [2, 2]]
        answers = [await read(c, fid, fields=FIELDS, pages=pages) for pages in asked]
    for pages, r in zip(asked, answers, strict=True):
        error = r.json()["error"]
        assert r.status_code == 400 and error["code"] == "validation_failed", (pages, r.text)
        assert "pages" in error["message"] and "Extra inputs" not in error["message"], (pages, error)


async def test_a_large_file_read_in_the_background_fails_with_the_same_code(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10)  # every file is large: queued, then read as a task
    models = Prompts()
    s = make(models, Floor())
    async with s.client as c, s.app.router.lifespan_context(s.app):
        fid = await s.stored(pdf(*THREE), name="packet.pdf", mime="application/pdf")
        queued = (await read(c, fid, fields=FIELDS, pages=[5])).json()["data"]
        await s.extractor.drain()
        body = (await c.get(f"/v1/documents/extractions/{queued['id']}", headers=OPS)).json()["data"]
    assert (queued["status"], body["status"]) == ("queued", "failed"), (queued, body)
    assert body["error"]["code"] == "page_out_of_range" and "5" in body["error"]["message"], body
    assert models.calls == [], "the model is never asked about a page that is not there"


async def test_a_retry_with_the_same_key_after_a_page_was_missing_answers_that_failure_and_reads_nothing_again(
    make: Make,
) -> None:
    """The file cannot grow a page, so a retried step only repeats the refusal: the failed row stays the answer, as a
    schema error's does, and is not queued again to open the file for a second time."""
    s = make(Prompts(), Floor())
    async with s.client as c:
        fid = await s.stored(pdf(*THREE), name="packet.pdf", mime="application/pdf")
        asked = {"fileId": fid, "fields": FIELDS, "pages": [5]}
        key = {**OPS, "Idempotency-Key": "run_1:read:0"}
        first = await c.post("/v1/documents/extractions", json=asked, headers=key)
        again = await c.post("/v1/documents/extractions", json=asked, headers=key)
    settled: dict[str, Any] = again.json().get("data") or {}
    error: dict[str, Any] = settled.get("error") or {}
    code: str | None = error.get("code")
    assert first.status_code == 400 and first.json()["error"]["code"] == "page_out_of_range", first.text
    assert (again.status_code, settled.get("status"), code) == (200, "failed", "page_out_of_range"), again.text
