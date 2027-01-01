# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""HTML pages. With `clean`, navigation, cookie banners, footers and other page furniture are removed.

Boilerplate is matched on whole class and id tokens (`site-nav` → `site`, `nav`). Substring matching
removes real content: `ad` is a substring of `header`, `download`, `lead` and `shadow`, so an article
with `class="lead"` would vanish.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PreformattedString, Tag

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder
from ops_ingest.parsers.page_markup import write_out
from ops_ingest.parsers.text import decode_text

# Never content, removed whether or not `clean` is on.
_NON_CONTENT_TAGS = ("script", "style", "noscript", "template", "svg", "iframe", "object", "embed")
# Page furniture, removed with `clean`.
_FURNITURE_TAGS = ("nav", "aside", "footer", "form", "button", "dialog")
_FURNITURE_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog"}
_FURNITURE_TOKENS = {
    "nav",
    "navbar",
    "navigation",
    "menu",
    "breadcrumb",
    "breadcrumbs",
    "footer",
    "sidebar",
    "cookie",
    "cookies",
    "consent",
    "gdpr",
    "banner",
    "social",
    "share",
    "sharing",
    "advert",
    "advertisement",
    "ad",
    "ads",
    "popup",
    "modal",
    "subscribe",
    "newsletter",
    "skip",
    "toolbar",
}
_TOKEN_SPLIT = re.compile(r"[\s\-_]+")
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_BLOCK_TEXT = {"p", "li", "pre", "blockquote", "dt", "dd", "figcaption", "address"}
_LISTS = ("ul", "ol")
# What gives an element a shape of its own, so it is walked and not read as one run of words.
_STRUCTURE = [*_HEADINGS, *_LISTS, "p", "table", "dl", "pre", "blockquote"]
# What a sub-item's line starts with for each list it is inside.
_INDENT = "  "
_SECTION_TEXT = ["p", "li", "dd", "td", "pre", "blockquote"]
# Set on a form that holds the page instead of a few fields, so it is walked as layout.
_PAGE_FORM = "data-ops-page-form"
# Set on each element that holds the page's main content: its main elements, or its articles when they are the page.
_MAIN = "data-ops-main"
# The share of the page's text above which the element holding it is the page, not a part of it.
_MOST = 0.5
# A span no real table reaches, so a page that declares a huge one cannot make a huge row.
_MAX_SPAN = 1000


# A utility class with an arbitrary value or a variant (Tailwind's `[--fd-sidebar-width:0px]`, `md:px-6`) names a style,
# not what the element is: its parts ("sidebar") say nothing about the element.
_UTILITY = re.compile(r"[\[\]():/!]")


def _tokens(tag: Tag) -> set[str]:
    values: list[str] = []
    classes = tag.get("class")
    if isinstance(classes, list):
        values.extend(str(c) for c in classes if not _UTILITY.search(str(c)))
    elif isinstance(classes, str):
        values.append(classes)
    tag_id = tag.get("id")
    if isinstance(tag_id, str):
        values.append(tag_id)
    return {t.lower() for v in values for t in _TOKEN_SPLIT.split(v) if t}


def _is_furniture(tag: Tag) -> bool:
    if tag.name == "form" and _PAGE_FORM in tag.attrs:
        return False
    if tag.name in _FURNITURE_TAGS:
        return True
    # A page-level <header> is furniture; an <header> inside an article holds the article's title.
    if tag.name == "header" and tag.find_parent(["main", "article"]) is None:
        return True
    role = tag.get("role")
    if isinstance(role, str) and role.lower() in _FURNITURE_ROLES:
        return True
    if not _tokens(tag) & _FURNITURE_TOKENS:
        return False
    # An element holding the page's main content or article is its layout, whatever its class names say.
    if tag.find(["main", "article"]) is not None:
        return False
    # Inside the main content, a section with its own heading and text is content (a restaurant's "menu-item", an
    # insurer's "cookie-policy"): one word of its name does not make it furniture.
    own_section = tag.find(list(_HEADINGS)) is not None and tag.find(_SECTION_TEXT) is not None
    return not (own_section and any(_MAIN in p.attrs for p in tag.parents))


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _mark_page_forms(root: Tag) -> None:
    """Sites built on one page-wide form put every heading and paragraph inside it. A form that holds the main
    element, an article or most of the page's text is the page's layout; a search or sign-up form stays furniture."""
    whole = len(_text(root))
    for form in root.find_all("form"):
        if form.find(["main", "article"]) is not None or len(_text(form)) > whole * _MOST:
            form.attrs[_PAGE_FORM] = "1"


