# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Slides: what a slide may hold in each layout, and a document as slides.

`slides_of` knows kinds of parts and headings, and no template: one slide for each thing a section shows, with the
section's whole text in the speaker notes. What is too long for one slide goes on over more, so no row is dropped."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from ops_contracts import pieces as p
from ops_document_model import places
from ops_document_model.marks import Field as FactName
from ops_document_model.marks import runs
from ops_document_model.slide_layouts import Slot, layouts

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_MARKS = re.compile(r"[\\*_\[\]{]")


@dataclass(frozen=True)
class SlideDraft:
    layout: str
    # Slot to what stands in it, the title among them.
    parts: Mapping[str, p.Piece]
    notes: str = field(default="")


def _sizes(part: p.Piece) -> dict[str, int]:
    if isinstance(part, p.Bullets | p.Figures):
        return {"items": len(part.items)}
    if isinstance(part, p.Facts):
        return {"rows": len(part.rows)}
    if isinstance(part, p.Table):
        return {"rows": len(part.rows), "columns": len(part.columns)}
    if isinstance(part, p.Chart):
        return {"categories": len(part.categories), "series": len(part.series)}
    return {}


def _over(slot: Slot, part: p.Piece) -> str | None:
    """Why the part may not stand in the slot."""
    if part.kind not in slot.kinds:
        return f"takes {', '.join(slot.kinds)}, not {part.kind}"
    for what, size in _sizes(part).items():
        most: int | None = getattr(slot, what)
        if most is not None and size > most:
            return f"holds at most {most} {what}, not {size}"
    return None


def problem(layout: str, parts: Mapping[str, p.Piece]) -> tuple[str, str] | None:
    """The first thing a slide holds that its layout does not take: where, and why. An empty slot is allowed."""
    held = layouts().get(layout)
    if held is None:
        return "layout", f"there is no layout {layout}"
    for name, part in parts.items():
        slot = held.slot(name)
        if slot is None:
            return name, f"the layout {layout} has no place {name}"
        if why := _over(slot, part):
            return name, why
    return None


def refusal(slide: p.Slide) -> tuple[str, str] | None:
    """Why a slide may not be stored: the field, and the reason. A slide none of whose parts names a place was made
    before parts had places, and is kept as it is."""
    if not any(part.slot for part in slide.elements):
        return None
    parts: dict[str, p.Piece] = {}
    for part in slide.elements:
        if part.slot is None:
            return "slot", f"a {part.kind} on this slide names no slot"
        if part.slot in parts:
            return "slot", f"two parts stand in {part.slot}"
        parts[part.slot] = part
    if (found := problem(slide.layout, parts)) is None:
        return None
    name, why = found
    return ("layout", why) if name == "layout" else ("slot", f"{name}: {why}")


def _most(layout: str, slot: str, what: str) -> int:
    found = layouts()[layout].slot(slot)
    most = getattr(found, what)
    assert isinstance(most, int), f"{layout}.{slot} has no limit on {what}"
    return most


# ── words ──


def _bare(text: str) -> str:
    """The words a reader sees, written so that they read the same again, with every fact still named."""
    spans = [words for words, *_ in runs(text)]
    joined = "".join(spans)
    if [words for words, *_ in runs(joined)] == [joined]:
        return joined
    return "".join(words if isinstance(words, FactName) else _MARKS.sub(r"\\\g<0>", words) for words in spans)


def _shorter(text: str, most: int) -> str:
    """The text as written when it is short enough, otherwise its first whole sentences. One sentence is never cut."""
    if len(text) <= most:
        return text
    bare = _bare(text)
    ends = [m.start() for m in _SENTENCE.finditer(bare)]
    fitting = [end for end in ends if end <= most]
    return bare if len(bare) <= most or not ends else bare[: fitting[-1] if fitting else ends[0]]


def _marked[T: p.Piece](part: T, sources: Sequence[p.Piece]) -> T:
    """The part with the places to fill in of its sources that it still shows."""
    entries = [entry for source in sources for entry in source.to_confirm or []]
    held = part.model_copy(update={"to_confirm": entries})
    return part.model_copy(update={"to_confirm": places.standing(held) or None})


