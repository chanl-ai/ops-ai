# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The text of an HTML email body: what a person reads, with no markup.

A mail with no plain part, or a blank one, is read from its HTML. The result goes into `InboundMessage.body`, which the
run's input, the classifier and every screen that shows the email take, so markup never reaches a person or a model.
Only text is kept: script, style and the title are dropped, and a block element or `<br>` ends its line.

The reader is this package's own: ops_ingest's reads pages into documents with PDF and Office parsers, which would come
with it into every service that sends mail (platform-service and tools-service load ops_email, not ops_ingest).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

# Dropped with everything inside them: their content is code or metadata, not what the sender wrote. `head` is not
# listed: HTML may leave out `</head>`, and a skipped head would then swallow the whole message.
_SKIP = frozenset({"script", "style", "title", "noscript"})
# The longest body an email carries into a run, its screens and its model calls; the rest is cut.
BODY_LIMIT = 200_000
_CUT_NOTE = "\n\n[The rest of this email was cut here: its text is longer than 200,000 characters.]"
_BREAK = frozenset(
    {"address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "footer", "h1", "h2", "h3", "h4", "h5", "h6"}
    | {"header", "hr", "li", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul"}
)


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            # What follows is the message, even when a title above it was never closed.
            self.skipping = 0
        elif tag in _SKIP:
            self.skipping += 1
        elif tag in _BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in _BREAK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_text(markup: str) -> str:
    """`markup` as plain text: one line per block, runs of spaces made one, at most one blank line between blocks."""
    reader = _Reader()
    reader.feed(markup)
    reader.close()
    text = "".join(reader.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def cap_body(text: str) -> str:
    """`text` as it enters a run: whole up to BODY_LIMIT characters, then cut with a note saying so."""
    return text if len(text) <= BODY_LIMIT else text[:BODY_LIMIT].rstrip() + _CUT_NOTE
