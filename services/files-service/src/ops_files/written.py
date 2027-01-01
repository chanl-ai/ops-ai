# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written items: a document, a deck or a sheet made of pieces with lasting ids (ops_contracts.pieces), kept as rows
(store/written.py) beside one `files` row, which has no stored object and by which holds and deletes cover them.

A person typing and an agent save through the same call. An edit names the revision it started from and is applied to
the newest one; it is refused only where a piece it names was written since.

Only a person writes one: signed in, or named by the acting-for token of the service that calls for them. An API key and
a service with nobody behind it are refused. An item is its maker's own: to anyone else it is missing. Text is kept as
given and is made safe by whoever draws it."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Literal, cast, get_args

from pydantic import JsonValue

from ops_access import can
from ops_contracts import pieces as p
from ops_contracts import stored
from ops_contracts.facts import named
from ops_contracts.field_values import normalise
from ops_contracts.theme import look
from ops_document_model.places import to_fill
from ops_document_model.slides import as_pieces
from ops_document_model.templates import Snapshot, snapshot
from ops_files.models import UploadRequest
from ops_files.service import (
    FileMissingError,
    FileRetainedError,
    InvalidUploadError,
    ItemDeletedError,
    check_limits,
    default_class,
    display_name,
)
from ops_files.store import FileRow, NewUpload, RevisionRow, UploadClaim, WrittenStore
from ops_files.store.files import ROWS, WRITTEN_PURPOSE
from ops_files.store.written import Later, Save
from ops_files.tenant_files import LEVELS, IdempotencyConflictError, TenantFiles, Who
from ops_files.written_edits import (
    Edited,
    apply,
    at,
    check_cover,
    check_kind,
    check_slide,
    collisions,
    numbered,
    parse_operations,
    parse_piece,
    parts,
    refused,
    unfolded,
)
from ops_files.written_edits import (
    places as places_of,
)
from ops_files.written_limit import added_by, outside, refusal
from ops_files.written_models import (
    MAX_PARTS,
    Allowed,
    FieldInfo,
    ListCan,
    PageChoices,
    Span,
    StaleDetails,
    WrittenCan,
    WrittenChanges,
    WrittenDeleted,
    WrittenEdited,
    WrittenEditIn,
    WrittenIn,
    WrittenItem,
    WrittenList,
    WrittenSource,
    WrittenSourceIn,
    WrittenSummary,
    WrittenUndeleted,
    without_nul,
)
from ops_files.written_preview import preview
from ops_identity import Principal
from ops_service_kit.errors import Conflict, Forbidden, NotFound, Unprocessable
from ops_service_kit.http import Json, Pagination
from ops_service_kit.listing import ListParams
from ops_store import isolation

MIME = "application/json"
# One item's parts, as JSON.
MAX_ITEM_BYTES = 2 * 1024 * 1024
# How long a deleted item can be brought back.
DELETED_KEPT = timedelta(days=30)
# Writers that keep committing between a compose and its commit.
_ATTEMPTS = 10
# Across all of an item's pieces.
MAX_SOURCES = 200
PAGE_CHOICES = PageChoices(
    sizes=list(get_args(p.PageSize)),
    orientations=list(get_args(p.Orientation)),
    margins=Span(min=p.MARGIN_MIN, max=p.MARGIN_MAX),
    text_max=p.RUNNING_TEXT_MAX,
    defaults=p.PageSettings(),
)


def _allows(who: Who, action: str, area: str = "written") -> bool:
    """Whether the person's role lets them `action` their own documents, or what else `area` names."""
    if who.person is None:
        return False
    try:
        can(who.person, area, action, team=who.team, what="documents")
    except Forbidden:
        return False
    return True


def may_publish(who: Who) -> Allowed:
    """Whether the reader may add, change and delete the team's templates."""
    if _allows(who, "create") and _allows(who, "publish", "documents"):
        return Allowed(ok=True, code=None, reason=None)
    return Allowed(ok=False, code="role_required", reason="Your role cannot add or change templates.")


def _can(who: Who, kind: str, *, held: bool = False) -> WrittenCan:
    """What the reader may do with their own item. The actions that are not built yet say so."""
    edits = _allows(who, "edit")
    edit = Allowed(ok=edits, code=None if edits else "role_required", reason=None if edits else "You can only read it.")
    later = Allowed(ok=False, code="unavailable", reason="This is not built yet.")
    download = later if kind == "sheet" else Allowed(ok=True, code=None, reason=None)
    delete = Allowed(ok=True, code=None, reason=None)
    if held:
        delete = Allowed(ok=False, code="held", reason="This document is under a hold.")
    elif not _allows(who, "delete"):
        delete = Allowed(ok=False, code="role_required", reason="Your role cannot delete documents.")
    template = may_publish(who) if kind == "document" else later
    return WrittenCan(
        edit=edit, ask=edit, rename=later, restore=edit, download=download, delete=delete, save_as_template=template
    )


def _no_version(version: int) -> NotFound:
    missing = NotFound(f"This document has no version {version}.")
    missing.code = "version_not_found"
    return missing


def _now(pieces: Sequence[p.Piece], ids: Sequence[str]) -> list[p.Piece]:
    """The parts of `ids` still in the item, as they read now, each once and in the item's order."""
    stands = places_of(pieces)
    places = [place for i in dict.fromkeys(ids) if (place := stands.get(i))]
    places.sort(key=lambda place: (place.top, -1 if place.element is None else place.element))
    return [at(pieces, place) for place in places]


