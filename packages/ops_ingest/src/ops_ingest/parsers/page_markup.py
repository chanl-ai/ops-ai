# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""What a web page shows by its layout, written as the markup that says it, before the page is read.

| On the page | Written as |
|---|---|
| A table made with ARIA roles (`role="table"` or a grid, with rows and cells) | a table |
| A comparison drawn with plain boxes: column names, then rows built alike, of a label and as many values | a table |
| An icon alone in a cell | its label, or Yes or No for a tick or a cross of a known icon set |
| A block for narrow screens beside the wide one that holds all of its words | left out |
| An answer the page publishes as FAQ data (schema.org) and does not hold in its body | beside its question |

No site is named and nothing is guessed from one site's own class names: a page that uses none of these is left as it
is. A table is written only when it holds every word of the boxes it replaces.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import TypedDict, cast

from bs4 import BeautifulSoup
from bs4.element import NavigableString, PreformattedString, Tag

_HEADING_NAMES = ["h1", "h2", "h3", "h4", "h5", "h6"]
# What a cell of a drawn table never holds: an element with one of these is a part of the page, not a value.
_NOT_A_CELL = ["table", "ul", "ol", "form", "input", "select", "textarea", "pre", "blockquote", "section", "article"]
# Where a table is not written: inside another one, or in an element that holds only words.
_NO_TABLE_IN = ["table", "pre", "p", "a", "button", "label", "li", "dl", *_HEADING_NAMES]
# The longest text of a cell. A box of prose beside others is a card, whatever the boxes line up to.
_CELL_CHARS = 80
# The longest column name.
_NAME_CHARS = 40
# How far above the column names the rows are looked for: the names often sit in a bar of their own.
_CLIMB = 3
# Rows a drawn comparison has at least, in all and one after another. Two boxes that line up are often chance.
_MIN_ROWS = 3
_MIN_RUN = 2
_TABLE_ROLES = ["table", "grid", "treegrid"]
_CELL_ROLES = ["columnheader", "rowheader", "cell", "gridcell"]
# An icon's class in the common icon sets: the set's prefix, then the icon's name.
_ICON_CLASS = re.compile(r"(?:lucide|fa|bi|ti|ph|ri|icon|tabler-icon|feather|octicon|heroicon|glyphicon)-(.+)")
_YES = {"check", "check-lg", "check-circle", "circle-check", "check-bold", "checkmark", "tick", "ok"}
_NO = {"x", "x-lg", "x-mark", "xmark", "x-circle", "circle-x", "circle-xmark", "times", "cross", "minus", "dash"}
# How the common style kits name a block hidden from a width up, and its partner shown from that width up: the narrow
# one's class, the partner's own class, and the start of the class that shows it. Another kit's copy is read twice.
_NARROW_ONLY = (
    (re.compile(r"(sm|md|lg|xl|2xl):hidden"), "hidden", "{}:"),
    (re.compile(r"d-(sm|md|lg|xl|xxl)-none"), "d-none", "d-{}-"),
)


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _children(tag: Tag) -> list[Tag]:
    return [c for c in tag.children if isinstance(c, Tag)]


def _classes(tag: Tag) -> list[str]:
    value = tag.get("class")
    return [str(c) for c in value] if isinstance(value, list) else str(value or "").split()


def _loose_text(tag: Tag) -> bool:
    """Whether words stand in the element itself, outside its children."""
    return any(
        isinstance(c, NavigableString) and not isinstance(c, PreformattedString) and c.strip() for c in tag.children
    )


def _icon(cell: Tag) -> str:
    """What a cell's one icon says: its label, else Yes or No for a tick or a cross named by its icon set."""
    said: set[str] = set()
    for icon in cell.find_all(lambda t: t.name in ("svg", "i") or t.get("role") == "img"):
        if icon.name in ("a", "button") or icon.find_parent(["a", "button"]) is not None:
            continue  # The sign of an action, such as remove, is no value.
        title = icon.find("title")
        label = str(icon.get("aria-label") or "").strip() or (_text(title) if isinstance(title, Tag) else "")
        names = {m[1].lower() for c in _classes(icon) if (m := _ICON_CLASS.fullmatch(c))}
        names |= {str(icon.get("data-icon") or "").lower(), label.lower()}
        said |= {"Yes"} if names & _YES else {"No"} if names & _NO else {label} if label else set[str]()
    return said.pop() if len(said) == 1 else ""


def _cell(tag: Tag) -> str:
    # An icon's title is its label, not words of the cell.
    words = " ".join(
        " ".join(s.split())
        for s in tag.find_all(string=True)
        if s.strip() and not isinstance(s, PreformattedString) and s.find_parent("svg") is None
    )
    return words or _icon(tag)