def _text(words: str, sources: Sequence[p.Piece], attrs: p.TextAttrs | None = None) -> p.Text:
    return _marked(p.Text(kind="text", text=words, attrs=attrs), sources)


def _lead(texts: Sequence[p.Text], layout: str, slot: str) -> p.Text | None:
    if not texts:
        return None
    found = layouts()[layout].slot(slot)
    assert found is not None and found.length is not None
    return _text(_shorter(texts[0].text, found.length), texts[:1], texts[0].attrs)


# ── parts that are too long for one slide ──


def _chunks[T](items: Sequence[T], most: int) -> list[list[T]]:
    """`items` in as few runs as fit, of about one length, so that no slide is left with a single row."""
    count = max(1, -(-len(items) // most))
    size = max(1, -(-len(items) // count))
    return [list(items[at : at + size]) for at in range(0, len(items), size)] or [[]]


def _tables(table: p.Table, rows: int, columns: int) -> list[p.Table]:
    """The table cut into ones of at most `rows` by `columns`, each with its headings and its first column."""
    attrs = table.attrs or p.TableAttrs()
    rest = _chunks(range(1, len(table.columns)), columns - 1) if len(table.columns) > columns else None
    out: list[p.Table] = []
    for held in rest or [list(range(1, len(table.columns)))]:
        kept = [0, *held]
        parts = _chunks(table.rows, rows)
        for n, part in enumerate(parts):
            look = attrs.model_copy(
                update={
                    "column_widths": None if rest else attrs.column_widths,
                    "align": [attrs.align[c] for c in kept] if attrs.align else None,
                    # The total stands in the last row of the whole table only.
                    "total_row": attrs.total_row if n == len(parts) - 1 else None,
                }
            )
            cut = table.model_copy(
                update={
                    "columns": [table.columns[c] for c in kept],
                    "rows": [[row[c] for c in kept] for row in part],
                    "attrs": look,
                }
            )
            out.append(_marked(cut, [table]))
    return out


def _numbers(chart: p.Chart) -> p.Table:
    """The chart's values as a table, for a chart with more of them than a slide can draw."""
    sides: list[p.Align] = ["left", *["right" for _ in chart.series]]
    below = " ".join(words for words in (chart.unit, chart.source_note) if words)
    return p.Table(
        kind="table",
        title=chart.title,
        columns=["", *[s.name for s in chart.series]],
        rows=[[name, *[f"{s.values[n]:,}" for s in chart.series]] for n, name in enumerate(chart.categories)],
        attrs=p.TableAttrs(align=sides),
        source_note=below[:300] or None,
    )


def _lists(bullets: p.Bullets, most: int) -> list[p.Bullets]:
    levels = (bullets.attrs.levels if bullets.attrs else None) or [0] * len(bullets.items)
    levels = [*levels, *[0] * (len(bullets.items) - len(levels))][: len(bullets.items)]
    out: list[p.Bullets] = []
    counted = 0
    for held in _chunks(range(len(bullets.items)), most):
        items = [bullets.items[n] for n in held]
        # A list starts counting at one wherever it is drawn, so one that goes on carries its numbers as words.
        goes_on = bullets.ordered and counted > 0
        if goes_on:
            for at, n in enumerate(held):
                if levels[n] == 0:
                    counted += 1
                    items[at] = f"{counted}. {items[at]}"
        else:
            counted = sum(levels[n] == 0 for n in held)
        attrs = p.ListAttrs(levels=[levels[n] for n in held]) if any(levels) else None
        cut = bullets.model_copy(update={"items": items, "ordered": bullets.ordered and not goes_on, "attrs": attrs})
        out.append(_marked(cut, [bullets]))
    return out


# ── the document ──


@dataclass
class _Section:
    title: str
    body: list[p.Piece]


def _loose[T: p.Piece](part: T) -> T:
    """The part as one of its own: not the document's, and in no column."""
    return part.model_copy(update={"id": None, "parent": None, "column": None})


def _sections(title: str, pieces: Sequence[p.Piece]) -> list[_Section]:
    out = [_Section(title, [])]
    for part in pieces:
        if part.parent or isinstance(part, p.Cover | p.PageBreak) or places.is_note(part):
            continue
        if isinstance(part, p.Heading):
            out.append(_Section(part.text, []))
        else:
            out[-1].body.append(part)
    return out


def _within(columns: p.Columns, pieces: Sequence[p.Piece]) -> list[p.Piece]:
    if columns.parts:
        return [part for column in columns.parts for part in column]
    return sorted((x for x in pieces if x.parent and x.parent == columns.id), key=lambda x: x.column or 0)


def _is_callout(part: p.Piece) -> bool:
    return isinstance(part, p.Text) and part.attrs is not None and part.attrs.style == "callout"


def _heading(words: str) -> p.Heading:
    return p.Heading(kind="heading", level=1, text=words)


def _slide(layout: str, title: str, parts: Mapping[str, p.Piece | None]) -> SlideDraft:
    held = {name: _loose(part) for name, part in parts.items() if part is not None}
    return SlideDraft(layout, {"title": _heading(title), **held})


def _over_slides(layout: str, slot: str, title: str, held: Sequence[p.Piece]) -> Iterator[SlideDraft]:
    for n, part in enumerate(held, 1):
        yield _slide(layout, f"{title} ({n}/{len(held)})" if len(held) > 1 else title, {slot: part})


def _shown(title: str, part: p.Piece, lead: Sequence[p.Text], callout: p.Text | None) -> Iterator[SlideDraft]:
    """The slides of one part. `lead` and `callout` are the section's words, given with its first part only."""
    if isinstance(part, p.Chart) and _over(_slot("chartMessage", "chart"), part):
        part = _numbers(part)
    if isinstance(part, p.Chart):
        side = callout or _lead(lead, "chartMessage", "side")
        yield _slide("chartMessage", title, {"chart": part, "side": side})
    elif isinstance(part, p.Figures):
        message = _lead(lead, "bigFigures", "message") or callout
        yield _slide("bigFigures", title, {"figures": part, "message": message})
    elif isinstance(part, p.Facts):
        if callout is not None and _over(_slot("twoColumns", "left"), part) is None:
            yield _slide("twoColumns", title, {"left": part, "right": callout})
            return
        cut = _chunks(part.rows, _most("table", "table", "rows"))
        held = [_marked(part.model_copy(update={"rows": rows}), [part]) for rows in cut]
        yield from _over_slides("table", "table", title, held)
    elif isinstance(part, p.Table):
        if part.title == title:
            part = part.model_copy(update={"title": None})
        limits = _most("table", "table", "rows"), _most("table", "table", "columns")
        yield from _over_slides("table", "table", title, _tables(part, *limits))
    elif isinstance(part, p.Bullets):
        made = list(_over_slides("message", "points", title, _lists(part, _most("message", "points", "items"))))
        side = callout or _lead(lead, "message", "side")
        yield SlideDraft("message", {**made[0].parts, **({"side": _loose(side)} if side else {})})
        yield from made[1:]
    elif isinstance(part, p.Image):
        caption = part.attrs.caption if part.attrs else None
        yield _slide("picture", title, {"picture": part, "caption": _text(caption, []) if caption else None})


def _slot(layout: str, name: str) -> Slot:
    found = layouts()[layout].slot(name)
    assert found is not None, f"{layout} has no slot {name}"
    return found


def _named(part: p.Piece, otherwise: str) -> str:
    return (part.title if isinstance(part, p.Table | p.Chart) else None) or otherwise


def _pair(held: Sequence[p.Piece]) -> bool:
    return len(held) == 2 and all(_over(_slot("twoColumns", "left"), part) is None for part in held)


def _of_section(section: _Section, pieces: Sequence[p.Piece]) -> list[SlideDraft]:
    texts: list[p.Text] = []
    callouts: list[p.Text] = []
    # Each entry is what one slide starts from: a part, or two that stood side by side.
    shown: list[list[p.Piece]] = []
    signed = False
    for part in section.body:
        side_by_side: list[p.Piece] = []
        for one in _within(part, pieces) if isinstance(part, p.Columns) else [part]:
            if isinstance(one, p.Text):
                (callouts if _is_callout(one) else texts).append(one)
            elif isinstance(one, p.Heading):
                texts.append(p.Text(kind="text", text=one.text))
            elif isinstance(one, p.Signature):
                signed = True
            elif isinstance(part, p.Columns):
                side_by_side.append(one)
            else:
                shown.append([one])
        shown += [side_by_side] if _pair(side_by_side) else [[one] for one in side_by_side]
    out: list[SlideDraft] = []
    for n, held in enumerate(shown):
        # The section's heading names its first slide. A later one goes by its own title.
        title = section.title if n == 0 else _named(held[0], section.title)
        if len(held) == 2:
            out.append(_slide("twoColumns", title, {"left": held[0], "right": held[1]}))
        else:
            out += _shown(title, held[0], texts if n == 0 else [], callouts[0] if n == 0 and callouts else None)
    if signed:
        message, contact = _lead(texts, "closing", "message"), callouts[-1] if callouts else None
        if contact is not None:
            contact = contact.model_copy(update={"attrs": None})
        out.append(_slide("closing", section.title, {"message": message, "contact": contact}))
    elif not shown and (texts or callouts):
        points = [_shorter(text.text, 1) for text in texts]
        held = p.Bullets(kind="list", ordered=False, items=points)
        cut = _lists(_marked(held, texts), _most("message", "points", "items")) if points else []
        out += _over_slides("message", "points", section.title, cut)
        if callouts:
            first = out[0].parts if out else {"title": _heading(section.title)}
            out[:1] = [SlideDraft("message", {**first, "side": _loose(callouts[0])})]
    if out:
        words = "\n\n".join(_bare(text.text) for text in (*texts, *callouts))
        out[0] = SlideDraft(out[0].layout, out[0].parts, _shorter(words, p.NOTES_MAX)[: p.NOTES_MAX])
    return out


def _opening(title: str, pieces: Sequence[p.Piece]) -> SlideDraft:
    cover = next((part for part in pieces if isinstance(part, p.Cover)), None)
    if cover is None:
        return _slide("title", title, {})
    said = {
        "label": None if cover.label == cover.title else cover.label,
        "subtitle": cover.subtitle,
        # The first two facts that the slide does not already say.
        "details": "   |   ".join(
            [value.replace("\n", ", ") for _, value in cover.facts or [] if value != cover.subtitle][:2]
        ),
    }
    parts: dict[str, p.Piece | None] = {name: _text(words, [cover]) for name, words in said.items() if words}
    if cover.picture_file_id:
        parts["picture"] = p.Image(kind="image", file_id=cover.picture_file_id, alt="")
    return _slide("title", cover.title, parts)


def _drawn(slide: p.Slide) -> list[SlideDraft]:
    """A deck's own slide. One whose parts name no slot is laid out by what it holds, as a section is, and so is one
    that a newer version stored in a layout, or with a place or a size, that this version does not have."""
    parts = {part.slot: part for part in slide.elements if part.slot}
    if parts and problem(slide.layout, parts) is None:
        return [SlideDraft(slide.layout, parts, slide.notes or "")]
    first = next((part for part in slide.elements if isinstance(part, p.Heading)), None)
    title = first.text if first else ""
    body: list[p.Piece] = [part for part in slide.elements if part is not first]
    out = _of_section(_Section(title, body), body) or [_slide("title", title, {})]
    notes = "\n\n".join(words for words in (slide.notes, out[0].notes) if words)
    return [SlideDraft(out[0].layout, out[0].parts, notes[: p.NOTES_MAX]), *out[1:]]


def as_pieces(title: str, pieces: Sequence[p.Piece]) -> list[p.Slide]:
    """The document as the slides of a deck, each part saying where it stands."""
    out: list[p.Slide] = []
    for draft in slides_of(title, pieces):
        held = [part.model_copy(update={"slot": name}) for name, part in draft.parts.items()]
        out.append(
            p.Slide.model_validate(
                {"kind": "slide", "layout": draft.layout, "elements": held, "notes": draft.notes or None}
            )
        )
    return out


def slides_of(title: str, pieces: Sequence[p.Piece]) -> list[SlideDraft]:
    """The slides of a deck, or a document as slides with a title slide first. A fact stays a fact's name, to be
    filled in when drawn."""
    if own := [part for part in pieces if isinstance(part, p.Slide)]:
        return [draft for slide in own for draft in _drawn(slide)]
    out = [_opening(title, pieces)]
    for section in _sections(title, pieces):
        out += _of_section(section, pieces)
    return out
