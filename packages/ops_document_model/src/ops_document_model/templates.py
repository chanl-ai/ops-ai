# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Templates of written documents: what one holds, and the body a new document is made from.

Templates are data that teams hold; none is named here. `checked` is what every stored template passes, so it holds
no picture, no value, nothing of where a part came from, and no key it does not know."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, JsonValue, ValidationError

from ops_contracts import pieces as p
from ops_contracts.facts import named as names_in
from ops_contracts.wire import ReplyShape, WireModel
from ops_document_model import places

NOTE_ID = "note"
PLACE_MAX = 200
# How much is shown on each side of a value found in a long passage.
_AROUND = 60
# A place is one line in square brackets that fills no fact and reads as no link.
_PLACE = re.compile(r"\[[^\[\]{}\n]+\]")
_PICTURES = {"pictureFileId", "logoFileId", "fileId"}
# What stands in a table's cell once its figure is taken out, and the letters a figure may have beside it.
EMPTIED = "[amount]"
_UNIT = re.compile(r"\b[A-Z]{3}\b|(?<=\d)\s?(?i:k|m|bn|x)\b")

_Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_Label = Annotated[str, Field(min_length=1, max_length=p.FACT_LABEL_MAX, pattern=r"^[^\x00-\x1f\x7f]*$")]
_Hint = Annotated[str, Field(max_length=p.FACT_HINT_MAX, pattern=r"^[^\x00-\x1f\x7f]*$")]


class Part(WireModel):
    """A part, and the name it has inside the template only."""

    key: _Id
    piece: p.Piece


class Need(WireModel):
    """A fact a document made from the template asks for. It has no place for a value."""

    name: str = Field(pattern=f"^{p.FACT_NAME}$")
    label: _Label
    type: str = "text"
    required: bool = False
    hint: _Hint | None = None
    options: list[_Label] | None = Field(default=None, max_length=p.FACT_OPTIONS_MAX)
    date_order: str | None = None


class Option(WireModel):
    """A passage a person may leave out."""

    id: _Id
    label: _Label
    hint: _Hint | None = None
    on: bool
    parts: list[_Id] = Field(min_length=1)


class Template(WireModel):
    id: str = Field(pattern=r"^tpl_[A-Za-z0-9_-]{1,60}$")
    version: int = Field(ge=0)
    kind: Literal["document", "deck"]
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(max_length=1000)
    parts: list[Part] = Field(min_length=1)
    page: p.PageChange | None = None
    theme: p.ThemeChange | None = None
    needs: list[Need] = Field(default_factory=list[Need], max_length=p.FACTS_MAX)
    options: list[Option] = Field(default_factory=list[Option])


class TemplateRefused(ValueError):
    """What a template or a request to compose one holds that it cannot: `field`, and why."""

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"{field}: {reason}")
        self.field, self.reason = field, reason


def _zones(page: p.PageChange) -> Iterator[tuple[str, p.Zone]]:
    named = (("header", page.header), ("firstHeader", page.first_header))
    for name, zone in (*named, ("footer", page.footer), ("firstFooter", page.first_footer)):
        if zone is not None:
            yield name, zone


def _refuse_private(part: Part) -> None:
    field = f"parts.{part.key}"
    for piece in places.flat([part.piece]):
        if isinstance(piece, p.Image) or _PICTURES & {
            key for key, value in piece.model_dump(by_alias=True).items() if value is not None
        }:
            raise TemplateRefused(field, "a template holds no picture")
        if piece.id is not None or piece.parent is not None or piece.column is not None:
            raise TemplateRefused(field, "a part is named by its key only")
        if piece.origin is not None:
            raise TemplateRefused(field, "a template keeps nothing of where a part came from")
        for entry in piece.to_confirm or []:
            if len(entry) > PLACE_MAX or not _PLACE.fullmatch(entry):
                raise TemplateRefused(field, "a place is one short line in square brackets")


