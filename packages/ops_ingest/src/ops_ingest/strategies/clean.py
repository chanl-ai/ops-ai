# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""`clean`: remove leftover markup and boilerplate lines before splitting.

HTML furniture (navigation, banners, footers) is removed by the HTML parser when `clean` is on; this
pass covers text from any format, such as a cookie notice pasted into a DOCX. Spec 1.6 takes the
content digest after `clean`, so a change to page furniture alone does not create a new version.
"""

from __future__ import annotations

import re

from ops_ingest.models import Block, Paragraph, ParsedDocument, Section

# Leftover markup is a tag of a known element with attributes written as attributes, a closing tag or a comment.
# Anything else between the signs is the author's text: "rate < 5 and term > 3", "<your branch email>".
_ELEMENTS = (
    "a|abbr|article|aside|b|blockquote|body|br|button|caption|center|code|col|colgroup|dd|div|dl|dt|em|figcaption|"
    "figure|font|footer|form|h[1-6]|head|header|hr|html|i|iframe|img|input|label|li|link|main|meta|nav|ol|option|p|"
    "pre|script|section|select|small|span|strong|style|sub|sup|table|tbody|td|textarea|tfoot|th|thead|title|tr|u|ul"
)
_ATTRIBUTE = r"""\s+[\w:.-]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'<>]+))?"""
_TAG = re.compile(
    rf"<(?:{_ELEMENTS})(?:{_ATTRIBUTE}){{0,20}}\s*/?>|</(?:{_ELEMENTS})\s*>|<!--.{{0,200}}?-->",
    re.IGNORECASE | re.DOTALL,
)
# A boilerplate line is short. A sentence that opens with the same words and goes on to say something is content.
_BOILERPLATE_WORDS = 10
_BOILERPLATE = re.compile(
    r"^(skip to (main )?content|back to top|share (this|on)\b|follow us\b|subscribe\b|"
    r"©|copyright\s*(©|\(c\)|\d{4})|all rights reserved|we use cookies|this (web)?site uses cookies|"
    r"accept( all)? cookies|cookie (settings|preferences|policy))",
    re.IGNORECASE,
)


def is_boilerplate(line: str) -> bool:
    """Whether a line of text is a short boilerplate line (a share link, a copyright notice, a cookie prompt)."""
    return len(line.split()) <= _BOILERPLATE_WORDS and _BOILERPLATE.match(line) is not None


def without_tags(text: str) -> str:
    """`text` with leftover markup removed and its spaces joined; a list's lines stay lines."""
    lines = (" ".join(line.split()) for line in _TAG.sub(" ", text).split("\n"))
    return "\n".join(line for line in lines if line)


def dropped_line(text: str) -> bool:
    """Whether the clean step drops a paragraph of this text: nothing but markup, or a short boilerplate line."""
    stripped = without_tags(text)
    return not stripped or is_boilerplate(stripped)


def clean_document(document: ParsedDocument) -> tuple[ParsedDocument, int]:
    """Return the cleaned document and the number of characters removed."""
    removed = 0
    sections: list[Section] = []
    for section in document.sections:
        blocks: list[Block] = []
        for block in section.blocks:
            if isinstance(block, Paragraph):
                if dropped_line(block.text):
                    removed += len(block.text)
                    continue
                stripped = without_tags(block.text)
                removed += len(block.text) - len(stripped)
                blocks.append(block.model_copy(update={"text": stripped}))
            else:
                blocks.append(block)
        sections.append(section.model_copy(update={"blocks": blocks}))
    return document.model_copy(update={"sections": sections}), removed
