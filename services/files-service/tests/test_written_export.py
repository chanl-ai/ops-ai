# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A Word file made from a written item: who reaches it, when it is given, what it was made from, and what documents-
service may open for the person it draws for. One test per way it could go wrong."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access import BUILTIN_GRIDS, encode_grid
from ops_files.__main__ import files_config
from ops_files.store.files import files as files_table
from ops_files.store.files import service_outbox
from ops_files.store.watches import WatchesStore
from ops_files.tenant_files import TenantFiles, Who
from ops_identity.service_keys import dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import mint
from ops_service_kit.settings import Settings
from ops_store import isolation
from tests import test_api
from tests.test_api import OPS, Client, _data, sign_in  # pyright: ignore[reportPrivateUsage]
from tests.test_written import WRITTEN, create, edit, read, text
from tests.test_written_access import (
    MAKER,
    _app,  # pyright: ignore[reportPrivateUsage]
    _private,  # pyright: ignore[reportPrivateUsage]
    _said,  # pyright: ignore[reportPrivateUsage]
    _signed_as,  # pyright: ignore[reportPrivateUsage]
)

# The files tests' app fixture, defined beside the API tests.
client = test_api.client

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
OTHER = "lena@harborpine.example"


def _word(words: str = "Cash is 18%.") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        # A fixed date on each entry: a name alone is stamped with the time, and two calls then give other bytes.
        z.writestr(zipfile.ZipInfo("[Content_Types].xml"), "<Types/>")
        z.writestr(zipfile.ZipInfo("word/document.xml"), f"<w:document>{words}</w:document>")
    return out.getvalue()


async def _service(
    tenant: str, *, email: str | None = MAKER, name: str = "documents", scopes: str = "", sub: str = ""
) -> dict[str, str]:
    """A service's call, naming the person in `email` when one is named."""
    token = service_token(
        dev_service_signer(),
        service=name,
        audience="files",
        tenant_id=tenant,
        scopes=scopes.split() or ["files:letters", "files:view"],
        team_id="team_ops",
        ttl_s=TEST_TOKEN_TTL_S,
    )
    headers = {"Authorization": f"Bearer {token}"}
    if email is not None:
        claims = {
            "sub": sub or f"usr_{email.split('@', maxsplit=1)[0]}",
            "email": email,
            "name": email,
            "tenant_id": tenant,
            "team_id": "team_ops",
            "kind": "acting_for",
            "act": {"sub": f"service:{name}"},
            "aud": "files",
            # What platform-service says the person may do.
            "roles": {"team_ops": "builder"},
            "access": {"team_ops": ["builder"]},
            "grids": {"builder": encode_grid(BUILTIN_GRIDS["builder"])},
        }
        headers["X-Acting-For"] = mint(claims, dev_service_signer(), ttl_s=TEST_TOKEN_TTL_S)
    return headers


async def _keep(
    c: httpx.AsyncClient, headers: dict[str, str], doc: str, job: str, data: bytes, *, version: int = 1
) -> httpx.Response:
    return await c.put(
        f"/v1/files/written/{doc}/exports/{job}",
        params={"format": "docx", "version": version},
        content=data,
        headers={**headers, "Content-Type": DOCX},
    )


def _content(doc: str, job: str = "exp_1") -> str:
    return f"/v1/files/written/{doc}/exports/{job}/content"