def _mark_main(root: Tag) -> None:
    """A page's main elements are its main content. A page without one is its articles only when they hold most of
    its text outside furniture: a news teaser or a comment beside the text is a part of the page, not the page."""
    mains = root.find_all("main")
    if not mains:
        furniture = {id(t): t for t in root.find_all(True) if _is_furniture(t)}
        outer = [t for t in furniture.values() if not any(id(p) in furniture for p in t.parents)]
        page = len(_text(root)) - sum(len(_text(t)) for t in outer)
        articles = [
            a
            for a in root.find_all("article")
            if id(a) not in furniture and not any(p.name == "article" or id(p) in furniture for p in a.parents)
        ]
        if sum(len(_text(a)) for a in articles) > page * _MOST:
            mains = articles
    for tag in mains:
        tag.attrs[_MAIN] = "1"


def _remove(tags: list[Tag]) -> int:
    removed = 0
    for tag in tags:
        if tag.decomposed:
            continue
        removed += len(_text(tag))
        tag.decompose()
    return removed


def _span(cell: Tag, name: str) -> int:
    try:
        return max(1, min(int(str(cell.get(name))), _MAX_SPAN))
    except ValueError:
        return 1


def _own(table: Tag, names: str | list[str]) -> list[Tag]:
    """The table's own elements of these names, without those of a table nested in one of its cells."""
    return [t for t in table.find_all(names) if t.find_parent("table") is table]


