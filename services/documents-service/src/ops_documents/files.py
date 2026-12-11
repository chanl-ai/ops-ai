# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The bytes documents-service reads, through files-service as the caller's team: a file that team cannot see
is not found, a knowledge base's file is refused to a person who may not read knowledge, one not scanned clean is
refused, and a sample's file is kept by a `test_set` reference."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field

from ops_documents.errors import FileMissingError, FileNotReadyError
from ops_files_client import FileInfo, FileNotFound, FileNotReady, FilesClient, readable_by
from ops_identity import Principal
from ops_service_kit.errors import Forbidden


@dataclass(frozen=True)
class Who:
    """The caller, from its token: tenant, the team it acts in and who it is. `creates` is documents.create in the team,
    as `can()` decides it, which a new document type needs and the console reads back as canCreate; `edits` is
    documents.edit, read back as canEdit; `manages` is documents.manage, which turning on page images needs."""

    tenant_id: str
    team: str
    actor: str
    creates: bool = True
    edits: bool = True
    manages: bool = False
    admin_teams: frozenset[str] = field(default_factory=frozenset[str])
    # The person behind a person route; None for a service and for background work, which act as the team.
    person: Principal | None = None


@dataclass
class Files:
    client: FilesClient

    async def readable(self, who: Who, file_id: str) -> FileInfo:
        try:
            info = await self.client.get(who.tenant_id, who.team, file_id)
        except FileNotFound as e:
            raise FileMissingError(file_id) from e
        if who.person is not None:
            readable_by(who.person, info, team=who.team)
        if info.scan.status != "clean":
            raise FileNotReadyError(f"{file_id} scan is {info.scan.status}")
        return info

    async def unreadable(self, who: Who, file_ids: Iterable[str]) -> set[str]:
        """The ids among `file_ids` that `who` may not read, by the same check as `readable`: a list of items made
        from files (a type's samples, examples, test results) leaves these out and counts them. files-service has no
        route that answers many ids, and only its one-file detail carries the references the knowledge check reads,
        so each distinct id is asked once, all at once. A refusal hides the item; any other failure is raised."""
        ids = list(dict.fromkeys(file_ids))

        async def refused(file_id: str) -> bool:
            try:
                await self.readable(who, file_id)
            except (Forbidden, FileMissingError, FileNotReadyError):
                return True
            return False

        answers = await asyncio.gather(*(refused(i) for i in ids))
        return {i for i, no in zip(ids, answers, strict=True) if no}

    async def read(self, who: Who, file: FileInfo) -> bytes:
        try:
            return await self.client.read(who.tenant_id, who.team, file.id)
        except FileNotFound as e:
            raise FileMissingError(file.id) from e
        except FileNotReady as e:
            raise FileNotReadyError(str(e)) from e

    async def keep(self, who: Who, file_id: str, *, ref_id: str, name: str) -> None:
        """Files keeps the file while a sample names it (files 5.3.4)."""
        try:
            await self.client.attach(who.tenant_id, who.team, file_id, type="test_set", ref_id=ref_id, name=name)
        except FileNotFound as e:
            raise FileMissingError(file_id) from e
        except FileNotReady as e:
            raise FileNotReadyError(str(e)) from e

    async def release(self, who: Who, file_id: str, *, ref_id: str) -> None:
        try:
            await self.client.detach(who.tenant_id, who.team, file_id, type="test_set", ref_id=ref_id)
        except FileNotFound:
            return  # the file is gone already, and so is its reference
