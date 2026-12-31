"""Trying a source's settings on one document before saving them, by failure mode: chunks shown that the save does not
make, a chunk that differs shown as the same, a preview that changes something, removed text with no reason or the
wrong one or not said to be new, and a document that cannot be previewed answering anything but why."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles

from .conftest import kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in
from .test_rebuild import finished

REGULATED = "Harbour Insurance is authorised and regulated by the Financial Conduct Authority."
HELPLINE = "Call our helpline on 0800 555 0100 any day."
SIDEBAR = "Adjusters nearby this week"
OFF: dict[str, Any] = {"furniture": False, "mainContent": False, "siteRepeats": False}
ON: dict[str, Any] = {"furniture": True, "mainContent": True, "siteRepeats": True}


def page_of(step: int) -> bytes:
    """A page with one block for each reason cleaning removes text, and a list that loses one of its two lines."""
    once = "<p>Subscribe to our newsletter</p>" if step == 1 else ""
    return f"""<html><head><title>Step {step}</title></head><body>
<nav><a href="/claims">Claims menu</a></nav><div><p>{SIDEBAR}</p></div>
<main><h1>Step {step}</h1><p>Adjuster {step} checks step {step} of a claim and writes to you within {step + 3} days.</p>
<ul><li>Keep receipt number {step} for the repair of the roof.</li><li>{HELPLINE}</li></ul>
<h2>Next</h2><p>After step {step} the claim moves to payment, which takes {step + 5} working days.</p>
<p>{REGULATED}</p>{once}</main></body></html>""".encode()


@pytest.fixture
async def site(engine: AsyncEngine, tenant: str) -> AsyncIterator[tuple[httpx.AsyncClient, LocalReadings, str, str]]:
    """Three pages of one site in a source that cleans nothing: the client, the readings, the source, one document."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await source_in(client, [], "Claims pages", cleaning=OFF)
        for step in range(3):
            await html_file(client, src["id"], f"step-{step}.html", page_of(step))
        await sync_run(client, src["id"])
        items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
        yield client, readings, src["id"], next(i["id"] for i in items if i["title"] == "Step 1")


async def stored(client: httpx.AsyncClient, item_id: str) -> list[tuple[Any, ...]]:
    rows = data(await client.get(f"/v1/items/{item_id}/chunks", params={"pageSize": 100}))["data"]
    return [(c["index"], c["text"], c["tokens"]) for c in sorted(rows, key=lambda c: c["index"])]


def shown(side: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [(c["position"], c["text"], c["tokens"]) for c in side["chunks"]]


async def test_a_preview_shows_the_chunks_the_save_then_makes_and_changes_nothing(
    site: tuple[httpx.AsyncClient, LocalReadings, str, str],
) -> None:
    client, readings, source, item = site
    change = {"cleaning": ON, "ingest": {"strategies": ["fixed"], "size": 100, "overlap": 10}}
    before = await stored(client, item)
    settings = data(await client.get(f"/v1/sources/{source}"))
    runs = data(await client.get(f"/v1/sources/{source}/runs"))["data"]
    asks = len(readings.asks)

    seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, **change}))

    assert shown(seen["now"]) == before and seen["now"]["count"] == len(before), seen["now"]
    assert seen["same"] is False and seen["notApplied"] == []
    for side in (seen["now"], seen["then"]):
        assert side["averageTokens"] == round(sum(c["tokens"] for c in side["chunks"]) / side["count"]), side
    was = {c["text"] for c in seen["now"]["chunks"]}
    marks = [c["change"] for c in seen["then"]["chunks"]]
    assert [m is None for m in marks] == [c["text"] in was for c in seen["then"]["chunks"]] and any(marks), marks
    assert await stored(client, item) == before
    assert data(await client.get(f"/v1/sources/{source}")) == settings
    assert data(await client.get(f"/v1/sources/{source}/runs"))["data"] == runs
    assert len(readings.asks) == asks, "a preview asks for no reading"

    saved = data(await client.patch(f"/v1/sources/{source}", json=change))
    await finished(client, saved["rebuild"]["id"])
    after = await stored(client, item)
    assert after != before and shown(seen["then"]) == after, (seen["then"], after)
    again = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, **change}))
    assert again["same"] is True, again
    assert all(c["change"] is None for c in again["then"]["chunks"]) and again["removed"]["added"] == 0, again


