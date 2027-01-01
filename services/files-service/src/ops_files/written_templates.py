# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The team's templates: whoever may make a document lists, reads and composes them, and only who may publish adds,
changes, deletes and imports them. What a template holds and how one is composed is ops_document_model's."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast

from pydantic import JsonValue

from ops_access import can
from ops_contracts import pieces as p
from ops_contracts.facts import named
from ops_contracts.theme import known, look
from ops_document_model import templates
from ops_files.store.templates import Offered, TemplateRow, TemplateStore
from ops_files.tenant_files import TenantFiles, Who
from ops_files.written import WrittenItems, check_new, may_publish
from ops_files.written_models import (
    MAX_PARTS,
    Composed,
    ComposeIn,
    ListCan,
    SaveAsTemplate,
    TemplateCan,
    TemplateChange,
    TemplateDeleted,
    TemplateList,
    TemplateNeed,
    TemplateNow,
    TemplateOne,
    TemplateOption,
    TemplateReplace,
    TemplatesImport,
    TemplatesImported,
    TemplateSource,
    TemplateSummary,
    TemplateWrite,
    TypedValues,
    WrittenIn,
    without_nul,
)
from ops_files.written_preview import preview
from ops_identity import Principal
from ops_service_kit.errors import Conflict, Forbidden, NotFound, Unprocessable
from ops_service_kit.http import Pagination
from ops_service_kit.listing import ListParams

# What a row's body holds of a template; the rest are columns.
_BODY = frozenset({"parts", "page", "theme", "needs", "options"})


def _maker(who: Who) -> Principal:
    """The signed-in person who may make a document in the team."""
    if who.person is None:
        raise Forbidden("A template is reached by a signed-in person.", code="scope_required")
    can(who.person, "written", "create", team=who.team, what="documents")
    return who.person


def _publisher(who: Who) -> Principal:
    person = _maker(who)
    can(person, "documents", "publish", team=who.team, what="templates")
    return person


def _refused(e: templates.TemplateRefused, at: str = "template") -> Unprocessable:
    details = {"piece": at, "field": e.field, "reason": e.reason}
    return Unprocessable(f"{at}, {e.field}: {e.reason}", code="invalid_piece", details=details)


def _sent(body: TemplateWrite) -> dict[str, JsonValue]:
    return body.model_dump(mode="json", by_alias=True, exclude={"id", "version", "base_version"})


def _read(body: Mapping[str, JsonValue], uid: str, version: int, at: str = "template") -> templates.Template:
    """The template as sent, refused when it is none, or when a document made from it would be: with the passages as
    they come, with all of them and with none."""
    try:
        template = templates.checked({**body, "id": uid, "version": version})
        if len(template.parts) >= MAX_PARTS:
            raise templates.TemplateRefused("parts", f"a template holds at most {MAX_PARTS - 1} parts")
        for options in (None, [o.id for o in template.options], []):
            check_new(WrittenIn.model_validate(templates.compose(template, options=options)))
    except templates.TemplateRefused as e:
        raise _refused(e, at) from None
    return template


def _now(row: TemplateRow) -> dict[str, JsonValue]:
    now = TemplateNow(id=row.id, version=row.version, kind=row.kind, name=row.name)
    return now.model_dump(mode="json", by_alias=True)


def _changed(row: TemplateRow) -> Conflict:
    said = "The template changed after you picked it. Load it again."
    return Conflict(said, code="template_changed", details=_now(row))


def _same_kind(row: TemplateRow, kind: object) -> None:
    if kind != row.kind:
        raise _refused(templates.TemplateRefused("kind", "a template keeps its kind"))


def _known(theme: JsonValue) -> JsonValue:
    """A stored look as a template can hold it."""
    return known(theme).wire() if isinstance(theme, dict) else None