def _grid(table: Tag) -> list[tuple[list[str], bool]]:
    """The table's rows with every value in its own column, and whether the row is all header cells. A cell merged
    down is one cell in the markup, so the rows it covers have fewer: its value is repeated in each of them, since
    each row is searched by itself. The columns a cell merged across covers are left empty."""
    grid: list[tuple[list[str], bool]] = []
    carried: dict[int, tuple[str, int]] = {}
    for tr in _own(table, "tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        row: list[str] = []

        def fill(row: list[str] = row) -> None:
            while (held := carried.get(len(row))) is not None:
                text, left = held
                if left > 1:
                    carried[len(row)] = (text, left - 1)
                else:
                    del carried[len(row)]
                row.append(text)

        for cell in cells:
            fill()
            down = _span(cell, "rowspan")
            for i in range(_span(cell, "colspan")):
                value = _text(cell) if i == 0 else ""
                if down > 1:
                    carried[len(row)] = (value, down - 1)
                row.append(value)
        fill()
        grid.append((row, bool(cells) and all(c.name == "th" for c in cells)))
    return grid


def _table(tag: Tag, builder: DocumentBuilder, keep: bool, *, furniture: bool = False, main: bool = False) -> None:
    rows: list[list[str]] = []
    headers: list[str] = []
    for values, all_headers in _grid(tag):
        if not headers and all_headers:
            headers = values
        else:
            rows.append(values)
    if not headers and rows:
        headers, rows = rows[0], rows[1:]
    captions = _own(tag, "caption")
    caption = _text(captions[0]) if captions else None
    builder.table(headers, rows, caption=caption, keep_as_table=keep, furniture=furniture, main=main)


def _flags(node: Tag, mark: bool) -> dict[str, bool]:
    """Whether what `node` holds sits in page furniture and in the main content, when the reading marks them."""
    if not mark:
        return {}
    around = (node, *node.parents)
    return {"furniture": any(_is_furniture(t) for t in around), "main": any(_MAIN in t.attrs for t in around)}


def _any_table(tag: Tag, builder: DocumentBuilder, keep_tables: bool, *, mark: bool, flags: dict[str, bool]) -> None:
    if tag.find("table") is None:
        _table(tag, builder, keep_tables, **flags)
        return
    # A table that holds a table lays the page out: its cells are walked, so the inner table is read once, as its own
    # rows, and the text beside it stays text.
    for cell in _own(tag, ["th", "td", "caption"]):
        _walk(cell, builder, keep_tables, mark=mark)


def _words(node: NavigableString) -> str:
    """A text node's words; a comment is not the page's text."""
    return "" if isinstance(node, PreformattedString) else " ".join(str(node).split())


def _item_parts(node: Tag) -> Iterator[tuple[str, Tag] | Tag]:
    """A list item's own text in order, each piece with the element that holds it, and each list and table the item
    holds given as itself."""
    for child in node.children:
        if isinstance(child, NavigableString):
            if text := _words(child):
                yield text, node
        elif isinstance(child, Tag):
            if child.name in _LISTS or child.name == "table":
                yield child
            elif child.find([*_LISTS, "table"]) is not None:
                yield from _item_parts(child)
            elif text := _text(child):
                yield text, child


def _list(node: Tag, builder: DocumentBuilder, keep_tables: bool, *, mark: bool) -> None:
    """A list as a paragraph with a line per item: a numbered item keeps its number, a sub-item sits on its own
    line under its parent, and a table in an item stays a table. Page furniture is judged for each piece of each
    item, so a cookie line among the steps starts a paragraph of its own and is marked alone."""
    flags = _flags(node, mark)
    lines: list[str] = []

    def flush() -> None:
        if lines:
            builder.paragraph("\n".join(lines), **flags)
            lines.clear()

    def line(words: list[str], lead: str) -> None:
        if words:
            lines.append(f"{lead}{' '.join(words)}")
            words.clear()

    def items(of: Tag, depth: int) -> None:
        nonlocal flags
        number = _start(of)
        indent = _INDENT * depth
        for child in of.children:
            if not isinstance(child, Tag):
                continue
            marker = ""
            if child.name == "li":
                marker = f"{number}. " if of.name == "ol" else "- "
                number += 1
            words: list[str] = []
            lead = f"{indent}{marker}"
            for part in _item_parts(child):
                if isinstance(part, tuple):
                    text, holder = part
                    if (here := _flags(holder, mark)) != flags:
                        line(words, lead)
                        flush()
                        flags = here
                    words.append(text)
                    continue
                if words:
                    line(words, lead)
                    lead = f"{indent}{' ' * len(marker)}"
                if part.name == "table":
                    flush()
                    _any_table(part, builder, keep_tables, mark=mark, flags=_flags(part, mark))
                else:
                    items(part, depth + 1)
            line(words, lead)

    items(node, 0)
    flush()


def _start(of: Tag) -> int:
    try:
        return int(str(of.get("start")))
    except ValueError:
        return 1


def _walk(node: Tag, builder: DocumentBuilder, keep_tables: bool, *, mark: bool = False) -> None:
    """Content in reading order. With `mark`, page furniture is kept and each block says whether it sits in furniture
    or in the main element, so cleaning can decide later without reading the page again."""
    loose: list[str] = []
    flags = _flags(node, mark)
    furniture = flags.get("furniture", False)

    def flush() -> None:
        if loose:
            builder.paragraph(" ".join(loose), **flags)
            loose.clear()

    for child in node.children:
        if isinstance(child, NavigableString):
            if text := _words(child):
                loose.append(text)
            continue
        if not isinstance(child, Tag):
            continue
        if child.name in _LISTS:
            flush()
            _list(child, builder, keep_tables, mark=mark)
        elif mark and child.name not in _HEADINGS and child.name != "table" and _is_furniture(child) and not furniture:
            flush()
            _walk(child, builder, keep_tables, mark=mark)
        elif child.name in _HEADINGS:
            flush()
            builder.heading(_text(child), _HEADINGS[child.name], **flags)
        elif child.name == "table":
            flush()
            _any_table(child, builder, keep_tables, mark=mark, flags=flags)
        elif child.name in _BLOCK_TEXT:
            flush()
            builder.paragraph(_text(child), **flags)
        elif child.name in (
            "dl", "div", "section", "article", "main", "header", "body", "figure",
            *_FURNITURE_TAGS,
        ):  # fmt: skip
            flush()
            _walk(child, builder, keep_tables, mark=mark)
        elif child.find(_STRUCTURE) is not None:
            # Any other element that holds headings, paragraphs, lists or tables (a folding section, a captioned
            # group, a site's own element) is walked, so they keep their shape; its caption stays a line of text.
            flush()
            _walk(child, builder, keep_tables, mark=mark)
        else:
            text = _text(child)
            if text:
                loose.append(text)
    flush()


def parse_html(
    data: bytes,
    *,
    filename: str,
    clean: bool = True,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
    mark: bool = False,
    page: bool = True,
) -> ParsedDocument:
    """With `clean`, furniture and everything outside the main element are dropped here. With `mark` (and no
    `clean`), they are kept and marked on each block, which is how the shared reading reads HTML. `page` is false
    for HTML that is not a web page (an email's body, a converted office file), which is read as it is written."""
    parsing = parsing or ParsingSettings()
    soup = BeautifulSoup(decode_text(data, filename=filename), "html.parser")
    builder = DocumentBuilder()

    title_tag = soup.find("title")
    title = _text(title_tag) if title_tag else None

    root: Tag = soup.body or soup
    if page:
        write_out(soup, root)
    for tag in soup.find_all(_NON_CONTENT_TAGS):
        tag.decompose()

    _mark_page_forms(root)
    _mark_main(root)
    if clean:
        removed = _remove([t for t in root.find_all(True) if _is_furniture(t)])
        mains = [t for t in root.find_all(True) if _MAIN in t.attrs]
        # Several articles are walked from the page's root, so none of them is dropped for the first.
        if len(mains) == 1:
            outside = len(_text(root)) - len(_text(mains[0]))
            removed += max(0, outside)
            root = mains[0]
        builder.removed_chars = removed

    _walk(root, builder, parsing.tables, mark=mark and not clean)
    source = SourceMetadata(
        filename=filename, mime_type="text/html", size_bytes=len(data), title=title, fields=fields or {}
    )
    return builder.build(title=title, source=source)
