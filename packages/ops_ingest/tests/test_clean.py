# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Cleaning before the split, by failure mode: a sentence dropped because it opens with a word boilerplate lines open
with, and text between a less-than and a greater-than sign removed as if it were markup."""

from __future__ import annotations

from ops_ingest.models import IngestSettings, Paragraph, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder
from ops_ingest.split import split
from ops_ingest.strategies.clean import clean_document


def _cleaned(*paragraphs: str) -> str:
    builder = DocumentBuilder()
    builder.heading("Terms", 1)
    for paragraph in paragraphs:
        builder.paragraph(paragraph)
    source = SourceMetadata(filename="terms.docx", mime_type="application/octet-stream", size_bytes=0)
    document = builder.build(title="Terms", source=source)
    result = split(document, IngestSettings(strategies=["clean", "structure"]))
    return " ".join(" ".join(chunk.text for chunk in result.chunks).split())


def test_a_sentence_that_opens_like_boilerplate_is_kept_and_a_bare_boilerplate_line_is_dropped() -> None:
    """Any paragraph opening with "Copyright", "Subscribe" or "Share this" was dropped whole, so a clause on who owns
    a design and a price deadline never reached search."""
    cleaned = _cleaned(
        "Copyright in a commissioned design passes to the client on final payment.",
        "Subscribe to the premium plan before 1 March to keep the introductory price for a year.",
        "Copyright 2026 Northgate Clinics",
        "Share this page",
        "Invoices are due within 30 days.",
    )
    assert "Copyright in a commissioned design passes to the client on final payment." in cleaned, cleaned
    assert "Subscribe to the premium plan before 1 March" in cleaned, cleaned
    assert "Invoices are due within 30 days." in cleaned, cleaned
    assert "Northgate Clinics" not in cleaned and "Share this page" not in cleaned, cleaned


def test_text_between_comparison_signs_is_kept_and_a_leftover_tag_is_removed() -> None:
    """Everything from a less-than sign to the next greater-than sign was removed as a tag, so a lending rule lost its
    thresholds and read "Approve when rate 3 years"."""
    cleaned = _cleaned(
        "Approve when rate < 5 and term > 3 years",
        "Send the form to <your branch email> within 5 days",
        'Call the <span class="x">claims desk</span> before noon.',
    )
    assert "Approve when rate < 5 and term > 3 years" in cleaned, cleaned
    assert "Send the form to <your branch email> within 5 days" in cleaned, cleaned
    assert "Call the claims desk before noon." in cleaned and "span" not in cleaned, cleaned


def test_a_boilerplate_line_inside_a_list_is_dropped_and_the_other_items_stay() -> None:
    """Boilerplate was judged on a whole paragraph, and a list is one paragraph with a line per item: a "Share this
    page" item among the things to bring was kept and reached search."""
    builder = DocumentBuilder()
    builder.heading("Collecting your parcel", 1)
    builder.paragraph("- Bring your card.\n- Share this page\n2. Subscribe to our newsletter\n- Bring photo ID.")
    builder.paragraph("- Share prices fell by 3 percent on Monday after the bank published its full results.")
    source = SourceMetadata(filename="parcel.docx", mime_type="application/octet-stream", size_bytes=0)
    cleaned, removed = clean_document(builder.build(title="Collecting your parcel", source=source))
    texts = [b.text for section in cleaned.sections for b in section.blocks if isinstance(b, Paragraph)]
    assert "- Bring your card.\n- Bring photo ID." in texts, texts
    assert removed > 0, removed
    assert "- Share prices fell by 3 percent on Monday after the bank published its full results." in texts, texts
