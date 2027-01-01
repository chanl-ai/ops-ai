"""A text a person leaves out of a source, by failure mode: a page of the source still indexing it, a later sync
bringing it back, the document view showing it as indexed or not saying which text removed it, a longer passage that
only holds the same words losing them, the text under a heading left out going with it or shown under the section
before, a table or a differently wrapped paragraph not found, a document rebuilt because
the setting exists, and a text with no words saved."""

from __future__ import annotations

import httpx
import pytest

from ops_ingest.models import Paragraph, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder
from ops_kb.leave_out import LeaveOut, without_left_out
from ops_kb.source_settings import Cleaning, cleaning_key, defaults, index_key

from .conftest import sync_run
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in
from .test_rebuild import finished

SAMPLE = "Order 4417 arrives on Tuesday."
TEASER = "Five ways to pack a parcel"


def page_of(name: str, *extra: str) -> bytes:
    body = "".join(
        x if x.startswith("<") else f"<p>{x}</p>" for x in (f"{name} parcels leave the depot each morning.", *extra)
    )
    return f"<html><head><title>{name}</title></head><body><main><h1>{name}</h1>{body}</main></body></html>".encode()


async def indexed(client: httpx.AsyncClient, source: str) -> dict[str, str]:
    """Each document's title with its chunks: the headings they stand under and their text."""
    out: dict[str, str] = {}
    for item in data(await client.get(f"/v1/sources/{source}/items"))["data"]:
        rows = data(await client.get(f"/v1/items/{item['id']}/chunks"))["data"]
        out[item["title"]] = "\n".join(f"{c['location']}\n{c['text']}" for c in rows)
    return out


async def test_a_text_left_out_goes_from_every_document_stays_out_and_can_be_put_back(
    client: httpx.AsyncClient,
) -> None:
    source = (await source_in(client, [], "Shipping pages"))["id"]
    told = f"A driver may say: {SAMPLE} That is an example."
    await html_file(client, source, "road.html", page_of("Road", SAMPLE, told))
    await html_file(
        client,
        source,
        "sea.html",
        page_of(
            "Sea",
            SAMPLE.upper(),
            "<h2>Ports</h2>",
            "Ships call twice a week.",
            f"<h2>{TEASER}</h2>",
            "Boxes go by weight.",
        ),
    )
    await sync_run(client, source)
    assert all(SAMPLE.lower() in text.lower() for text in (await indexed(client, source)).values())

    saved = data(
        await client.patch(f"/v1/sources/{source}", json={"cleaning": {"leaveOut": [SAMPLE, f" {SAMPLE} ", TEASER]}})
    )
    assert saved["cleaning"]["leaveOut"] == [SAMPLE, TEASER], saved["cleaning"]
    await finished(client, saved["rebuild"]["id"])
    await html_file(client, source, "air.html", page_of("Air", SAMPLE))
    await sync_run(client, source)
    texts = await indexed(client, source)
    assert sorted(texts) == ["Air", "Road", "Sea"]
    assert told in texts["Road"] and all(SAMPLE.lower() not in t.replace(told, "").lower() for t in texts.values()), (
        texts
    )
    assert TEASER not in texts["Sea"] and "Boxes go by weight." in texts["Sea"], texts["Sea"]

    items = data(await client.get(f"/v1/sources/{source}/items"))["data"]
    sea = next(i["id"] for i in items if i["title"] == "Sea")
    shown = data(await client.get(f"/v1/items/{sea}/text", params={"removed": True}))
    gone = [(b["text"], b["rule"], b["leftOut"]) for s in shown["sections"] for b in s["blocks"] if b.get("removed")]
    assert gone == [(SAMPLE.upper(), "left_out", SAMPLE), (TEASER, "left_out", TEASER)], gone
    under = {b["text"]: s["headingPath"] for s in shown["sections"] for b in s["blocks"] if not b.get("removed")}
    assert under["Ships call twice a week."] == ["Sea", "Ports"] and under["Boxes go by weight."] == ["Sea"], under

    refused = await client.patch(f"/v1/sources/{source}", json={"cleaning": {"leaveOut": [SAMPLE, " - "]}})
    assert refused.status_code == 400 and "text 2 has no words" in refused.text, refused.text
    back = data(await client.patch(f"/v1/sources/{source}", json={"cleaning": {"leaveOut": []}}))
    await finished(client, back["rebuild"]["id"])
    assert SAMPLE in (await indexed(client, source))["Air"]


@pytest.mark.parametrize(
    ("left_out", "kept"),
    [
        ("Parcels wait three days at the depot.", ["- Bring the card.\n- Bring a passport.", "TABLE"]),
        ("Bring a passport.", ["Parcels wait\nthree days\nat the depot.", "- Bring the card.", "TABLE"]),
        (
            "Zone | Price\nNorth | $4",
            ["Parcels wait\nthree days\nat the depot.", "- Bring the card.\n- Bring a passport."],
        ),
        ("three days", ["Parcels wait\nat the depot.", "- Bring the card.\n- Bring a passport.", "TABLE"]),
        ("three", ["Parcels wait\nthree days\nat the depot.", "- Bring the card.\n- Bring a passport.", "TABLE"]),
    ],
)
def test_a_text_is_found_however_it_is_wrapped_in_a_list_or_in_a_table_and_never_inside_a_line(
    left_out: str, kept: list[str]
) -> None:
    builder = DocumentBuilder()
    builder.paragraph("Parcels wait\nthree days\nat the depot.")
    builder.paragraph("- Bring the card.\n- Bring a passport.")
    builder.table(["Zone", "Price"], [["North", "$4"]])
    doc = builder.build(
        title="Depot", source=SourceMetadata(filename="d.pdf", mime_type="application/pdf", size_bytes=0)
    )
    left = without_left_out(doc, LeaveOut([left_out]), boilerplate=True)
    assert [b.text if isinstance(b, Paragraph) else "TABLE" for s in left.sections for b in s.blocks] == kept


def test_a_source_that_leaves_nothing_out_is_built_as_before_the_setting_existed() -> None:
    """What a document records of its source's cleaning names no texts when there are none; if it did, every document
    of every source would be rebuilt."""
    base = defaults("web")
    assert sorted(cleaning_key(base.cleaning)) == ["duplicates", "furniture", "main_content", "site_repeats"]
    texts = [base.model_copy(update={"cleaning": Cleaning(leave_out=order)}) for order in (["a b", "c"], ["C", "a  b"])]
    assert index_key(texts[0]) == index_key(texts[1])