def checked(sent: Mapping[str, JsonValue]) -> Template:
    """The template this makes, or the first thing wrong with it."""
    try:
        template = Template.model_validate(dict(sent))
    except ValidationError as error:
        first = error.errors()[0]
        raise TemplateRefused(".".join(str(x) for x in first["loc"])[:200], str(first["msg"])) from None
    keys = [part.key for part in template.parts]
    if len(set(keys)) != len(keys):
        raise TemplateRefused("parts", "each key names one part")
    for part in template.parts:
        _refuse_private(part)
    asked = [need.name for need in template.needs]
    if len(set(asked)) != len(asked):
        raise TemplateRefused("needs", "each name is one fact")
    ids = [option.id for option in template.options]
    if len(set(ids)) != len(ids):
        raise TemplateRefused("options", "each id names one passage")
    for option in template.options:
        if unknown := set(option.parts) - set(keys):
            raise TemplateRefused("options", f"no part has the key {sorted(unknown)[0]}")
    for name, zone in _zones(template.page) if template.page else ():
        if zone.pictures():
            raise TemplateRefused(f"page.{name}", "a template holds no picture")
    return template


class TypedValue(ReplyShape):
    """A fact's value that a document also holds as plain words, so a template made from it would too. `piece_id` is
    the part, `page` for a header or footer, or null for a fact's own label or hint."""

    name: str
    label: str
    words: str
    piece_id: str | None


@dataclass(frozen=True)
class Snapshot:
    """A document as a template says it, without a name, and the values of its facts still typed in what is kept."""

    body: dict[str, JsonValue]
    typed: list[TypedValue]


def _is_figure(cell: str) -> bool:
    """Whether the cell says a number, a date in numbers or an amount with its unit, and nothing in words."""
    said = _UNIT.sub("", places.masked(cell)[1])
    return any(x.isdigit() for x in said) and not any(x.isalpha() or x in "[\0" for x in said)


def _emptied(piece: p.Piece) -> p.Piece:
    """A table with a place where each figure stood. The first cell of a row is its name and stays."""
    if not isinstance(piece, p.Table):
        return piece
    rows = [[*row[:1], *(EMPTIED if _is_figure(cell) else cell for cell in row[1:])] for row in piece.rows]
    if rows == piece.rows:
        return piece
    entries = piece.to_confirm or []
    marked = entries if EMPTIED in entries else [*entries, EMPTIED]
    return piece.model_copy(update={"rows": rows, "to_confirm": marked})


def _bare(piece: p.Piece) -> p.Piece:
    """The part without its id, where it came from, its pictures and its figures."""
    kept = [x for x in places.standing(piece) if len(x) <= PLACE_MAX and _PLACE.fullmatch(x)]
    nothing = {"id": None, "parent": None, "column": None, "origin": None}
    out = piece.model_copy(update={**nothing, "to_confirm": kept or None})
    if isinstance(out, p.Cover):
        return out.model_copy(update={"picture_file_id": None, "logo_file_id": None})
    if isinstance(out, p.Chart):
        # A chart always has a series, so its names stay and a new document says which figures it wants.
        series = [s.model_copy(update={"values": []}) for s in out.series]
        return out.model_copy(update={"categories": [], "series": series, "target": None})
    return out


def _nested(pieces: Sequence[p.Piece]) -> Iterator[p.Piece]:
    """The parts bare, what stands in columns inside its columns part again. Columns left with nothing go."""
    for piece in pieces:
        if piece.parent is not None:
            continue
        if not isinstance(piece, p.Columns):
            yield _bare(piece)
            continue
        inside = [x for x in pieces if x.parent == piece.id]
        count = len(piece.attrs.widths) if piece.attrs else max([2, *(1 + (x.column or 0) for x in inside)])
        columns = [[_bare(x) for x in inside if x.column == n] for n in range(count)]
        if any(columns):
            yield _bare(piece).model_copy(update={"parts": columns})


