# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The Word, PowerPoint and PDF files made from a written item. documents-service draws one and hands it here,
where it is a file of its own, scanned like any upload, reached only through the item and only by the item's maker."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import cast

from ops_contracts.pieces import ExportFormat
from ops_files.models import FileDetail, FileSensitivity, ScanStatus, UploadRequest
from ops_files.service import FileMissingError, NotScannedError, display_name
from ops_files.store.files import EXPORT_PURPOSE, MadeRow
from ops_files.tenant_files import TenantFiles, Who
from ops_files.written import WrittenItems
from ops_files.written_models import ExportScan, ExportScans, KeptExport
from ops_service_kit.errors import NotFound, Unprocessable
from ops_service_kit.http import Pagination
from ops_service_kit.listing import ListParams

_OFFICE = "application/vnd.openxmlformats-officedocument"
# The formats a file is made in, each with what it is served as.
MIMES = {
    "docx": f"{_OFFICE}.wordprocessingml.document",
    "pptx": f"{_OFFICE}.presentationml.presentation",
    "pdf": "application/pdf",
}


# What Windows refuses in a file name, a slash being a folder everywhere.
_REFUSED = frozenset('\\/<>:"|?*')
_NAME_LENGTH = 120


class MadeFiles:
    def __init__(self, files: TenantFiles) -> None:
        self._files = files
        self._items = WrittenItems(files)

    async def keep(
        self, who: Who, item_id: str, export_id: str, *, format: ExportFormat, version: int, data: bytes
    ) -> tuple[KeptExport, bool]:
        """The job's file, and whether this call stored it: a job has one, whatever bytes a repeat sends."""
        item = await self._items.opened(who, item_id)
        maker = str(item.file.maker_id)
        if format not in MIMES:
            raise Unprocessable("Only a Word, PowerPoint or PDF file can be made.", code="format_unavailable")
        if kept := await self._kept(who, item_id, export_id, maker):
            return kept, False
        await self._items.numbered(item_id, maker, version)
        request = UploadRequest(
            name=f"document.{format}",
            size=len(data),
            mime=MIMES[format],
            purpose=EXPORT_PURPOSE,
            sensitivity=cast("FileSensitivity", item.file.sensitivity),
        )
        done = (await self._files.write(who, request, _once(data), made=True)).file
        made = MadeRow(export_id=export_id, file_id=done.id, version=version, format=format)
        if not await self._files.add_made(item_id, who.team, made, maker=maker):
            # Another call of this job stored its file first.
            await self._files.delete(who, done.id, written=True)
            kept = await self._kept(who, item_id, export_id, maker)
            assert kept is not None
            return kept, False
        if item.hold is not None:
            await self._files.carry_hold(who, item_id, done.id, item.hold)
        stored = await self._kept(who, item_id, export_id, maker)
        assert stored is not None
        return stored, True

    async def _kept(self, who: Who, item_id: str, export_id: str, maker: str) -> KeptExport | None:
        for made in await self._files.made(item_id, export_id, maker=maker):
            file = (await self._files.owned(who, made.file_id, written=True)).file
            return KeptExport(
                file_id=file.id,
                size=file.size,
                digest=file.digest or "",
                scan_status=cast("ScanStatus", file.scan_status),
            )
        return None

    async def scans(self, who: Who, item_id: str, params: ListParams) -> ExportScans:
        maker = str((await self._items.opened(who, item_id)).file.maker_id)
        data: list[ExportScan] = []
        page = await self._files.made_page(item_id, params, maker=maker)
        for made in (MadeRow.model_validate(row) for row in page["data"]):
            with contextlib.suppress(FileMissingError):
                file = (await self._files.owned(who, made.file_id, written=True)).file
                data.append(
                    ExportScan(**made.model_dump(), size=file.size, scan_status=cast("ScanStatus", file.scan_status))
                )
        return ExportScans(
            version=await self._items.version_now(item_id, maker),
            data=data,
            pagination=Pagination.model_validate(page["pagination"]),
            facets={},
        )

    async def content(self, who: Who, item_id: str, export_id: str) -> tuple[FileDetail, AsyncIterator[bytes]]:
        """The made file named from the title it was made under; 423 until its scan says clean."""
        maker = str((await self._items.opened(who, item_id)).file.maker_id)
        found = await self._files.made(item_id, export_id, maker=maker)
        if not found:
            raise NotFound("There is no such download.")
        row = await self._files.owned(who, found[0].file_id, written=True)
        if row.file.status != "available" or row.file.scan_status != "clean":
            raise NotScannedError(f"the file's scan is {row.file.scan_status}")
        title = (await self._items.numbered(item_id, maker, found[0].version)).title
        store, _ = await self._files.placement(row)
        detail = self._files.detail(row, who).model_copy(
            update={"name": display_name(_file_name(title, found[0].format))}
        )
        return detail, store.open_read(row.file.storage_key)


def _file_name(title: str, extension: str) -> str:
    """The title as a file name every system takes, cut between words when it is long."""
    name = " ".join("".join(" " if c in _REFUSED or ord(c) < 32 else c for c in title).split())
    if len(name) > _NAME_LENGTH:
        head = name[: _NAME_LENGTH + 1]
        name = head.rsplit(" ", 1)[0] if " " in head else head[:_NAME_LENGTH]
    return f"{name.rstrip(' .') or 'document'}.{extension}"


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data