def _others(later: Sequence[Later], *, upto: int) -> list[str]:
    """The ids saves up to revision `upto` wrote or removed. A mark for something inside a slide or a sheet names that
    slide or sheet."""
    marks = (x for r in later if r.version <= upto for x in r.touched)
    return list(dict.fromkeys(x.partition("/")[0].partition("!")[0] for x in marks))


def _every(
    pieces: Sequence[p.Piece], facts: dict[str, p.Fact], theme: dict[str, JsonValue] | None, *, page: bool
) -> list[str]:
    """Every id an item holds: its parts, its page when one was set, its facts and its look."""
    every = [str(x.id) for x in pieces] + (["page"] if page else [])
    every += [f"field.{name}" for name in facts]
    return every + (["theme"] if theme is not None else [])


type Sources = list[dict[str, JsonValue]]


def _facts(held: dict[str, dict[str, JsonValue]]) -> dict[str, p.Fact]:
    return {name: p.Fact.model_validate(body) for name, body in held.items()}


def _fact_bodies(facts: dict[str, p.Fact]) -> dict[str, dict[str, JsonValue]]:
    return {name: f.model_dump(mode="json", by_alias=True, exclude_none=True) for name, f in facts.items()}


def _fact_part(name: str, fact: p.Fact) -> p.FieldPart:
    return p.FieldPart(id=f"field.{name}", kind="field", value=fact.value, label=fact.label or name, type=fact.type)


def _fact_parts(facts: dict[str, p.Fact], ids: Sequence[str]) -> list[p.FieldPart]:
    """The facts among `ids` still in the item."""
    found = (i.removeprefix("field.") for i in dict.fromkeys(ids) if i.startswith("field."))
    return [_fact_part(name, facts[name]) for name in found if name in facts]


def _look(held: dict[str, JsonValue] | None) -> p.ThemeLook | None:
    return None if held is None else look(held)


def _theme_parts(theme: dict[str, JsonValue] | None, ids: Sequence[str]) -> list[p.ThemePart]:
    if theme is None or "theme" not in ids:
        return []
    return [p.ThemePart(id="theme", kind="theme", theme=look(theme))]


def _field_info(facts: dict[str, p.Fact], pieces: Sequence[p.Piece], page: p.PageSettings) -> dict[str, FieldInfo]:
    """Every name the text uses, in the order met, then the other facts by name."""
    used = dict.fromkeys(named(pieces, page))
    out: dict[str, FieldInfo] = {}
    for name in [*used, *sorted(facts.keys() - used.keys())]:
        fact = facts.get(name) or p.Fact()
        spec = {"type": fact.type, "options": fact.options, "dateOrder": fact.date_order}
        out[name] = FieldInfo(
            label=fact.label or name,
            type=fact.type,
            required=fact.required,
            hint=fact.hint,
            options=fact.options,
            date_order=fact.date_order,
            missing=not fact.value and (name in used or fact.required),
            unread=bool(fact.value) and normalise(spec, fact.value)[0] is None,
        )
    return out


