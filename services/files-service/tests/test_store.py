# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""files-service's tables on PostgreSQL: the dedupe guarantee holds under concurrent completions, and every read is
held to its tenant."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import get_args

from ops_files.models import FilePurpose
from ops_files.store import AsyncEngine, FilesStore, NewUpload, NewVersion, UploadCompleted
from ops_files.store.written import Save, WrittenStore
from ops_service_kit.listing import ListParams
from ops_store import isolation

PURPOSES = get_args(FilePurpose)

DIGEST = "a" * 64
NOW = datetime(2026, 10, 17, 9, 0, tzinfo=UTC)


def _upload(file_id: str, tenant: str, team: str = "team_ops") -> NewUpload:
    return {
        "id": file_id,
        "tenant_id": tenant,
        "team": team,
        "name": "statement.pdf",
        "mime": "application/pdf",
        "size": 10,
        "purpose": "chat_attachment",
        "status": "uploading",
        "scan_status": "pending",
        "sensitivity": "confidential",
        "sensitivity_suggested": True,
        "retention_class_id": "standard",
        "immutable": False,
        "storage_backend": "local",
        "storage_container": "local",
        "storage_key": f"{tenant}/{team}/chat_attachment/2026/10/{file_id}",
        "declared_size": 10,
        "uploaded_by": "james@harborpine.example",
        "uploaded_at": NOW,
        "version_count": 0,
    }


def _available() -> UploadCompleted:
    return {
        "digest": DIGEST,
        "mime": "application/pdf",
        "sniffed_mime": None,
        "status": "available",
        "upload_expires_at": None,
        "version_count": 1,
    }


def _version(file_id: str, tenant: str) -> NewVersion:
    return {
        "version": 1,
        "digest": DIGEST,
        "size": 10,
        "storage_key": f"{tenant}/team_ops/chat_attachment/2026/10/{file_id}",
        "uploaded_by": "james@harborpine.example",
        "uploaded_at": NOW,
        "current": True,
    }


async def test_two_completions_of_the_same_bytes_leave_one_available_file(engine: AsyncEngine, tenant: str) -> None:
    store = FilesStore(engine)
    ids = [f"fil_{tenant}_one", f"fil_{tenant}_two"]
    with isolation.scope(tenant, "team_ops"):
        for file_id in ids:
            await store.insert_upload(_upload(file_id, tenant))
        results = await asyncio.gather(
            *(store.make_available(file_id, _available(), _version(file_id, tenant)) for file_id in ids)
        )
    # Exactly one completion won; the other was handed the winner's id and wrote nothing.
    assert results.count(None) == 1
    winner = ids[results.index(None)]
    loser = ids[1 - results.index(None)]
    assert results[ids.index(loser)] == winner
    with isolation.scope(tenant, "team_ops"):
        listed, _ = await store.list("team_ops", ListParams(page_size=10), purposes=PURPOSES, viewer=None)
        loser_row = await store.get(loser)
    assert [row["id"] for row in listed["data"]] == [winner]
    assert loser_row is not None and loser_row.file.status == "uploading"


async def test_the_same_bytes_in_another_team_are_a_second_file(engine: AsyncEngine, tenant: str) -> None:
    store = FilesStore(engine)
    ops, sec = f"fil_{tenant}_ops", f"fil_{tenant}_sec"
    with isolation.scope(tenant, "team_ops"):
        await store.insert_upload(_upload(ops, tenant))
        assert await store.make_available(ops, _available(), _version(ops, tenant)) is None
    with isolation.scope(tenant, "team_security"):
        await store.insert_upload(_upload(sec, tenant, team="team_security"))
        assert await store.make_available(sec, _available(), _version(sec, tenant)) is None


async def test_a_file_is_not_found_from_another_tenant(engine: AsyncEngine, tenant: str) -> None:
    store = FilesStore(engine)
    mine = f"fil_{tenant}_mine"
    with isolation.scope(tenant, "team_ops"):
        await store.insert_upload(_upload(mine, tenant))
    with isolation.scope(f"{tenant}_other", "team_ops"):
        assert await store.get(mine) is None
        assert (await store.list("team_ops", ListParams(), purposes=PURPOSES, viewer=None))[0]["pagination"][
            "total"
        ] == 0


async def test_another_persons_picture_and_document_are_neither_listed_nor_counted(
    engine: AsyncEngine, tenant: str
) -> None:
    store = FilesStore(engine)
    lena = "usr_lena"
    rows = {
        "team": ("chat_attachment", lena),
        "mine": ("written_picture", "usr_james"),
        "theirs": ("written_picture", lena),
        "letter": ("written_document", lena),
    }
    ids = {name: f"fil_{tenant}_{name}" for name in rows}
    with isolation.scope(tenant, "team_ops"):
        for name, (purpose, maker) in rows.items():
            await store.insert_upload({**_upload(ids[name], tenant), "purpose": purpose, "maker_id": maker})
            version = _version(ids[name], tenant)
            assert await store.make_available(ids[name], _available(), version, claim=False) is None
        viewer = "usr_james"
        listed, views = await store.list("team_ops", ListParams(page_size=10), purposes=PURPOSES, viewer=viewer)
        picked = await store.options("team_ops", search="", offset=0, limit=10, ids=list(ids.values()), viewer=viewer)
    seen = {ids["team"], ids["mine"]}
    assert {row["id"] for row in listed["data"]} == seen
    assert listed["pagination"]["total"] == 2 and views["all"] == 2, (listed["pagination"], views)
    assert {row.id for row in picked} == seen


async def test_the_list_of_documents_holds_only_the_callers_own(engine: AsyncEngine, tenant: str) -> None:
    store = WrittenStore(engine)
    with isolation.scope(tenant, "team_ops"):
        for name, maker in (("mine", "usr_james"), ("theirs", "usr_lena")):
            file_id = f"fil_{tenant}_{name}"
            new: NewUpload = {
                **_upload(file_id, tenant),
                "purpose": "written_document",
                "maker_id": maker,
                "status": "available",
                "scan_status": "clean",
                "version_count": 1,
            }
            save = Save(
                file_id=file_id,
                maker_id=maker,
                team="team_ops",
                rev=1,
                number=1,
                turn_id=None,
                sitting_id=None,
                run_id=None,
                thread_id=None,
                author="james@harborpine.example",
                request_hash=None,
                changed=[],
                touched=[],
                after=[],
                sources=[],
                preview=None,
                size=0,
                digest="d",
                at=NOW,
            )
            assert (
                await store.create(new, save, title=name, kind="document", type_id=None, type_version=None, pictures=())
                is None
            )
        listed = await store.summaries("team_ops", ListParams(page_size=10), maker="usr_james")
    assert [row["title"] for row in listed["data"]] == ["mine"] and listed["pagination"]["total"] == 1, listed
