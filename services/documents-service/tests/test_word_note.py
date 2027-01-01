# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The note on page one of a document made from a template. By failure mode: it opens page two, alone."""

from __future__ import annotations

import io
from typing import Any, cast

from docx import Document

from ops_contracts import pieces as p
from ops_document_model.places import NOTE
from ops_documents import word


def test_the_note_stays_on_the_covers_page_and_what_follows_starts_the_next() -> None:
    pieces = p.PIECES.validate_python(
        [
            {"kind": "cover", "title": "Loan proposal"},
            {"kind": "text", "attrs": {"style": "callout"}, "text": NOTE},
            {"kind": "pageBreak"},
            {"kind": "heading", "level": 1, "text": "The request"},
        ]
    )
    document = cast("Any", Document)(io.BytesIO(word.build(word.Drawn("Offer", 1, pieces, p.PageSettings(), {}))))
    after = {x.text: bool(x.paragraph_format.page_break_before) for x in document.paragraphs if x.text}
    assert (after[NOTE], after["The request"]) == (False, True)
    # The break that followed the note would leave an empty page behind the one that starts here.
    assert 'w:type="page"' not in document.element.body.xml