async def test_a_made_file_is_reached_by_its_maker_alone(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        doc = (await create(c, [text("Cash is 18%.")], title="Harbor review"))["id"]
        kept = await _keep(c, await _service(tenant), doc, "exp_1", _word())
        assert kept.status_code == 201, kept.text
        file_id = _data(kept)["fileId"]
        got = await c.get(_content(doc), headers=OPS)
        assert (got.status_code, got.content) == (200, _word()), got.text[:200]
        assert "Harbor%20review.docx" in got.headers["content-disposition"] or (
            "Harbor review.docx" in got.headers["content-disposition"]
        )
        general = [
            await c.get(f"/v1/files/{file_id}", headers=OPS),
            await c.get(f"/v1/files/{file_id}/content", headers=OPS),
            await c.get(f"/v1/files/{file_id}/content", headers=await _service(tenant)),
            await c.delete(f"/v1/files/{file_id}", headers=OPS),
        ]
        assert [r.status_code for r in general] == [404] * 4, [r.text[:80] for r in general]
        assert file_id not in (await c.get("/v1/files", headers=OPS)).text
        # Only documents-service, naming the maker, puts one; only the maker fetches one.
        # The maker's address under another id is another person, as dev sign-in's `dev:<email>` is.
        renamed = await _service(tenant, sub=f"dev:{MAKER}")
        assert _said(await c.get(f"/v1/files/written/{doc}/exports", headers=renamed)) == (404, "not_found")
        theirs = await _service(tenant, email=OTHER)
        assert _said(await _keep(c, theirs, doc, "exp_2", _word())) == (404, "not_found")
        assert _said(await c.get(f"/v1/files/written/{doc}/exports", headers=theirs)) == (404, "not_found")
        for headers in (OPS, await _service(tenant, email=None), await _service(tenant, name="tools")):
            refused = await _keep(c, headers, doc, "exp_2", _word())
            assert refused.status_code == 403, refused.text
        assert (await c.get(_content(doc), headers=await _service(tenant))).status_code == 403
        body = {"name": "x.docx", "size": 10, "mime": DOCX, "purpose": "written_export"}
        assert (await c.post("/v1/files/uploads", json=body, headers=OPS)).status_code == 400
        _signed_as(c, tenant, email=OTHER, role="admin")
        assert _said(await c.get(_content(doc), headers=OPS)) == (404, "not_found")


async def test_a_made_file_is_not_given_before_its_scan_says_clean(client: Client, tenant: str) -> None:
    async with client(scanning="hook") as c:
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        kept = _data(await _keep(c, await _service(tenant), doc, "exp_1", _word()))
        assert kept["scanStatus"] == "pending"
        assert _said(await c.get(_content(doc), headers=OPS)) == (423, "locked")


async def test_what_a_file_was_made_from_takes_no_more_typing(client: Client, tenant: str) -> None:
    """A sitting that goes on after the download opens a version of its own."""
    async with client() as c:
        made = await create(c, [text("Cash is 18%.")])
        doc, cash = made["id"], made["pieces"][0]["id"]
        first = _data(
            await edit(c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 19%.")}], base=1, sitting="s1")
        )
        version = (await read(c, doc))["version"]
        close = f"/v1/files/written/{doc}/versions/{version}/close"
        service = await _service(tenant)
        for _ in range(2):
            closed = await c.post(close, headers=service)
            assert (closed.status_code, _data(closed)) == (200, {"version": version}), closed.text
        for headers in (OPS, await _service(tenant, name="tools")):
            assert (await c.post(close, headers=headers)).status_code == 403
        assert _said(await c.post(close, headers=await _service(tenant, email=OTHER))) == (404, "not_found")
        gone = f"/v1/files/written/{doc}/versions/99/close"
        assert _said(await c.post(gone, headers=service)) == (404, "version_not_found")
        base = first["revision"]
        await edit(c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 20%.")}], base=base, sitting="s1")
        assert (await read(c, doc))["version"] == version + 1
        was = _data(await c.get(f"{WRITTEN}/{doc}", params={"version": version}, headers=OPS))
        assert (was["version"], was["pieces"][0]["text"]) == (version, "Cash is 19%."), was


async def test_a_job_keeps_one_file_and_each_job_its_own(client: Client, tenant: str) -> None:
    async with client() as c:
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        service = await _service(tenant)
        first = _data(await _keep(c, service, doc, "exp_1", _word()))
        again = await _keep(c, service, doc, "exp_1", _word("Something else."))
        assert (again.status_code, _data(again)) == (200, first), again.text
        assert (await c.get(_content(doc), headers=OPS)).content == _word()
        # The same bytes from another job are another file: a made file claims no digest.
        second = _data(await _keep(c, service, doc, "exp_2", _word()))
        assert second["fileId"] != first["fileId"]
        listed = _data(await c.get(f"/v1/files/written/{doc}/exports", headers=service))
        assert (listed["version"], [(x["exportId"], x["scanStatus"]) for x in listed["data"]]) == (
            1,
            [("exp_1", "clean"), ("exp_2", "clean")],
        ), listed
        # A page at a time, or the named jobs alone.
        url = f"/v1/files/written/{doc}/exports"
        page = _data(await c.get(url, params={"pageSize": 1, "page": 2}, headers=service))
        assert [x["exportId"] for x in page["data"]] == ["exp_2"], page
        assert (page["pagination"]["total"], page["pagination"]["hasNext"]) == (2, False), page
        named = _data(await c.get(url, params={"ids": ["exp_2", "exp_9"]}, headers=service))
        assert [x["exportId"] for x in named["data"]] == ["exp_2"], named


async def test_documents_service_draws_the_makers_own_picture_and_nothing_else(client: Client, tenant: str) -> None:
    async with client() as c:
        mine = (await _private(c))["file"]["id"]
        team = (await _private(c, "team.png", "chat_attachment"))["file"]["id"]
        _signed_as(c, tenant, email=OTHER)
        theirs = (await _private(c))["file"]["id"]
        sign_in(_app(c), tenant, "builder", email=MAKER)
        named = await _service(tenant)
        assert (await c.get(f"/v1/files/{mine}/content", headers=named)).status_code == 200
        assert (await c.get(f"/v1/files/{theirs}/content", headers=named)).status_code == 404
        refused: list[dict[str, str]] = [
            await _service(tenant, email=None),
            await _service(tenant, name="tools"),
            await _service(tenant, scopes="files:view"),
        ]
        for headers in refused:
            got = await c.get(f"/v1/files/{mine}/content", headers=headers)
            assert got.status_code == 404, got.text[:120]
        # The header alone opens no team file: the route still asks what it asked.
        letters_only = await _service(tenant, scopes="files:letters")
        for file_id in (team, mine):
            assert (await c.get(f"/v1/files/{file_id}/content", headers=letters_only)).status_code == 403


async def test_holding_and_deleting_a_document_cover_its_made_files(client: Client, tenant: str) -> None:
    async with client(role="admin") as c:
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        service = await _service(tenant)
        before = _data(await _keep(c, service, doc, "exp_1", _word()))["fileId"]
        files: TenantFiles = _app(c).state.files
        who = Who(tenant_id=tenant, team="team_ops", actor=MAKER, admin_teams=frozenset({"team_ops"}))

        async def held(*ids: str) -> list[Any]:
            with isolation.scope(tenant, "team_ops"):
                return [(await files.owned(who, i, written=True)).hold is not None for i in ids]

        body = {"ids": [doc], "hold": True, "reason": "a complaint"}
        said = _data(await c.post("/v1/files/legal-hold", json=body, headers=OPS))
        assert said["updated"] == [doc], said
        after = _data(await _keep(c, service, doc, "exp_2", _word("Later.")))["fileId"]
        assert await held(before, after) == [True, True]
        _data(await c.post("/v1/files/legal-hold", json={**body, "hold": False}, headers=OPS))
        assert await held(before, after) == [False, False]
        with isolation.scope(tenant, "team_ops"):
            await files.delete(who, doc, written=True)
            assert await files.made(doc) == []
        for file_id in (before, after):
            try:
                await held(file_id)
            except Exception as e:
                assert type(e).__name__ == "FileMissingError", e
            else:
                raise AssertionError(f"{file_id} outlived its document")


async def test_a_download_takes_the_documents_hold_as_it_stands(
    client: Client, tenant: str, engine: AsyncEngine
) -> None:
    """A download of a held document carries that hold: who placed it and when stay, the copy is logged as the
    service's own act, and lifting the document's hold lifts the copy."""
    async with client(role="admin") as c:
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        service = await _service(tenant)
        files: TenantFiles = _app(c).state.files
        counsel = "counsel@harborpine.example"
        who = Who(tenant_id=tenant, team="team_ops", actor=counsel, admin_teams=frozenset({"team_ops"}))
        with isolation.scope(tenant, "team_ops"):
            await files.set_legal_hold(who, [doc], hold=True, reason="a complaint")
        made = _data(await _keep(c, service, doc, "exp_1", _word()))["fileId"]
        with isolation.scope(tenant, "team_ops"):
            on_doc, on_copy = [(await files.owned(who, i, written=True)).hold for i in (doc, made)]
            async with WatchesStore(engine).tx() as conn:
                q = sa.select(service_outbox.c.actor, service_outbox.c.payload)
                rows = (await conn.execute(q.where(service_outbox.c.name == "audit.recorded"))).all()
        assert on_doc is not None and on_copy is not None
        assert (on_copy.placed_by, on_copy.placed_at, on_copy.reason) == (counsel, on_doc.placed_at, "a complaint")
        logged = [(a, p["action"], p["detail"]["documentId"]) for a, p in rows if p["targetId"] == made]
        assert logged == [("system", "files.legal_hold.carried", doc)]
        lift = {"ids": [doc], "hold": False, "reason": "closed"}
        _data(await c.post("/v1/files/legal-hold", json=lift, headers=OPS))
        with isolation.scope(tenant, "team_ops"):
            assert (await files.owned(who, made, written=True)).hold is None


async def test_a_made_file_goes_after_the_days_it_is_kept(
    client: Client, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(test_api, "CONFIG", files_config(Settings(written_export_keep_days=30)))
    async with client() as c:
        files: TenantFiles = _app(c).state.files
        today = datetime.now(UTC).date()
        # It counts every team's files, so what earlier tests deleted goes first.
        await files.purge_released(today + timedelta(days=31))
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        _data(await _keep(c, await _service(tenant), doc, "exp_1", _word()))
        assert await files.purge_released(today + timedelta(days=29)) == 0
        assert await files.purge_released(today + timedelta(days=31)) == 1
        assert _said(await c.get(_content(doc), headers=OPS)) == (404, "not_found")
        assert (await read(c, doc))["id"] == doc, "the document itself stays"


async def test_a_document_with_no_maker_opens_for_nobody(client: Client, engine: AsyncEngine, tenant: str) -> None:
    async with client(role="admin") as c:
        doc = (await create(c, [text("Cash is 18%.")]))["id"]
        with isolation.scope(tenant, "team_ops"):
            async with isolation.isolated_tx(engine) as db:
                mine = (files_table.c.tenant_id == tenant, files_table.c.id == doc)
                await db.execute(sa.update(files_table).where(*mine).values(maker_id=None))
        assert _said(await c.get(f"{WRITTEN}/{doc}", headers=OPS)) == (404, "not_found")