def _offered(template: templates.Template, theme: JsonValue = None) -> Offered:
    """A template as a row holds it, with what the list draws worked out once. `theme` is the look as it was stored,
    with what this version does not know of it; without one the look is the template's own."""
    small = preview(template.kind, [part.piece for part in template.parts])
    drawn = p.PIECES.validate_python(small)
    labels = {need.name: need.label for need in template.needs}
    body = template.model_dump(mode="json", by_alias=True, exclude_none=True, include=set(_BODY))
    if theme is not None:
        body["theme"] = theme
    shown: dict[str, JsonValue] = {
        "pieces": cast(JsonValue, small),
        "fieldLabels": {name: labels.get(name, name) for name in named(drawn, p.PageSettings())},
        "theme": body.get("theme"),
    }
    return Offered(
        id=template.id,
        version=template.version,
        kind=template.kind,
        name=template.name,
        description=template.description,
        preview=shown,
        body=body,
    )


def _held(row: TemplateRow) -> templates.Template:
    columns: dict[str, JsonValue] = {
        "id": row.id,
        "version": row.version,
        "kind": row.kind,
        "name": row.name,
        "description": row.description,
    }
    return templates.checked({**row.body, "theme": _known(row.body.get("theme")), **columns})


class WrittenTemplates:
    def __init__(self, files: TenantFiles, rows: TemplateStore) -> None:
        self._files, self._rows = files, rows
        self._items = WrittenItems(files)

    async def items(self, who: Who, params: ListParams, *, kinds: Sequence[str] | None = None) -> TemplateList:
        _maker(who)
        page = await self._rows.page(who.team, without_nul(params), kinds=kinds)
        may = may_publish(who)
        can_ = TemplateCan(edit=may, delete=may)
        data: list[TemplateSummary] = []
        for row in page["data"]:
            shown = cast("dict[str, JsonValue]", row["preview"])
            theme = cast("dict[str, JsonValue] | None", shown.get("theme"))
            data.append(
                TemplateSummary(
                    id=str(row["id"]),
                    version=cast(int, row["version"]),
                    kind=cast("p.ItemKind", row["kind"]),
                    name=str(row["name"]),
                    description=str(row["description"]),
                    preview=p.PIECES.validate_python(shown["pieces"]),
                    field_labels=cast("dict[str, str]", shown["fieldLabels"]),
                    theme=None if theme is None else look(theme),
                    updated_at=cast(datetime, row["updated_at"]),
                    can=can_,
                )
            )
        pagination = Pagination.model_validate(page["pagination"])
        return TemplateList(data=data, pagination=pagination, facets=page["facets"], can=ListCan(create=may))

    async def one(self, who: Who, template_id: str, version: int | None) -> TemplateOne:
        _maker(who)
        return self._shown(await self._template(who, template_id, version))

    @staticmethod
    def _shown(template: templates.Template) -> TemplateOne:
        page = template.page.model_dump(mode="json", by_alias=True, exclude_none=True) if template.page else {}
        theme = template.theme.model_dump(mode="json", by_alias=True, exclude_none=True) if template.theme else None
        return TemplateOne(
            id=template.id,
            version=template.version,
            kind=template.kind,
            name=template.name,
            description=template.description,
            needs=[TemplateNeed.model_validate(need.model_dump()) for need in template.needs],
            options=[TemplateOption.model_validate(o.model_dump(exclude={"parts"})) for o in template.options],
            page=p.PageSettings.model_validate(page),
            theme=None if theme is None else look(theme),
            pieces=templates.shown(template),
        )

    async def compose(self, who: Who, template_id: str, body: ComposeIn) -> Composed:
        _maker(who)
        template = await self._template(who, template_id, body.version)
        try:
            made = templates.compose(template, options=body.options, fields=body.fields, title=body.title)
        except templates.TemplateRefused as e:
            raise _refused(e) from None
        return Composed.model_validate(made)

    async def source(self, who: Who, template_id: str) -> TemplateSource:
        _maker(who)
        held = await self._template(who, template_id, None)
        body = held.model_dump(mode="json", by_alias=True, exclude_none=True)
        return TemplateSource.model_validate({"page": None, "theme": None, **body})

    async def create(self, who: Who, body: TemplateWrite) -> TemplateOne:
        _publisher(who)
        return await self._add(who, _sent(body))

    async def save_as(self, who: Who, item_id: str, body: SaveAsTemplate) -> TemplateOne:
        """The person's own document as a new template, or in place of one the team has. Refused while a value of its
        facts is still typed in it, which the whole team would read, until they confirm."""
        _publisher(who)
        try:
            taken = await self._items.snapshot(who, item_id)
        except templates.TemplateRefused as e:
            raise _refused(e, "document") from None
        if taken.typed and not body.confirm:
            names = list(dict.fromkeys(x.label for x in taken.typed))
            raise Unprocessable(
                f"{', '.join(names)}: the value is still typed in the document, and your team would read it. Change "
                "it, or confirm to save it as it is.",
                code="literal_values",
                details=TypedValues(places=taken.typed).model_dump(mode="json", by_alias=True),
            )
        theme = taken.body["theme"]
        said = {**taken.body, "theme": _known(theme), "name": body.name}
        if body.replaces is None:
            return await self._add(who, {**said, "description": body.description or ""}, theme)
        row = await self._row(who, body.replaces.id, body.replaces.base_version)
        _same_kind(row, taken.body["kind"])
        said["description"] = row.description if body.description is None else body.description
        return await self._over(who, _read(said, row.id, row.version + 1), theme)

    async def _add(self, who: Who, body: Mapping[str, JsonValue], theme: JsonValue = None) -> TemplateOne:
        template = _read(body, f"tpl_{self._files.new_id().removeprefix('fil_')}", 1)
        if not await self._rows.add(who.team, _offered(template, theme), actor=who.actor, at=self._files.now()):
            raise await self._name_taken(who, template.name)
        return self._shown(template)

    async def replace(self, who: Who, template_id: str, body: TemplateReplace) -> TemplateOne:
        _publisher(who)
        row = await self._row(who, template_id, body.over)
        if body.id not in (None, template_id):
            raise _refused(templates.TemplateRefused("id", "it is another template's"))
        _same_kind(row, body.kind)
        return await self._over(who, _read(_sent(body), template_id, row.version + 1))

    async def change(self, who: Who, template_id: str, body: TemplateChange) -> TemplateOne:
        _publisher(who)
        row = await self._row(who, template_id, body.base_version)
        said = body.model_dump(include={"name", "description"}, exclude_none=True)
        changed = _held(row).model_copy(update={**said, "version": row.version + 1})
        return await self._over(who, changed, row.body.get("theme"))

    async def _over(self, who: Who, template: templates.Template, theme: JsonValue = None) -> TemplateOne:
        """Writes the template over the version before its own."""
        done = await self._rows.replace(who.team, _offered(template, theme), actor=who.actor, at=self._files.now())
        if done == "name_taken":
            raise await self._name_taken(who, template.name)
        if done == "moved":
            raise await self._moved(who, template.id)
        return self._shown(template)

    async def delete(self, who: Who, template_id: str, version: int) -> TemplateDeleted:
        _publisher(who)
        row = await self._row(who, template_id, version)
        if not await self._rows.remove(who.team, row, actor=who.actor):
            raise await self._moved(who, template_id)
        return TemplateDeleted(id=template_id)

    async def take(self, who: Who, body: TemplatesImport) -> TemplatesImported:
        _publisher(who)
        ids = [sent.id for sent in body.templates]
        if len(set(ids)) != len(ids):
            raise _refused(templates.TemplateRefused("id", "each id is sent once"), "templates")
        read = [_read(_sent(sent), sent.id, sent.version, f"templates[{n}]") for n, sent in enumerate(body.templates)]
        done = await self._rows.take(who.team, [_offered(x) for x in read], actor=who.actor, at=self._files.now())
        return TemplatesImported.model_validate(done.model_dump())

    async def _moved(self, who: Who, template_id: str) -> Conflict:
        """Why a write over the version just read did nothing: 404 when the template is gone."""
        return _changed(await self._row(who, template_id, None))

    async def _name_taken(self, who: Who, name: str) -> Conflict:
        """Names the template that has the name, so that it can be replaced instead."""
        row = await self._rows.named(who.team, name)
        said = f"The team already has a template named {name}. Choose another name."
        return Conflict(said, code="name_taken", details=None if row is None else _now(row))

    async def _template(self, who: Who, template_id: str, version: int | None) -> templates.Template:
        return _held(await self._row(who, template_id, version))

    async def _row(self, who: Who, template_id: str, version: int | None) -> TemplateRow:
        row = await self._rows.one(who.team, template_id)
        if row is None:
            raise NotFound("There is no such template in this team.")
        if version is not None and version != row.version:
            raise _changed(row)
        return row