def _compose(
    kind: p.ItemKind,
    title: str,
    pieces: Sequence[p.Piece],
    page: p.PageSettings | None = None,
    *,
    facts: dict[str, p.Fact] | None = None,
    theme: dict[str, JsonValue] | None = None,
    had: Sequence[str] | None = (),
) -> bytes:
    """The item as JSON, for its size and digest; refused above the size an item may have. `had` are the names its
    text had before this save: above the limit a save may keep or drop them and add none. None judges no names, for
    what is only put back."""
    if len(pieces) > MAX_PARTS:
        raise Unprocessable(
            f"This {kind} would hold {len(pieces)} parts and an item holds at most {MAX_PARTS}.", code="item_too_large"
        )
    held = [x.model_dump(mode="json", by_alias=True, exclude_none=True) for x in pieces]
    try:
        whole: Json = {"kind": kind, "title": title, "pieces": cast(JsonValue, held)}
        if page is not None:
            whole["page"] = page.wire()
        if facts:
            whole["fields"] = cast(JsonValue, _fact_bodies(facts))
        if theme:
            whole["theme"] = theme
        data = json.dumps(whole, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise refused("the item", "it holds text that is not valid Unicode") from None
    if len(data) > MAX_ITEM_BYTES:
        raise Unprocessable(
            f"This {kind} would be {(len(data) + 1023) // 1024} KB "
            f"and an item holds at most {MAX_ITEM_BYTES // 1024} KB. Shorten it or split it in two.",
            code="item_too_large",
        )
    names = [] if had is None else named(pieces, page or p.PageSettings())
    if len(names) > p.FACTS_MAX and not set(names) <= set(had or ()):
        raise Unprocessable(
            f"This {kind} would have {len(names)} different names in {{braces}}, and it can have {p.FACTS_MAX}. "
            "Take some braces out, or write the words without them.",
            code="too_many_names",
        )
    return data


def _pictures(pieces: Sequence[p.Piece], page: p.PageSettings | None = None) -> list[str]:
    """The file of every picture in the pieces and in the running heads and feet, each once."""
    found: list[str] = []
    for x in (x for piece in pieces for x in parts(piece)):
        if isinstance(x, p.Image):
            found.append(x.file_id)
        elif isinstance(x, p.Cover):
            found += x.pictures()
    if page is not None:
        # A first page's own zone is kept while it is off, so its picture is held too.
        zones = (page.header, page.footer, page.first_header, page.first_footer)
        found += [f for zone in zones if zone is not None for f in zone.pictures()]
    return list(dict.fromkeys(found))


def _page(held: dict[str, JsonValue] | None) -> p.PageSettings:
    return p.PageSettings() if held is None else p.PageSettings.model_validate(held)


def _shown(page: p.PageSettings) -> p.PageSettings:
    """The settings as answered: a first page that is its own and holds nothing has empty zones, not none."""
    if not page.different_first_page:
        return page
    first = {"first_header": page.first_header or p.Zone(), "first_footer": page.first_footer or p.Zone()}
    return page.model_copy(update=first)


def _page_part(page: p.PageSettings) -> p.PagePart:
    return p.PagePart(id="page", kind="page", page=_shown(page))


def _parts(
    pieces: Sequence[p.Piece],
    page: p.PageSettings,
    facts: dict[str, p.Fact],
    theme: dict[str, JsonValue] | None,
    ids: Sequence[str],
) -> list[p.Part]:
    """What `ids` names as it reads now: parts, the page, facts and the look. An id that names nothing is left out."""
    return [
        *_now(pieces, ids),
        *([_page_part(page)] if "page" in ids else []),
        *_fact_parts(facts, ids),
        *_theme_parts(theme, ids),
    ]


def whole(revision: RevisionRow) -> RevisionRow:
    """The revision, for a save that starts from it or brings it back. Refused where a newer version stored more in it
    than this one reads: the save would lose that, and a slide hidden there would show again."""
    if not stored.read(revision.parts).whole:
        raise Unprocessable(
            f"This {revision.kind} was made in a newer version, so it can be read here but not changed.",
            code="newer_version",
        )
    return revision


def _kept(pieces: Sequence[p.Piece]) -> list[dict[str, JsonValue]]:
    """The pieces as they are stored."""
    return [x.model_dump(mode="json", by_alias=True, exclude_none=True) for x in pieces]


def _dumped(sources: Sequence[WrittenSourceIn]) -> Sources:
    return [s.model_dump(mode="json", by_alias=True, exclude_none=True) for s in sources]


def _sourced(held: Sources, given: Sources | None, changed: Sequence[str], pieces: Sequence[p.Piece]) -> Sources:
    """The item's sources after a call: one entry per source with the pieces it was given for. A call that gives
    sources replaces those of the pieces it wrote; a removed piece is dropped, and a source left with none goes."""
    present = {x.id for piece in pieces for x in parts(piece)}
    written = [c for c in changed if c in present]
    rewritten = set(written)
    out: Sources = []
    for entry in held:
        before = cast(list[str], entry["pieces"])
        ids = [i for i in before if i in present and (given is None or i not in rewritten)]
        if ids or not before:
            out.append({**entry, "pieces": list[JsonValue](ids)})
    for source in given or []:
        same = next((e for e in out if {k: v for k, v in e.items() if k != "pieces"} == source), None)
        if same is None:
            out.append({**source, "pieces": list[JsonValue](written)})
        else:
            same["pieces"] = list[JsonValue](dict.fromkeys([*cast(list[str], same["pieces"]), *written]))
    if len(out) > MAX_SOURCES:
        raise Unprocessable(f"An item holds at most {MAX_SOURCES} sources; this call would make {len(out)}.")
    return out


def _started(body: WrittenIn, pieces: list[p.Piece], source: RevisionRow | None) -> Edited:
    """The item a create starts with: its parts, and the page, look and facts its operations set, over those of the
    document it is made from."""
    ops = parse_operations(body.ops or [])
    for n, op in enumerate(ops):
        if not isinstance(op, p.SetPage | p.SetTheme | p.SetField):
            raise refused(
                f"ops[{n}] ({op.op})", "a new item takes setPage, setTheme and setField; send parts as pieces"
            )
    if source is None:
        return apply(body.kind, pieces, ops, p.PageSettings(), facts={}, theme=None)
    # An empty fact that no slide names would be asked for with no place to show it.
    shown = set(named(pieces, p.PageSettings()))
    facts = {name: fact for name, fact in _facts(source.facts).items() if fact.value or name in shown}
    return apply(body.kind, pieces, ops, p.PageSettings(), facts=facts, theme=source.theme)


def _slides(source: RevisionRow) -> list[p.Piece]:
    out: list[p.Piece] = []
    for slide in as_pieces(source.title, stored.read(source.parts).pieces):
        check_slide(slide, f"slide {len(out) + 1}")
        out.append(numbered(slide))
    return out


def _begun(body: WrittenIn, source: RevisionRow | None = None) -> tuple[list[p.Piece], Edited]:
    """The parts a new item is sent with, each checked and named, and the item they and its operations start."""
    pieces: list[p.Piece] = []
    for n, raw in enumerate(body.pieces):
        piece = parse_piece(raw, f"pieces[{n}]")
        check_kind(body.kind, piece, f"pieces[{n}]")
        if isinstance(piece, p.Slide):
            check_slide(piece, f"pieces[{n}] (slide)")
        first, *inside = unfolded(piece, f"pieces[{n}]")
        # Only a part on a slide stands in a slot.
        pieces += [first.model_copy(update={"slot": None}), *inside]
    check_cover(pieces)
    if source is not None:
        if (body.kind, source.kind) != ("deck", "document"):
            raise refused("fieldsFrom", "only a deck is made from a document", field="fieldsFrom")
        pieces = pieces or _slides(source)
    return pieces, _started(body, pieces, source)


def check_new(body: WrittenIn) -> None:
    """Refuses a body that a create would refuse for what it holds."""
    pieces, done = _begun(body)
    _compose(body.kind, body.title, pieces, done.page, facts=done.facts, theme=done.theme)


class WrittenItems:
    def __init__(self, files: TenantFiles) -> None:
        self._files = files
        self._rows = WrittenStore(files.engine)

    async def create(self, who: Who, body: WrittenIn, *, idempotency_key: str | None = None) -> WrittenItem:
        person = self._may(who, "create")
        claim: UploadClaim | None = None
        if idempotency_key is not None:
            claim = self._files.claim_for(who, idempotency_key, body)
            if (held := await self._files.held_claim(claim)) is not None:
                return await self._replay(who, held, claim)
        level, source = "confidential", None
        if body.fields_from is not None:
            row, source = await self._newest(who, body.fields_from)
            level = max(level, row.file.sensitivity, key=LEVELS.index)
        pieces, done = _begun(body, source)
        page = None if all(x.get("op") != "setPage" for x in body.ops or []) else done.page.wire()
        pictures = _pictures(pieces, done.page)
        sources = _sourced([], _dumped(body.sources), [str(x.id) for x in pieces], pieces)
        sensitivity = await self._sensitivity(who, level, body.sources, pictures)
        shown = None if page is None else done.page
        data = _compose(body.kind, body.title, pieces, shown, facts=done.facts, theme=done.theme)
        # The item keeps the title as given; only the file's name is cleaned.
        name = f"{display_name(body.title.replace('/', '-').replace(chr(92), '-'))[:250]}.json"
        config = await self._files.config_for(who.tenant_id)
        upload = UploadRequest(name=name, size=len(data), mime=MIME, purpose=WRITTEN_PURPOSE)
        check_limits(config, upload)
        chosen = await self._files.retention_chosen(who.tenant_id, WRITTEN_PURPOSE)
        retention = config.retention_class(chosen or default_class(config, upload))
        file_id, now = self._files.new_id(), self._files.now()
        new: NewUpload = {
            "id": file_id, "tenant_id": who.tenant_id, "team": who.team, "name": name, "mime": MIME,
            "size": len(data), "purpose": WRITTEN_PURPOSE, "status": "available", "scan_status": "clean",
            "sensitivity": sensitivity, "sensitivity_suggested": True, "retention_class_id": retention.id,
            "delete_after": self._files.delete_after(retention), "immutable": False,
            "storage_backend": ROWS, "storage_container": "", "storage_key": "",
            "declared_size": len(data), "uploaded_by": who.actor, "maker_id": person.sub, "uploaded_at": now,
            "version_count": 1,
        }  # fmt: skip
        changed = [str(x.id) for x in pieces]
        save = Save(
            file_id=file_id,
            maker_id=person.sub,
            team=who.team,
            rev=1,
            number=1,
            turn_id=body.turn_id,
            sitting_id=None,
            run_id=body.run_id,
            thread_id=body.thread_id,
            author=who.actor,
            request_hash=None,
            changed=changed,
            touched=[],
            after=_kept(pieces),
            sources=sources,
            page=page,
            facts=_fact_bodies(done.facts),
            theme=done.theme,
            preview=preview(body.kind, pieces),
            size=len(data),
            digest=hashlib.sha256(data).hexdigest(),
            at=now,
        )
        winner = await self._rows.create(
            new,
            save,
            title=body.title,
            kind=body.kind,
            type_id=body.type_id,
            type_version=body.type_version,
            pictures=pictures,
            claim=claim,
        )
        if winner is not None and claim is not None:
            # Another create with the same key got there first; nothing of this one was written.
            return await self._replay(who, winner, claim)
        item = RevisionRow(
            file_id=file_id,
            maker_id=person.sub,
            version=1,
            number=1,
            turn_id=body.turn_id,
            sitting_id=None,
            run_id=body.run_id,
            thread_id=body.thread_id,
            author=who.actor,
            title=body.title,
            kind=body.kind,
            type_id=body.type_id,
            type_version=body.type_version,
            changed=changed,
            sources=sources,
            created_at=now,
            page=page,
            facts=_fact_bodies(done.facts),
            theme=done.theme,
            parts=_kept(pieces),
        )
        return self._item(who, item, pieces, new["delete_after"])

    async def _replay(self, who: Who, held: tuple[str, str], claim: UploadClaim) -> WrittenItem:
        """The item an Idempotency-Key already made, at its newest revision; refused as an upload's is, naming the
        item or saying it is gone, so the caller can go on in it. A claim is keyed by its caller's tenant, team and
        person, so nobody else's key ever names one."""
        file_id, request_hash = held
        if request_hash != claim["request_hash"]:
            raise IdempotencyConflictError(
                "this Idempotency-Key was used for a different request", details=await self._made(who, file_id)
            )
        try:
            return await self.get(who, file_id)
        except FileMissingError:
            raise IdempotencyConflictError(
                "the item this Idempotency-Key created has been deleted", details={"deleted": True}
            ) from None

    async def _made(self, who: Who, file_id: str) -> Json | None:
        """What a refused create says of the file its key made: a written item's id, that the file is deleted, or
        nothing for a file of another kind. A person who may not read the item any more is refused."""
        async with isolation.request_transaction():
            try:
                await self._written(who, file_id)
                return {"documentId": file_id}
            except ItemDeletedError:
                return {"deleted": True}
            except FileMissingError:
                pass
            try:
                await self._files.owned_row(file_id)
            except FileMissingError:
                return {"deleted": True}
        return None

    async def items(
        self, who: Who, params: ListParams, *, kinds: Sequence[str] | None, owner: str | None, deleted: bool = False
    ) -> WrittenList:
        person = self._may(who, "view")
        # Another person's items are not the reader's to list.
        maker = "" if owner not in (None, "me") and owner.lower() != who.actor.lower() else person.sub
        async with isolation.request_transaction():
            asked = without_nul(params)
            page = await self._rows.summaries(who.team, asked, maker=maker, kinds=kinds, deleted=deleted)
            shown, labels, themes = await self._preview_look(page["data"], maker)
        can_ = _can(who, "document")
        creates = _allows(who, "create")
        return WrittenList(
            data=[
                WrittenSummary.model_validate(
                    {
                        **row,
                        "can": can_,
                        "fields": shown.get(row["id"], {}),
                        "field_labels": labels.get(str(row["id"]), {}),
                        "theme": themes.get(str(row["id"])),
                    }
                )
                for row in page["data"]
            ],
            pagination=Pagination.model_validate(page["pagination"]),
            facets=page["facets"],
            can=ListCan(
                create=Allowed(
                    ok=creates,
                    code=None if creates else "role_required",
                    reason=None if creates else "Your role cannot make documents.",
                )
            ),
        )

    async def _preview_look(
        self, items: Sequence[Json], maker: str
    ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]], dict[str, p.ThemeLook]]:
        """For each listed item, the values and the labels of the facts its stored preview names, and its look."""
        wanted = {
            str(x["id"]): set(named(p.PIECES.validate_python(x["preview"] or []), p.PageSettings())) for x in items
        }
        facts: dict[str, dict[str, str]] = {}
        themes: dict[str, p.ThemeLook] = {}
        labels = {item: {name: name for name in names} for item, names in wanted.items()}
        for row in await self._rows.reserved_of(list(wanted), maker):
            if row.unit_id == "theme":
                themes[row.item_id] = look(row.body)
                continue
            name, fact = row.unit_id.removeprefix("field."), p.Fact.model_validate(row.body)
            if name not in wanted[row.item_id]:
                continue
            labels[row.item_id][name] = fact.label or name
            if fact.value:
                facts.setdefault(row.item_id, {})[name] = fact.value
        return facts, labels, themes

    async def get(
        self, who: Who, file_id: str, *, revision: int | None = None, version: int | None = None
    ) -> WrittenItem:
        """The item as it is now, at a revision, or as the version people see as `version` left it."""
        async with isolation.request_transaction():
            row = await self._written(who, file_id)
            maker = str(row.file.maker_id)
            if version is not None:
                found = await self.numbered(file_id, maker, version)
            elif (found := await self._rows.revision(file_id, maker, revision, whole=revision is not None)) is None:
                raise FileMissingError(f"{file_id} revision {revision}")
        return self._item(who, found, self._content(found), row.file.delete_after, held=row.hold is not None)

    async def delete(self, who: Who, file_id: str) -> WrittenDeleted:
        """Marks the item deleted: no route but the two that bring it back knows it from now on."""
        async with isolation.request_transaction():
            row = await self._written(who, file_id, "delete")
        if row.hold is None and (blocked := self._files.delete_blocked_by(row)) is not None:
            raise FileRetainedError(f"{file_id}: {blocked}")
        now = self._files.now()
        until = now + DELETED_KEPT
        done = "held" if row.hold else await self._rows.delete(file_id, str(row.file.maker_id), at=now, until=until)
        if done == "held":
            raise Conflict("This document is under a hold.", code="held")
        if done == "gone":
            raise ItemDeletedError(file_id)
        return WrittenDeleted(restorable_until=until)

    async def undelete(self, who: Who, file_id: str) -> WrittenUndeleted:
        """Brings back a deleted item as it was. Safe to repeat; 404 `item_deleted` once it has been removed."""
        person = self._may(who, "delete")
        if (state := await self._rows.state(file_id, person.sub)) is None:
            raise FileMissingError(file_id)
        self._own(person, who, file_id, "delete")
        if state.deleted_at is not None:
            await self._rows.bring_back(file_id, person.sub)
            state = await self._rows.state(file_id, person.sub)
            if state is None or state.deleted_at is not None:
                raise ItemDeletedError(file_id)
        return WrittenUndeleted(id=file_id, revision=state.revision, version=state.version)

    async def numbered(self, file_id: str, maker: str, version: int) -> RevisionRow:
        """The last revision of one version of an item the caller was already answered."""
        if (found := await self._rows.numbered(file_id, maker, version)) is None:
            raise _no_version(version)
        return found

    async def close(self, who: Who, file_id: str, version: int) -> None:
        """No later save joins `version`. Safe to repeat."""
        row = await self.opened(who, file_id)
        if not await self._rows.close(file_id, str(row.file.maker_id), version):
            raise _no_version(version)

    async def opened(self, who: Who, file_id: str) -> FileRow:
        """The item's file, for its maker only."""
        return await self._written(who, file_id)

    async def version_now(self, file_id: str, maker: str) -> int:
        if (found := await self._rows.version_now(file_id, maker)) is None:
            raise FileMissingError(file_id)
        return found

    async def newest(self, file_id: str, maker: str, revision: int | None = None) -> RevisionRow:
        """The item at its newest revision, or at the one named."""
        if (found := await self._rows.revision(file_id, maker, revision)) is None:
            raise FileMissingError(file_id)
        return found

    async def _newest(self, who: Who, file_id: str) -> tuple[FileRow, RevisionRow]:
        """The item's file and its newest revision, for its maker only."""
        async with isolation.request_transaction():
            row = await self._written(who, file_id)
            return row, await self.newest(file_id, str(row.file.maker_id))

    async def snapshot(self, who: Who, file_id: str) -> Snapshot:
        """The item as a template would hold it, for its maker only. Nothing is saved."""
        _, newest = await self._newest(who, file_id)
        page = None if newest.page is None else _page(newest.page)
        facts = _facts(newest.facts)
        return snapshot(newest.kind, self._content(newest), page=page, theme=newest.theme, facts=facts)

    async def changes(self, who: Who, file_id: str, since: int) -> WrittenChanges:
        """What was written after revision `since`, for its maker only. Asked from the newest revision, which is what
        an open document asks again and again, only the item's row is read."""
        person = self._may(who, "view")
        if (state := await self._rows.state(file_id, person.sub)) is None:
            raise FileMissingError(file_id)
        self._own(person, who, file_id, "view")
        if state.deleted_at is not None:
            raise ItemDeletedError(file_id)
        if since == state.revision:
            can_ = _can(who, state.kind, held=bool(state.held))
            return WrittenChanges(revision=state.revision, changed=False, can=can_)
        newest = await self.newest(file_id, person.sub)
        await self._written(who, file_id)
        later = await self._rows.later(file_id, person.sub, since)
        pieces, page, facts = self._content(newest), _page(newest.page), _facts(newest.facts)
        # A save's record is kept for a week. With one since `since` gone, everything may have changed.
        known = sum(r.version <= newest.version for r in later)
        if since > newest.version or known < newest.version - since:
            others = _every(pieces, facts, newest.theme, page=newest.page is not None)
        else:
            others = _others(later, upto=newest.version)
        return WrittenChanges(
            revision=newest.version,
            changed=True,
            version=newest.number,
            updated_at=newest.created_at,
            title=newest.title,
            to_fill=to_fill(pieces, facts, page),
            page=_shown(page),
            ids=[str(x.id) for x in pieces],
            pieces=_parts(pieces, page, facts, newest.theme, others),
            others=others,
            field_info=_field_info(facts, pieces, page),
            sources=[WrittenSource.model_validate(x) for x in newest.sources],
            can=_can(who, newest.kind, held=bool(state.held)),
        )

    async def edit(self, who: Who, file_id: str, body: WrittenEditIn) -> WrittenEdited:
        """The operations on the newest revision as the next one, all or none. When another save commits first they
        are applied again on that one. The same operations from the same revision, again in one
        turn or sitting, store nothing."""
        maker = str((await self._written(who, file_id, "edit")).file.maker_id)
        ops = parse_operations(body.ops)
        given = None if body.sources is None else _dumped(body.sources)
        sent = json.dumps([body.base_revision, body.ops, given], sort_keys=True)
        request = hashlib.sha256(sent.encode(errors="surrogatepass")).hexdigest()
        for _ in range(_ATTEMPTS):
            # The newest revision is read before the file's row, so the sensitivity raised from the row is never
            # older than the revision a write follows.
            newest = whole(await self.newest(file_id, maker))
            row = await self._written(who, file_id, "edit")
            later = await self._rows.later(file_id, maker, body.base_revision)
            writer = (body.turn_id, body.sitting_id)
            pieces = self._content(newest)
            page = _page(newest.page)
            facts = _facts(newest.facts)
            if writer != (None, None):
                for r in later:
                    if (r.turn_id, r.sitting_id, r.author, r.request_hash) == (*writer, who.actor, request):
                        return self._again(newest, pieces, r, later)
            # A save's record is kept for a week. With one since the base gone, what it changed is unknown.
            known = sum(r.version <= newest.version for r in later)
            if body.base_revision > newest.version or known < newest.version - body.base_revision:
                every = _every(pieces, facts, newest.theme, page=newest.page is not None)
                raise self._stale(newest.version, pieces, page, facts, newest.theme, others=every)
            theirs = frozenset(x for r in later if r.version <= newest.version for x in r.touched)
            others = _others(later, upto=newest.version)
            if met := collisions(pieces, ops, theirs):
                raise self._stale(newest.version, pieces, page, facts, newest.theme, others=others, met=met)
            done = apply(newest.kind, pieces, ops, page, facts=facts, theme=newest.theme)
            changed = list(done.changed)
            sources = _sourced(newest.sources, given, changed, done.pieces)
            if body.only_pieces is not None or body.only_after is not None:
                before = Edited(list(pieces), page, facts, newest.theme)
                held = (newest.sources, sources)
                await self._hold(who, file_id, maker, body=body, before=before, done=done, sources=held)
            if (done.pieces, done.page, done.facts, done.theme, sources) == (
                pieces,
                page,
                facts,
                newest.theme,
                newest.sources,
            ):
                if body.turn_id is not None:
                    # An agent reports a saved edit to the person as a change; the editor saving the same text is fine.
                    raise refused(
                        "the edit",
                        "nothing was changed, since the item already reads exactly so; send text that differs, or tell "
                        "the person that it stays as it is",
                        code="nothing_changed",
                    )
                return self._saved(
                    newest.version,
                    newest.number,
                    newest.created_at,
                    changed,
                    done.pieces,
                    page=done.page,
                    facts=done.facts,
                    theme=done.theme,
                    others=others,
                )
            save = await self._commit(
                who,
                row,
                newest,
                done,
                sources=sources,
                cited=body.sources or [],
                turn_id=body.turn_id,
                sitting_id=body.sitting_id,
                run_id=body.run_id,
                request=request,
            )
            if save is not None:
                return self._saved(
                    save.rev,
                    save.number,
                    save.at,
                    changed,
                    done.pieces,
                    page=done.page,
                    facts=done.facts,
                    theme=done.theme,
                    others=others,
                )
            # Another writer got there first: apply again on theirs.
        newest = await self.newest(file_id, maker)
        later = await self._rows.later(file_id, maker, body.base_revision)
        raise self._stale(
            newest.version,
            self._content(newest),
            _page(newest.page),
            _facts(newest.facts),
            newest.theme,
            others=_others(later, upto=newest.version),
        )

    async def _hold(
        self,
        who: Who,
        file_id: str,
        maker: str,
        *,
        body: WrittenEditIn,
        before: Edited,
        done: Edited,
        sources: tuple[Sources, Sources],
    ) -> None:
        """Refuses a save that writes outside the part the reply is held to (written_limit)."""
        mine = None if body.turn_id is None else (maker, [body.turn_id])
        versions = [] if mine is None else await self._rows.turn_versions(*mine, team=who.team, item_id=file_id)
        only, after = body.only_pieces, body.only_after
        added = added_by(versions)
        if found := outside(before, done, only_pieces=only, only_after=after, added=added, sources=sources):
            raise refusal(found, only, after)

    async def _commit(
        self,
        who: Who,
        row: FileRow,
        newest: RevisionRow,
        done: Edited,
        *,
        sources: Sources,
        cited: Sequence[WrittenSourceIn],
        turn_id: str | None,
        sitting_id: str | None,
        run_id: str | None,
        request: str | None,
        press: Literal["undo", "redo", "restore"] | None = None,
        line: str | None = None,
    ) -> Save | None:
        """`done` as the revision after `newest`, under every rule a save keeps; None, writing nothing, when another
        writer got there first. A press of Undo, Redo or Restore never joins a version."""
        pieces, page = self._content(newest), _page(newest.page)
        held = set(_pictures(pieces, page))
        shown_pictures = _pictures(done.pieces, done.page)
        added = [f for f in shown_pictures if f not in held]
        set_page = newest.page if done.page == page else done.page.wire()
        sensitivity = await self._sensitivity(who, row.file.sensitivity, cited, added)
        data = _compose(
            newest.kind,
            newest.title,
            done.pieces,
            None if set_page is None else done.page,
            facts=done.facts,
            theme=done.theme,
            had=None if press else named(pieces, page),
        )
        config = await self._files.config_for(who.tenant_id)
        check_limits(config, UploadRequest(name=row.file.name, size=len(data), mime=MIME, purpose=WRITTEN_PURPOSE))
        writer = (turn_id, sitting_id)
        same = (
            not press
            and writer != (None, None)
            and writer == (newest.turn_id, newest.sitting_id)
            and newest.author == who.actor
            and not newest.closed
        )
        save = Save(
            file_id=newest.file_id,
            maker_id=newest.maker_id,
            team=row.file.team,
            rev=newest.version + 1,
            number=newest.number if same else newest.number + 1,
            turn_id=turn_id,
            sitting_id=sitting_id,
            run_id=run_id,
            thread_id=newest.thread_id,
            author=who.actor,
            request_hash=request,
            changed=list(done.changed),
            touched=sorted(done.touched),
            after=_kept(done.pieces),
            sources=sources,
            page=set_page,
            facts=_fact_bodies(done.facts),
            theme=done.theme,
            preview=preview(newest.kind, done.pieces),
            size=len(data),
            digest=hashlib.sha256(data).hexdigest(),
            at=self._files.now(),
            press=press,
            line=line,
        )
        written = await self._rows.append(save, pictures=shown_pictures, sensitivity=sensitivity)
        return save if written else None

    def _again(
        self, newest: RevisionRow, pieces: Sequence[p.Piece], done: Later, later: Sequence[Later]
    ) -> WrittenEdited:
        """A save sent again: what it wrote, and the item as it is now. Every other save since the caller's base
        is among the others, those on the same parts included."""
        since = [r for r in later if r is not done]
        others = _others(since, upto=newest.version)
        page, facts = _page(newest.page), _facts(newest.facts)
        return self._saved(
            newest.version,
            newest.number,
            newest.created_at,
            done.changed,
            pieces,
            page=page,
            facts=facts,
            theme=newest.theme,
            others=others,
        )

    @staticmethod
    def _saved(
        revision: int,
        version: int,
        updated_at: datetime,
        changed: list[str],
        pieces: Sequence[p.Piece],
        *,
        page: p.PageSettings,
        facts: dict[str, p.Fact],
        theme: dict[str, JsonValue] | None,
        others: list[str],
    ) -> WrittenEdited:
        return WrittenEdited(
            revision=revision,
            version=version,
            updated_at=updated_at,
            changed=changed,
            others=others,
            ids=[str(x.id) for x in pieces],
            pieces=_parts(pieces, page, facts, theme, [*changed, *others]),
            leftovers=None,
            to_fill=to_fill(pieces, facts, page),
        )

    async def _written(self, who: Who, file_id: str, action: str = "view") -> FileRow:
        """The item, for its maker only. A role with no right to documents is refused; another person's item is
        missing, as an id that does not exist is."""
        person = self._may(who, action)
        # Asked first: once the item is removed its file is gone, and its maker is still told it was deleted.
        if (state := await self._rows.state(file_id, person.sub)) is not None and state.deleted_at is not None:
            self._own(person, who, file_id, action)
            raise ItemDeletedError(file_id)
        row = await self._files.owned(who, file_id, written=True)
        if row.file.purpose != WRITTEN_PURPOSE:
            raise FileMissingError(file_id)
        # The stored user id, because an address can change, and a new address must not cost a person their documents.
        # Decided by id, with no fallback to the address: a sign-in whose id differs from the maker's (dev sign-in's
        # acting token says dev:<email>) reaches nothing.
        if row.file.maker_id != person.sub:
            raise FileMissingError(file_id)
        self._own(person, who, file_id, action)
        return row

    @staticmethod
    def _own(person: Principal, who: Who, file_id: str, action: str) -> None:
        """The role's right to `action` what the person made themselves; without it the item is missing."""
        try:
            can(person, "written", action, team=who.team, owner=person.email, what="this document")
        except Forbidden:
            raise FileMissingError(file_id) from None

    @staticmethod
    def _may(who: Who, action: str) -> Principal:
        """The signed-in person, whose role must let them `action` documents at all. An API key holds no such cell,
        and a service with nobody behind it reaches none."""
        if who.person is None:
            raise InvalidUploadError("A written item is reached by a signed-in person.")
        can(who.person, "written", action, team=who.team, what="documents")
        return who.person

    async def _sensitivity(
        self, who: Who, level: str, sources: Sequence[WrittenSourceIn], pictures: Sequence[str]
    ) -> str:
        """`level` raised to the sources' and pictures'. Every file a source names, whatever its kind, is looked up as
        this caller; knowledge is restricted, its level not being known to this service; an app's record counts as the
        baseline. A source's file the caller may not read is missing, as another team's is. A picture must be a clean
        image file the caller may read."""
        levels = [level]
        levels += ["restricted" for source in sources if source.kind == "knowledge"]
        for file_id in dict.fromkeys(source.file_id for source in sources if source.file_id):
            try:
                levels.append((await self._files.owned(who, file_id)).file.sensitivity)
            except Forbidden:
                raise FileMissingError(file_id) from None
        for file_id in dict.fromkeys(pictures):
            try:
                picture = (await self._picture(who, file_id)).file
            except (FileMissingError, Forbidden):
                raise refused(
                    f"image {file_id}", "there is no file with that id that you may read", code="bad_picture"
                ) from None
            drawn = picture.mime.startswith("image/") and picture.mime != "image/svg+xml"
            if not drawn or picture.status != "available" or picture.scan_status != "clean":
                raise refused(
                    f"image {file_id}", "that file is not a picture that has been checked", code="bad_picture"
                )
            levels.append(picture.sensitivity)
        return max(levels, key=LEVELS.index)

    async def _picture(self, who: Who, file_id: str) -> FileRow:
        """The picture's file, when the person behind the call may read it."""
        return await self._files.owned(who, file_id)

    @staticmethod
    def _content(revision: RevisionRow) -> list[p.Piece]:
        return stored.read(revision.parts).pieces

    @staticmethod
    def _stale(
        revision: int,
        pieces: list[p.Piece],
        page: p.PageSettings,
        facts: dict[str, p.Fact],
        theme: dict[str, JsonValue] | None,
        *,
        others: list[str],
        met: Sequence[str] = (),
    ) -> Conflict:
        now = _parts(pieces, page, facts, theme, [*met, *others])
        details = StaleDetails(revision=revision, others=others, ids=[str(x.id) for x in pieces], pieces=now)
        return Conflict(
            "This was changed after you read it. Read the pieces in the details, then send your change from "
            f"revision {revision}.",
            code="stale_piece",
            details=details.model_dump(mode="json", by_alias=True),
        )

    @staticmethod
    def _item(
        who: Who, revision: RevisionRow, pieces: list[p.Piece], remove_after: date | None, *, held: bool = False
    ) -> WrittenItem:
        return WrittenItem(
            restore_days=DELETED_KEPT.days,
            id=revision.file_id,
            kind=revision.kind,
            title=revision.title,
            revision=revision.version,
            version=revision.number,
            thread_id=revision.thread_id,
            latest_thread_id=revision.thread_id,
            updated_at=revision.created_at,
            remove_after=remove_after,
            may_edit=_can(who, revision.kind).edit.ok,
            can=_can(who, revision.kind, held=held),
            page=_shown(_page(revision.page)),
            page_choices=PAGE_CHOICES,
            pieces=pieces,
            fields={name: f.value for name, f in _facts(revision.facts).items() if f.value},
            field_info=_field_info(_facts(revision.facts), pieces, _page(revision.page)),
            theme=_look(revision.theme),
            sources=[WrittenSource.model_validate(x) for x in revision.sources],
            to_fill=to_fill(pieces, _facts(revision.facts), _page(revision.page)),
        )
