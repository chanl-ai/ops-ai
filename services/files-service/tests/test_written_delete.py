# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Deleting a written item and bringing it back within 30 days. By failure mode: a deleted item still answering; a
held one deleted; a service deleting; bring back losing content; the sweep taking too early, too much or too little;
a reply's card naming a deleted item."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ops_files.service import FileMissingError
from ops_files.tenant_files import TenantFiles
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, edited, memo, read, text
from tests.test_written_access import _said, _signed_as  # pyright: ignore[reportPrivateUsage]
from tests.test_written_export import _app, _content, _keep, _service, _word  # pyright: ignore[reportPrivateUsage]

client = test_api.client


async def test_a_deleted_item_answers_no_route_and_only_its_maker_is_told(client: Client, tenant: str) -> None:
    async with client() as c:
        doc, revision, (cash, _, _) = await memo(c)
        saved = await edited(c, doc, [{"op": "delete", "id": cash}], base=revision, turn="turn_cut")
        gone = _data(await c.delete(f"{WRITTEN}/{doc}", headers=OPS))
        assert gone["restorableUntil"]
        edit = {
            "baseRevision": saved["revision"],
            "sittingId": "tab_one",
            "ops": [{"op": "setTitle", "title": "Again"}],
        }
        undo = {"baseRevision": saved["revision"]}
        answers = [
            await c.get(f"{WRITTEN}/{doc}", headers=OPS),
            await c.get(f"{WRITTEN}/{doc}/changes", params={"since": saved["revision"]}, headers=OPS),
            await c.post(f"{WRITTEN}/{doc}/edits", json=edit, headers=OPS),
            await c.get(f"{WRITTEN}/{doc}/turns/turn_cut/changes", headers=OPS),
            await c.post(f"{WRITTEN}/{doc}/turns/turn_cut/undo", json=undo, headers=OPS),
            await c.delete(f"{WRITTEN}/{doc}", headers=OPS),
        ]
        assert [_said(r) for r in answers] == [(404, "item_deleted")] * len(answers)
        assert _data(await c.get(WRITTEN, headers=OPS))["data"] == []
        listed = _data(await c.get(WRITTEN, params={"deleted": True}, headers=OPS))["data"]
        assert [(x["id"], x["restorableUntil"] is not None) for x in listed] == [(doc, True)]
        (turn,) = _data(await c.get(f"{WRITTEN}/turns", params={"ids": "turn_cut"}, headers=OPS))["turns"]
        (item,) = turn["items"]
        assert (item["title"], item["unavailable"], item["undo"]["ok"]) == ("", "deleted", False)
        once = {**OPS, "Idempotency-Key": "make-once"}
        body = {"kind": "document", "title": "Twice", "pieces": [text("Once.")]}
        twin = _data(await c.post(WRITTEN, json=body, headers=once))["id"]
        _data(await c.delete(f"{WRITTEN}/{twin}", headers=OPS))
        again = await c.post(WRITTEN, json=body, headers=once)
        assert (again.status_code, again.json()["error"]["details"]) == (409, {"deleted": True}), again.text
        _signed_as(c, tenant, email="maya@harborpine.example", role="admin")
        assert _said(await c.get(f"{WRITTEN}/{doc}", headers=OPS)) == (404, "not_found")
        assert _data(await c.get(WRITTEN, params={"deleted": True}, headers=OPS))["data"] == []


async def test_a_held_item_and_a_service_deleting_are_refused(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        doc, _, _ = await memo(c)
        assert (await c.delete(f"{WRITTEN}/{doc}", headers=await _service(tenant))).status_code == 403
        hold = {"ids": [doc], "hold": True, "reason": "audit"}
        _data(await c.post("/v1/files/legal-hold", json=hold, headers=OPS))
        assert _said(await c.delete(f"{WRITTEN}/{doc}", headers=OPS)) == (409, "held")
        shown = (await read(c, doc))["can"]["delete"]
        assert shown == {"ok": False, "code": "held", "reason": "This document is under a hold."}


async def test_bringing_one_back_gives_it_as_it_was_and_is_safe_to_repeat(client: Client) -> None:
    async with client() as c:
        doc, _, _ = await memo(c)
        before = await read(c, doc)
        assert before["can"]["delete"]["ok"]
        _data(await c.delete(f"{WRITTEN}/{doc}", headers=OPS))
        first = _data(await c.post(f"{WRITTEN}/{doc}/undelete", headers=OPS))
        assert first == _data(await c.post(f"{WRITTEN}/{doc}/undelete", headers=OPS))
        assert first == {"id": doc, "revision": before["revision"], "version": before["version"]}
        assert await read(c, doc) == before


async def test_the_sweep_takes_only_what_is_past_its_days_and_not_held(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        doc, _, _ = await memo(c)
        held, _, _ = await memo(c)
        download = _data(await _keep(c, await _service(tenant), doc, "exp_1", _word()))["fileId"]
        for item in (doc, held):
            _data(await c.delete(f"{WRITTEN}/{item}", headers=OPS))
        hold = {"ids": [held], "hold": True, "reason": "audit"}
        assert _data(await c.post("/v1/files/legal-hold", json=hold, headers=OPS))["updated"] == [held]
        files: TenantFiles = _app(c).state.files
        today = datetime.now(UTC).date()
        await files.purge_released(today + timedelta(days=29))
        early = _data(await c.get(WRITTEN, params={"deleted": True}, headers=OPS))["data"]
        assert {x["id"] for x in early} == {doc, held}, "nothing is removed before its days end"
        # Other tests' deleted items are swept by the same pass, so the number it answers is not this test's.
        await files.purge_released(today + timedelta(days=31))
        assert _said(await c.get(f"{WRITTEN}/{doc}", headers=OPS)) == (404, "item_deleted")
        assert _said(await c.post(f"{WRITTEN}/{doc}/undelete", headers=OPS)) == (404, "item_deleted")
        listed = _data(await c.get(WRITTEN, params={"deleted": True}, headers=OPS))["data"]
        assert [x["id"] for x in listed] == [held]
        assert _said(await c.get(_content(doc), headers=OPS)) == (404, "item_deleted")
        with isolation.scope(tenant, "team_ops"), pytest.raises(FileMissingError):
            await files.owned_row(download)
        _data(await c.post(f"{WRITTEN}/{held}/undelete", headers=OPS))
        assert (await read(c, held))["id"] == held