@pytest.mark.usefixtures("sections_apart")
async def test_a_section_cut_in_two_is_one_shorter_chunk_and_one_new_one(
    site: tuple[httpx.AsyncClient, LocalReadings, str, str],
) -> None:
    client, _, source, _ = site
    first = " ".join(f"Photograph side {n} of the parcel before it is moved." for n in range(12))
    second = " ".join(f"Report hidden damage {n} to the carrier in writing." for n in range(12))
    page = f"<html><body><main><h1>Damage</h1><p>{first}</p><p>{second}</p><h2>Send</h2><p>Send it.</p></main></body>"
    await html_file(client, source, "damage.html", f"{page}</html>".encode())
    await sync_run(client, source)
    items = data(await client.get(f"/v1/sources/{source}/items"))["data"]
    item = next(i["id"] for i in items if i["title"] == "Damage")

    ingest = {"strategies": ["structure"], "size": 210, "overlap": 0}
    seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, "ingest": ingest}))

    assert [c["change"] for c in seen["then"]["chunks"]] == ["shorter", "new", None], (seen["now"], seen["then"])


async def test_every_removed_line_is_named_with_its_rule_in_the_preview_and_in_the_document(
    site: tuple[httpx.AsyncClient, LocalReadings, str, str],
) -> None:
    client, _, source, item = site
    seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, "cleaning": ON}))
    removed = [(r["rule"], r["text"].removeprefix("- ")) for r in seen["removed"]["blocks"]]
    assert removed == [
        ("furniture", "Claims menu"),
        ("outside_main", SIDEBAR),
        ("repeated_line", HELPLINE),
        ("repeated_line", REGULATED),
        ("boilerplate", "Subscribe to our newsletter"),
    ], removed
    assert (seen["removed"]["count"], seen["removed"]["added"]) == (5, 5)
    tried = [b for s in seen["text"]["sections"] for b in s["blocks"]]
    assert [(b["rule"], b["text"].removeprefix("- ")) for b in tried if b.get("removed")] == removed
    assert all(b["added"] for b in tried if b.get("removed")), tried

    saved = data(await client.patch(f"/v1/sources/{source}", json={"cleaning": ON}))
    await finished(client, saved["rebuild"]["id"])
    plain = data(await client.get(f"/v1/items/{item}/text"))
    kept = [b["text"] for s in plain["sections"] for b in s["blocks"]]
    assert plain["removedCount"] == 5 and not any(HELPLINE in t or REGULATED in t for t in kept), plain
    whole = data(await client.get(f"/v1/items/{item}/text", params={"removed": True}))
    blocks = [b for s in whole["sections"] for b in s["blocks"]]
    assert [(b["rule"], b["text"].removeprefix("- ")) for b in blocks if b.get("removed")] == removed
    assert [b["text"] for b in blocks if not b.get("removed")] == kept
    assert len({b["id"] for b in blocks}) == len(blocks), "every block has its own id"

    # Saved now, so one more step off leaves nothing that only the settings tried remove.
    less = {**ON, "siteRepeats": False}
    seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, "cleaning": less}))
    assert (seen["removed"]["count"], seen["removed"]["added"]) == (3, 0), seen["removed"]