def _unpictured(zone: p.Zone | None) -> p.Zone | None:
    def lines(side: list[list[p.ZoneRun]]) -> list[list[p.ZoneRun]]:
        left: list[list[p.ZoneRun]] = [[x for x in line if not isinstance(x, p.ZonePicture)] for line in side]
        return [line for line, was in zip(left, side, strict=True) if line or not was]

    return None if zone is None else p.Zone(left=lines(zone.left), center=lines(zone.center), right=lines(zone.right))


def _finder(value: str) -> re.Pattern[str] | None:
    """Finds the value as words of their own: `$480,000` also where it is typed `480,000`, and 7 not in 7.25."""
    words = re.sub(r"^\W+|\W+$", "", value).split()
    if not words:
        return None
    said = r"\s+".join(re.escape(x) for x in words)
    return re.compile(rf"(?<!\w)(?<!\d[.,]){said}(?!\w|[.,]\d)", re.IGNORECASE)


def _still_typed(
    pieces: Sequence[p.Piece], page: p.PageSettings | None, facts: Mapping[str, p.Fact]
) -> Iterator[TypedValue]:
    """Each fact once a part, in page order. The value of a choice is one of its options, which the template keeps."""
    finders = {
        name: found for name, fact in facts.items() if not fact.options and (found := _finder(fact.value)) is not None
    }
    read: list[tuple[str | None, list[tuple[str, str]]]] = [(x.id, places.typed(x)) for x in pieces]
    if page is not None:
        zones = [zone for _, zone in _zones(p.PageChange.model_validate(_dumped(page)))]
        lines = [line for zone in zones for line in (*zone.left, *zone.center, *zone.right)]
        said = ["".join(run.text for run in line if isinstance(run, p.ZoneText)) for line in lines]
        read.append(("page", [places.masked(text) for text in said]))
    asked = [x for fact in facts.values() for x in (fact.label, fact.hint, *(fact.options or [])) if x]
    read.append((None, [(x, x) for x in asked]))
    for piece_id, strings in read:
        for name, finder in finders.items():
            for text, plain in strings:
                if at := finder.search(plain):
                    words = text[max(0, at.start() - _AROUND) : at.end() + _AROUND].strip()
                    yield TypedValue(name=name, label=facts[name].label or name, words=words, piece_id=piece_id)
                    break


def snapshot(
    kind: p.ItemKind,
    pieces: Sequence[p.Piece],
    *,
    page: p.PageSettings | None,
    theme: Mapping[str, JsonValue] | None,
    facts: Mapping[str, p.Fact],
) -> Snapshot:
    """What a template takes of a document: its parts, page and look, and its facts as questions. The values of the
    facts, every picture, the figures of its charts and tables and the note stay behind. Words typed by hand are
    kept as they are, in a table too."""
    if kind != "document":
        raise TemplateRefused("kind", "only a document can be saved as a template")
    held = [_emptied(x) for x in pieces if not isinstance(x, p.Image) and not places.is_note(x)]
    parts = list(_nested(held))
    if not parts:
        raise TemplateRefused("parts", "nothing is left once the pictures are taken out")
    if page is not None:
        zones = {
            name: _unpictured(getattr(page, name)) for name in ("header", "footer", "first_header", "first_footer")
        }
        page = page.model_copy(update=zones)
    used = names_in(held, page or p.PageSettings())
    # A fact that nothing names and nobody has to give would never be asked for.
    asked = [*used, *(name for name, fact in facts.items() if fact.required and name not in used)]
    needs: list[JsonValue] = []
    for name in asked:
        fact = facts.get(name) or p.Fact()
        asks = {key: said for key, said in _dumped(fact).items() if key != "value"}
        needs.append({**asks, "name": name, "label": fact.label or name})
    body: dict[str, JsonValue] = {
        "kind": kind,
        "parts": [{"key": f"p{n}", "piece": _dumped(part)} for n, part in enumerate(parts, 1)],
        "page": None if page is None else _dumped(page),
        "theme": None if theme is None else dict(theme),
        "needs": needs,
    }
    return Snapshot(body=body, typed=list(_still_typed(held, page, facts)))


