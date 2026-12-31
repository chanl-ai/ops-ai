"""The one form a written document's text is stored in: files-service writes it so, and a caller that
limits a text's length counts `stored_markdown(text)`, since an escaped sign takes four characters there."""

from __future__ import annotations

import re


def plain_lines(text: str) -> str:
    """`text` with every line ending as LF and no NUL."""
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def stored_markdown(text: str) -> str:
    """Markdown with raw HTML escaped. A second time changes nothing, so what is read back can be written again."""
    # A quote's own ">" markers stay; with every "<" escaped they cannot close a tag.
    lines: list[str] = []
    for line in plain_lines(text).replace("<", "&lt;").split("\n"):
        quoted = re.match(r"(?: {0,3}> ?)*", line)
        head = quoted.end() if quoted else 0
        lines.append(line[:head] + line[head:].replace(">", "&gt;"))
    return "\n".join(lines)