async def test_a_document_with_nothing_to_preview_says_why(
    site: tuple[httpx.AsyncClient, LocalReadings, str, str],
) -> None:
    client, readings, source, item = site
    path = f"/v1/sources/{source}/preview-split"

    async def refused(body: dict[str, Any], to: str = path) -> tuple[int, str]:
        r = await client.post(to, json=body)
        return r.status_code, r.json()["error"]["code"]

    other = await source_in(client, [], "Other pages")
    assert await refused({"itemId": item}, f"/v1/sources/{other['id']}/preview-split") == (404, "not_found")
    bad = {"ingest": {"size": 5}}
    tried = await client.post(path, json={"itemId": item, **bad})
    save = await client.patch(f"/v1/sources/{source}", json=bad)
    assert tried.status_code == save.status_code and tried.json()["error"]["message"] == save.json()["error"]["message"]
    for key, kept in readings.kept.items():
        readings.kept[key] = {**kept, "status": "reading"}
        readings.pending[key[0]] = 1
    assert await refused({"itemId": item}) == (409, "reading")
    readings.kept.clear()
    assert await refused({"itemId": item}) == (409, "no_reading")


async def test_a_step_that_asks_a_model_is_named_and_left_out(
    site: tuple[httpx.AsyncClient, LocalReadings, str, str],
) -> None:
    client, _, source, item = site
    steps = {"strategies": ["structure", "context_headers", "table_rows", "faq", "card"]}
    seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, "ingest": steps}))
    assert seen["notApplied"] == ["faq"] and seen["same"] is True, seen


DEMO = ["Live chat", "Dana Reyes", "Can I get a refund?", "Yes, within 90 days.", "97 %"]


class DemoFinder:
    """A run's model that names the drawn screen, by the numbers it was shown."""

    def __init__(self, prompts: list[str]) -> None:
        self.prompts = prompts
        self.calls = self.input_tokens = self.output_tokens = 0

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        self.prompts.append(prompt)
        entry = {"group": 1, "lines": "a chat", "made_up": True, "from": 1, "to": len(DEMO)}
        return json.dumps({"groups": [entry]})


async def test_ai_cleaning_is_tried_on_one_document_only_when_asked_and_stores_nothing(
    engine: AsyncEngine, tenant: str
) -> None:
    """Before approving a step that takes text out, a person sees what it would take: marked in its place, with a line
    of the same words elsewhere left alone."""
    intake = KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    prompts: list[str] = []

    def clients(_tenant: str, _run: str, _ceiling: float) -> DemoFinder:
        return DemoFinder(prompts)

    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake), ai_clients=clients) as client:
        source = (await source_in(client, [], "Product pages", cleaning=OFF))["id"]
        drawn = "".join(f"<div>{line}</div>" for line in DEMO)
        prose = "<p>Answer every customer from one inbox, with the order beside the chat and no other tab to open.</p>"
        team = "<h2>Our team</h2><p>Dana Reyes</p>"
        page = f"<html><body><main><h1>One inbox</h1>{prose}{drawn}{team}</main></body></html>"
        await html_file(client, source, "inbox.html", page.encode())
        await sync_run(client, source)
        item = data(await client.get(f"/v1/sources/{source}/items"))["data"][0]["id"]
        before = await stored(client, item)
        body = {"itemId": item, "ingest": {"strategies": ["ai_clean", "structure"]}}

        unasked = data(await client.post(f"/v1/sources/{source}/preview-split", json=body))
        assert prompts == [] and unasked["notApplied"] == ["ai_clean"] and unasked["removed"]["count"] == 0, unasked

        seen = data(await client.post(f"/v1/sources/{source}/preview-split", json={**body, "aiCleaning": True}))
        assert len(prompts) == 2 and seen["notApplied"] == [], seen
        assert seen["notes"] == [f"AI cleaning leaves out {len(DEMO)} parts in this document."]
        assert not any("97 %" in c["text"] for c in seen["then"]["chunks"]), seen["then"]
        assert any("97 %" in c["text"] for c in seen["now"]["chunks"]), seen["now"]
        assert [(b["rule"], b["text"]) for b in seen["removed"]["blocks"]] == [("sample_data", t) for t in DEMO]
        assert (seen["removed"]["count"], seen["removed"]["added"]) == (len(DEMO), len(DEMO))
        blocks = [b for s in seen["text"]["sections"] for b in s["blocks"]]
        assert [b["text"] for b in blocks if b.get("removed")] == DEMO, blocks
        assert blocks[-1]["text"] == "Dana Reyes" and not blocks[-1].get("removed"), blocks
        assert await stored(client, item) == before