def _parts(tag: Tag) -> list[Tag]:
    """The cells of a row drawn with boxes: a label and a box of values, or a label and its values. None when words
    stand outside them."""
    if tag.name not in ("div", "span", "section") or _loose_text(tag):
        return []
    kids = _children(tag)
    if len(kids) == 2 and len(inner := _children(kids[1])) >= 2:
        if _loose_text(kids[1]):
            return []
        kids = [kids[0], *inner]
    if len(kids) < 3 or any(k.name in _NOT_A_CELL or k.find(_NOT_A_CELL) is not None for k in kids):
        return []
    return kids


def _row(tag: Tag) -> list[str] | None:
    cells = [_cell(k) for k in _parts(tag)]
    return None if not cells or any(len(c) > _CELL_CHARS for c in cells) else cells


def _names(tag: Tag) -> list[str] | None:
    """The cells of a bar of column names: an empty corner above the labels, then a different short name for each
    column. A corner with a picture is the sign of a title or a notice."""
    cells = _row(tag)
    if cells is None or cells[0] or not all(0 < len(c) <= _NAME_CHARS for c in cells[1:]):
        return None
    corner = _children(tag)[0]
    if len({*cells[1:]}) < len(cells) - 1 or corner.name in ("svg", "img", "i") or corner.find(True) is not None:
        return None
    return cells


def _build(tag: Tag) -> tuple[str, ...]:
    """How a row is put together, by its box of values or, without one, by its own style. The rows of one
    comparison are all put together the same way."""
    kids = _children(tag)
    styled = kids[1] if len(kids) == 2 else tag
    return tag.name, *(k.name for k in kids[:2]), str(len(kids)), *sorted(_classes(styled))


def _table(soup: BeautifulSoup, names: list[str], rows: list[list[str]]) -> Tag:
    table = soup.new_tag("table")
    for n, values in enumerate([names, *rows]):
        tr = soup.new_tag("tr")
        for value in values:
            cell = soup.new_tag("td" if n else "th")
            cell.string = value
            tr.append(cell)
        table.append(tr)
    return table


def _rows_under(names: Tag, width: int) -> list[list[tuple[Tag, list[str]]]]:
    """The rows that stand under a bar of column names, up to the next bar, from the nearest element that has them:
    one list for each part of the comparison. Empty unless they are plainly the rows of one comparison."""
    scope = names
    for _ in range(_CLIMB):
        if scope.parent is None or scope.name in ("body", "main"):
            break
        scope = scope.parent
        inside = {id(t) for t in scope.find_all(True)}
        found: list[tuple[Tag, list[str]]] = []
        for tag in names.find_all_next(True):
            if id(tag) not in inside:
                break
            if any(p is names for p in tag.parents) or any(p is row for row, _ in found for p in tag.parents):
                continue
            cells = _row(tag)
            if cells is None or not any(cells[1:]):
                continue
            if _names(tag) is not None:
                break
            if len(cells) == width and cells[0] and tag.find(_HEADING_NAMES) is None:
                found.append((tag, cells))
        runs: list[list[tuple[Tag, list[str]]]] = []
        for row in found:
            if runs and row[0].find_previous_sibling(True) is runs[-1][-1][0]:
                runs[-1].append(row)
            else:
                runs.append([row])
        if (
            len(found) >= _MIN_ROWS
            and len({_build(row) for row, _ in found}) == 1
            and all(len(run) >= _MIN_RUN and len({c[0] for _, c in run}) == len(run) for run in runs)
        ):
            return runs
    return []


def _write_drawn_tables(soup: BeautifulSoup, root: Tag) -> None:
    for tag in root.find_all(["div", "section"]):
        if tag.decomposed or tag.parent is None or tag.find_parent(_NO_TABLE_IN) is not None:
            continue
        names = _names(tag)
        if names is None or not (runs := _rows_under(tag, len(names))):
            continue
        for run in runs:
            run[0][0].insert_before(_table(soup, names, [cells for _, cells in run]))
            for row, _ in run:
                row.decompose()
        tag.decompose()


def _write_role_tables(soup: BeautifulSoup, root: Tag) -> None:
    for tag in root.find_all(role=_TABLE_ROLES):
        if tag.decomposed or tag.name == "table" or tag.find("table") or tag.find_parent(_NO_TABLE_IN) is not None:
            continue
        rows = [
            [c for c in row.find_all(role=_CELL_ROLES) if c.find_parent(role="row") is row]
            for row in tag.find_all(role="row")
            if row.find_parent(role=_TABLE_ROLES) is tag
        ]
        rows = [cells for cells in rows if cells]
        said = [[_cell(c) for c in cells] for cells in rows]
        if len(rows) < 2 or _text(tag).split() != " ".join(" ".join(_text(c) for c in cells) for cells in rows).split():
            # Words outside the cells would be lost.
            continue
        headed = all(c.get("role") == "columnheader" for c in rows[0])
        table = _table(soup, said[0], said[1:])
        if not headed:
            for cell in table.find_all("th"):
                cell.name = "td"
        tag.replace_with(table)


