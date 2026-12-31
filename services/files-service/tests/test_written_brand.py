# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The team's brand, read and saved. By failure mode: a team with none reading anything but the standard look; a save
that loses another person's; a change with no audit entry, or an entry with no change; a member or a key that may not
change it doing so; one team reading another's; a value the file maker cannot draw being kept."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_files.store.files import FilesStore, service_outbox
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written_access import _said, _signed_as  # pyright: ignore[reportPrivateUsage]

client = test_api.client

BRAND = "/v1/files/written/brand"
ADMIN = "maya@harborpine.example"
HARBOR: dict[str, Any] = {
    "name": "Harbor",
    "colors": {"brand": "0b3d5c", "accent": "C8702A", "text": "1A201D"},
    "chart": ["0B3D5C", "C8702A"],
    "headingFont": "Georgia",
    "textFont": "Calibri",
    "textSize": 10,
    "logoFileId": None,
    "logoOnBrandFileId": None,
    "header": None,
    "footer": {"left": [[{"kind": "field", "field": "title"}]], "center": [], "right": []},
}


async def _save(c: httpx.AsyncClient, base: int | None, **changes: Any) -> httpx.Response:
    return await c.put(BRAND, json={**HARBOR, **changes, "baseVersion": base}, headers=OPS)


async def _audited(engine: AsyncEngine, tenant: str) -> list[dict[str, Any]]:
    with isolation.scope(tenant, "team_ops"):
        async with FilesStore(engine).tx() as c:
            t = service_outbox.c
            rows = (await c.execute(sa.select(t.name, t.actor, t.payload))).all()
    return [{**p, "actor": a} for n, a, p in rows if n == "audit.recorded" and p["action"].startswith("files.brand.")]


async def test_a_team_admin_saves_the_brand_and_each_change_is_audited_once(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        none = _data(await c.get(BRAND, headers=OPS))
        assert (none["version"], none["name"], none["colors"]["brand"], none["headingFont"], none["textSize"]) == (
            None,
            "",
            "143F33",
            "Cambria",
            11,
        )
        assert (none["header"], none["footer"], none["logoFileId"], none["can"]) == (None, None, None, {"edit": True})
        assert "savedBy" not in none and "savedAt" not in none
        first = _data(await _save(c, None))
        assert (first["version"], first["colors"]["brand"], first["savedBy"]) == (1, "0B3D5C", "maya")
        assert first["footer"]["left"][0][0]["field"] == "title"
        # The same brand saved again changes nothing, so it is no new version and no entry.
        assert _data(await _save(c, 1))["version"] == 1
        assert _data(await _save(c, 1, name="Harbor and Pine"))["version"] == 2
        read = _data(await c.get(BRAND, headers=OPS))
        assert (read["version"], read["name"], read["savedAt"] >= first["savedAt"]) == (2, "Harbor and Pine", True)
        entries = await _audited(engine, tenant)
        assert [(e["action"], e["targetId"], e["actor"]) for e in entries] == [
            ("files.brand.saved", "team_ops", ADMIN)
        ] * 2


async def test_a_save_over_a_newer_brand_writes_nothing(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        _data(await _save(c, None))
        stale = await _save(c, None, name="Mine")
        assert _said(stale) == (409, "stale_revision"), stale.text
        details = stale.json()["error"]["details"]
        assert (details["version"], details["savedBy"], bool(details["savedAt"])) == (1, "maya", True)
        # Two saves from the same version at once: one is kept and the other is told.
        both = await asyncio.gather(_save(c, 1, name="One"), _save(c, 1, name="Two"))
        assert sorted(r.status_code for r in both) == [200, 409], [r.text for r in both]
        assert _data(await c.get(BRAND, headers=OPS))["version"] == 2
        assert len(await _audited(engine, tenant)) == 2


async def test_only_those_who_manage_the_team_change_it_and_only_their_team_sees_it(
    client: Client, engine: AsyncEngine, tenant: str
) -> None:
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        _data(await _save(c, None))
        _signed_as(c, tenant, email="james@harborpine.example", role="builder")
        read = _data(await c.get(BRAND, headers=OPS))
        assert (read["name"], read["can"]) == ("Harbor", {"edit": False})
        assert _said(await _save(c, 1, name="Theirs")) == (403, "role_required")
        _signed_as(c, tenant, email="sam@harborpine.example", role="chat_user")
        assert _said(await c.get(BRAND, headers=OPS)) == (403, "role_required")
        _signed_as(c, tenant, email=ADMIN, role="admin", key=True)
        assert (await _save(c, 1, name="By key")).status_code == 403
        _signed_as(c, tenant, email=ADMIN, role="admin")
        other = _data(await c.get(BRAND, headers={"X-Team-Id": "team_cards"}))
        assert (other["version"], other["name"]) == (None, "")
        assert _data(await c.get(BRAND, headers=OPS))["name"] == "Harbor"
        assert len(await _audited(engine, tenant)) == 1


async def test_a_value_no_file_can_be_drawn_with_is_refused_by_its_name(client: Client, tenant: str) -> None:
    picture = {"kind": "image", "fileId": "fil_00000000000000000000000000000000", "widthMm": 20, "alt": "Logo"}
    bad: list[tuple[str, dict[str, Any], str]] = [
        ("colors.accent", {"colors": {**HARBOR["colors"], "accent": "orange"}}, "invalid_piece"),
        ("chart", {"chart": ["0B3D5C"] * 7}, "invalid_piece"),
        ("headingFont", {"headingFont": "Comic Sans MS"}, "invalid_piece"),
        ("textSize", {"textSize": 30}, "invalid_piece"),
        ("header", {"header": {"left": [[picture, picture]]}}, "invalid_piece"),
        ("footer", {"footer": {"middle": []}}, "invalid_piece"),
        ("logoFileId", {"logoFileId": picture["fileId"]}, "bad_picture"),
        ("header", {"header": {"left": [[picture]]}}, "bad_picture"),
    ]
    async with client() as c:
        _signed_as(c, tenant, email=ADMIN, role="admin")
        for field, change, code in bad:
            refused = await _save(c, None, **change)
            assert _said(refused) == (422, code), (field, refused.text)
            assert refused.json()["error"]["details"]["field"] == field, refused.text
        for name in ("x" * 201, " ", "Harbor\nPine"):
            assert _said(await _save(c, None, name=name)) == (400, "validation_failed"), name
        assert _data(await c.get(BRAND, headers=OPS))["version"] is None
