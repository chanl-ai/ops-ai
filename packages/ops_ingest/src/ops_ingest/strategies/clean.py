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


# The marker a list line starts with: "- ", "* ", "3. ". The rule reads the line after it.
_MARKER = re.compile(r"^\s*(?:[-*\u2022]|\d{1,3}[.)])\s+")


def unmarked(line: str) -> str:
    """A list line without the marker it starts with; any other line as it is."""
    return _MARKER.sub("", line, count=1)


def is_boilerplate(line: str) -> bool:
    """Whether a line of text is a short boilerplate line (a share link, a copyright notice, a cookie prompt). A
    list item is judged without its marker."""
    line = unmarked(line)
    return len(line.split()) <= _BOILERPLATE_WORDS and _BOILERPLATE.match(line) is not None


def without_tags(text: str) -> str:
    """`text` with leftover markup removed and its spaces joined; a list's lines stay lines."""
    return "\n".join(line for line in map(_joined, _TAG.sub(" ", text).split("\n")) if line)


def _joined(line: str) -> str:
    """A line with its spaces joined; a sub-item of a list keeps the indent that puts it under its parent."""
    words = " ".join(line.split())
    indent = line[: len(line) - len(line.lstrip(" "))] if _MARKER.match(line) else ""
    return f"{indent}{words}" if words else ""


def cleaned_text(text: str) -> str:
    """What the clean step leaves of a paragraph: its markup gone, and each line that is boilerplate gone with it."""
    return "\n".join(line for line in without_tags(text).split("\n") if line and not is_boilerplate(line))


def dropped_line(text: str) -> bool:
    """Whether the clean step drops a paragraph of this text: nothing but markup and short boilerplate lines."""
    return not cleaned_text(text)


def clean_document(document: ParsedDocument) -> tuple[ParsedDocument, int]:
    """Return the cleaned document and the number of characters removed."""
    removed = 0
    sections: list[Section] = []
    for section in document.sections:
        blocks: list[Block] = []
        for block in section.blocks:
            if isinstance(block, Paragraph):
                stripped = cleaned_text(block.text)
                removed += len(block.text) - len(stripped)
                if stripped:
                    blocks.append(block.model_copy(update={"text": stripped}))
            else:
                blocks.append(block)
        sections.append(section.model_copy(update={"blocks": blocks}))
    return document.model_copy(update={"sections": sections}), removed