def _write_icons(root: Tag) -> None:
    for cell in root.find_all("td"):
        if not _text(cell) and (said := _icon(cell)):
            cell.append(said)


def _drop_narrow_copies(root: Tag) -> None:
    for tag in root.find_all(class_=True):
        if tag.decomposed or tag.parent is None:
            continue
        for narrow, hidden, shown in _NARROW_ONLY:
            starts = [shown.format(m[1]) for c in _classes(tag) if (m := narrow.fullmatch(c))]
            if not starts:
                continue
            wide = [
                t
                for t in _children(tag.parent)
                if t is not tag and hidden in _classes(t) and any(c.startswith(s) for s in starts for c in _classes(t))
            ]
            if wide and set(_text(tag).split()) <= {w for t in wide for w in _text(t).split()}:
                tag.decompose()
                break


# An object in the data a page publishes for search engines: the keys read here, each checked where it is read.
_Published = TypedDict(
    "_Published",
    {"@type": object, "mainEntity": object, "acceptedAnswer": object, "name": object, "text": object},
    total=False,
)


def _objects(value: object) -> Iterator[_Published]:
    """Every object in a page's data, however it is nested."""
    if isinstance(value, dict):
        held = cast(_Published, value)
        yield held
        for inner in held.values():
            yield from _objects(inner)
    elif isinstance(value, list):
        for inner in cast(list[object], value):
            yield from _objects(inner)


def _is(thing: _Published, kind: str) -> bool:
    said = thing.get("@type")
    return kind in said if isinstance(said, list) else said == kind


def _published_answers(soup: BeautifulSoup) -> dict[str, str]:
    """Question to answer, from the FAQ data a page publishes for search engines (schema.org FAQPage)."""
    out: dict[str, str] = {}
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data: object = json.loads(script.string or "")
        except (ValueError, RecursionError):
            continue
        for page in (o for o in _objects(data) if _is(o, "FAQPage")):
            for asked in (o for o in _objects(page.get("mainEntity")) if _is(o, "Question")):
                answers = [str(a.get("text") or "") for a in _objects(asked.get("acceptedAnswer"))]
                question = _text(BeautifulSoup(str(asked.get("name") or ""), "html.parser"))
                answer = _text(BeautifulSoup(next((a for a in answers if a.strip()), ""), "html.parser"))
                if question and answer:
                    out.setdefault(question, answer)
    return out


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _write_answers(soup: BeautifulSoup, root: Tag, answers: dict[str, str]) -> None:
    """Writes the answers the body does not hold. One it holds is left where and as the page shows it, and its
    question is kept as words when it is the label of the button that opens it."""
    for part in (body := BeautifulSoup(str(root), "html.parser")).find_all(["script", "style", "template"]):
        part.decompose()
    held = _plain(body.get_text(" "))
    missing = {q: a for q, a in answers.items() if _plain(a) not in held}
    longest = max(map(len, answers))
    # The outermost element that says exactly the question, so its heading and button go with it.
    shown: dict[str, Tag] = {}
    for tag in root.find_all(True):
        if tag.name not in ("script", "style", "template") and len(text := _text(tag)) <= longest and text in answers:
            shown.setdefault(text, tag)
    headings: dict[str, Tag] = {}
    for question, place in shown.items():
        heading = place if place.name in _HEADING_NAMES else place.find(_HEADING_NAMES)
        if isinstance(heading, Tag):
            headings[question] = heading
        if place.find("button") is not None:
            headings.get(question, place).string = question
    end = root.find("main") or root
    for question, answer in missing.items():
        both = soup.new_tag("p")
        place = shown.get(question)
        both.string = answer if question in headings else f"{question} {answer}"
        if place is None:
            end.append(both)
        elif question in headings:
            place.insert_after(both)
        else:
            place.replace_with(both)


def write_out(soup: BeautifulSoup, root: Tag) -> None:
    """Rewrites `root` in place. Run while scripts and icons are still in the page: both are read here."""
    if answers := _published_answers(soup):
        _write_answers(soup, root, answers)
    _drop_narrow_copies(root)
    _write_icons(root)
    _write_role_tables(soup, root)
    _write_drawn_tables(soup, root)