def _dumped(value: WireModel) -> dict[str, JsonValue]:
    return value.model_dump(mode="json", by_alias=True, exclude_none=True)


def note_piece() -> dict[str, JsonValue]:
    return {"kind": "text", "attrs": {"style": "callout"}, "text": places.NOTE}


def _note_at(template: Template, parts: list[Part]) -> int | None:
    """Where the note stands: right after the cover, or first. A deck has none, since the client would see it on a
    slide, and what is left to fill in says the same to its maker."""
    if template.kind == "deck":
        return None
    return 1 if parts and isinstance(parts[0].piece, p.Cover) else 0


def _kept(template: Template, options: Collection[str] | None) -> list[Part]:
    """The parts of a document with these passages kept; None keeps what each option's `on` says."""
    known = {option.id for option in template.options}
    wanted = {o.id for o in template.options if o.on} if options is None else set(options)
    if unknown := wanted - known:
        raise TemplateRefused("options", f"no passage is called {sorted(unknown)[0]}")
    left_out = {key for option in template.options if option.id not in wanted for key in option.parts}
    return [part for part in template.parts if part.key not in left_out]


def compose(
    template: Template,
    *,
    options: Collection[str] | None = None,
    fields: Mapping[str, str] | None = None,
    title: str | None = None,
) -> dict[str, JsonValue]:
    """The body a document is made from: the kept parts, with the note in a document, and the page, the look and the
    facts as operations. A fact is asked for when a kept part or running line names it, when it is required, or when
    given."""
    kept = _kept(template, options)
    given = dict(fields or {})
    needs = {need.name: need for need in template.needs}
    if unknown := set(given) - set(needs):
        raise TemplateRefused(f"fields.{sorted(unknown)[0]}", "the template asks for no fact of that name")
    pieces: list[JsonValue] = [_dumped(part.piece) for part in kept]
    if (at := _note_at(template, kept)) is not None:
        pieces.insert(at, note_piece())
    page = _dumped(template.page) if template.page else {}
    named = set(names_in([part.piece for part in kept], p.PageSettings.model_validate(page)))
    ops: list[JsonValue] = []
    if template.page:
        ops.append({"op": "setPage", "page": page})
    if template.theme:
        ops.append({"op": "setTheme", "theme": _dumped(template.theme)})
    for need in template.needs:
        if not (need.required or need.name in named or need.name in given):
            continue
        op: dict[str, JsonValue] = {"op": "setField", **_dumped(need), "value": given.get(need.name, "")}
        try:
            p.OPERATION.validate_python(op)
        except ValidationError as error:
            raise TemplateRefused(f"fields.{need.name}", str(error.errors()[0]["msg"])) from None
        ops.append(op)
    return {
        "kind": template.kind,
        "title": template.name if title is None else title,
        "typeId": template.id,
        "typeVersion": template.version,
        "pieces": pieces,
        "ops": ops,
    }


def shown(template: Template) -> list[dict[str, JsonValue]]:
    """Every part as a read of a document gives them, a document's note among them, so a choice can be previewed: a part
    has its key as its id, one of a passage that may be left out names the option, and what stands in columns says
    where."""
    optional = {key: option.id for option in template.options for key in option.parts}
    out: list[dict[str, JsonValue]] = []
    for part in template.parts:
        said: dict[str, JsonValue] = {"option": optional[part.key]} if part.key in optional else {}
        held = _dumped(part.piece)
        held.pop("parts", None)
        out.append({**held, "id": part.key, **said})
        if isinstance(part.piece, p.Columns):
            for i, column in enumerate(part.piece.parts or []):
                for n, inner in enumerate(column):
                    where: dict[str, JsonValue] = {"parent": part.key, "column": i, "id": f"{part.key}-{i}-{n}"}
                    out.append({**_dumped(inner), **where, **said})
    if (at := _note_at(template, template.parts)) is not None:
        out.insert(at, {**note_piece(), "id": NOTE_ID})
    return out
