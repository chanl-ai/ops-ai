# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The team's brand: anyone who reads documents reads it, and who manages the team changes it. What a brand may
hold is ops_document_model's."""

from __future__ import annotations

from typing import cast

from pydantic import JsonValue

from ops_access import can
from ops_document_model.brand import Brand, BrandRefused, checked
from ops_files.store.brands import BrandRow, BrandStore
from ops_files.tenant_files import TenantFiles, Who
from ops_files.written_models import BrandCan, BrandColorsOut, BrandOut, BrandSave
from ops_identity import Principal
from ops_service_kit.errors import Conflict, Forbidden, Unprocessable

# A null sent for one of these clears it. A null for any other setting is the setting left out.
_CLEARS = frozenset({"header", "footer", "logoFileId", "logoOnBrandFileId"})


def _person(who: Who) -> Principal:
    if who.person is None:
        raise Forbidden("A brand is reached by a signed-in person.", code="scope_required")
    return who.person


def _manages(person: Principal, who: Who) -> None:
    can(person, "team", "manage", team=who.team, what="the team's brand")


def _refused(field: str, reason: str, code: str = "invalid_piece") -> Unprocessable:
    details = {"piece": "brand", "field": field, "reason": reason}
    return Unprocessable(f"brand, {field}: {reason}", code=code, details=details)


class WrittenBrands:
    def __init__(self, files: TenantFiles, rows: BrandStore) -> None:
        self._files, self._rows = files, rows

    async def read(self, who: Who) -> BrandOut:
        person = _person(who)
        can(person, "written", "view", team=who.team, what="documents")
        return self._out(who, await self._rows.current(who.team))

    async def save(self, who: Who, body: BrandSave) -> BrandOut:
        person = _person(who)
        _manages(person, who)
        sent = body.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude={"base_version"})
        try:
            brand = checked({k: v for k, v in sent.items() if v is not None or k in _CLEARS})
        except BrandRefused as e:
            raise _refused(e.field, e.reason) from None
        # Until a picture a team may hold is built, a brand names none.
        if named := brand.pictures():
            raise _refused(named[0][0], "a brand holds no picture yet", "bad_picture")
        current = await self._rows.current(who.team)
        if body.base_version != (current.version if current else None):
            raise self._stale(current)
        kept = self._brand(current)
        if current is not None and brand == kept:
            return self._out(who, current)
        before, after = kept.wire(), brand.wire()
        changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        saved_by = (person.name or "").strip()
        stored: dict[str, JsonValue] = {"brand": after, "savedBy": None if "@" in saved_by else saved_by[:200] or None}
        version = (current.version if current else 0) + 1
        added = await self._rows.add(who.team, version, stored, actor=who.actor, at=self._files.now(), changed=changed)
        if not added:
            raise self._stale(await self._rows.current(who.team))
        return self._out(who, await self._rows.current(who.team))

    @staticmethod
    def _brand(row: BrandRow | None) -> Brand:
        return Brand.model_validate(row.body["brand"]) if row else Brand()

    @staticmethod
    def _saved_by(row: BrandRow) -> str | None:
        return cast("str | None", row.body.get("savedBy"))

    def _stale(self, current: BrandRow | None) -> Conflict:
        details: dict[str, JsonValue] = {"version": None}
        if current:
            details = {"version": current.version, "savedAt": current.created_at.isoformat()}
            if name := self._saved_by(current):
                details["savedBy"] = name
        return Conflict(
            "The brand was saved after you read it. Read it again, then send your change.",
            code="stale_revision",
            details=details,
        )

    def _out(self, who: Who, row: BrandRow | None) -> BrandOut:
        try:
            _manages(_person(who), who)
            edit = True
        except Forbidden:
            edit = False
        brand = self._brand(row)
        return BrandOut(
            version=row.version if row else None,
            saved_by=self._saved_by(row) if row else None,
            saved_at=row.created_at if row else None,
            can=BrandCan(edit=edit),
            **{name: getattr(brand, name) for name in type(brand).model_fields if name != "colors"},
            colors=BrandColorsOut.model_validate(brand.colors.model_dump()),
        )
