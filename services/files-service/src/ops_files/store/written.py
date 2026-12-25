# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The rows of written documents. Each revision is one `file_versions` row and one `written_revisions` row, committed
with the file's own row in one transaction. Of two writers who composed from the same newest revision, one commits:
the file's row is held while the newest number is read again, and (file_id, version) is the primary key."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_files.store.files import (
    ROLE,
    SYSTEM_ROLE,
    NewUpload,
    NewVersion,
    UploadClaim,
    file_idempotency,
    file_versions,
    files,
    held_claim,
    written_revisions,
)
from ops_service_kit.http import Out
from ops_store import isolation
from ops_store.dialect import locked
from ops_store.rows import rows
from ops_store.store import Store
from ops_store.team_scope import team_visible


class RevisionRow(Out):
    """A row of `written_revisions`, every column; `version` is the revision."""

    file_id: str
    version: int
    tenant_id: str
    team: str
    number: int
    turn_id: str | None
    run_id: str | None
    thread_id: str | None
    author: str
    author_kind: Literal["person"]
    title: str
    section_key: str | None
    type_id: str | None
    type_version: int | None
    sections: list[dict[str, JsonValue]]
    sources: dict[str, list[dict[str, JsonValue]]]
    created_at: datetime


class Writer(Out):
    """Who wrote a revision, and in which turn."""

    turn_id: str | None
    author: str


class WrittenStore(Store):
    role = ROLE
    system_role = SYSTEM_ROLE

    async def revision(self, file_id: str, number: int | None = None) -> RevisionRow | None:
        """One revision, the newest when none is named."""
        t = written_revisions
        where = [t.c.tenant_id == isolation.tenant(), t.c.file_id == file_id, team_visible(t)]
        if number is not None:
            where.append(t.c.version == number)
        async with self.tx() as c:
            found = await rows(c, sa.select(t).where(*where).order_by(t.c.version.desc()).limit(1), RevisionRow)
        return found[0] if found else None

    async def later(self, file_id: str, after: int) -> list[Writer]:
        """The turn and author of each revision written after revision `after`."""
        t = written_revisions
        q = sa.select(t.c.turn_id, t.c.author).where(
            t.c.tenant_id == isolation.tenant(), t.c.file_id == file_id, t.c.version > after, team_visible(t)
        )
        async with self.tx() as c:
            return await rows(c, q, Writer)

    async def holds(self, file_id: str, key: str) -> bool:
        """Whether a version of the file is stored under `key`. The file's row is taken first, so an append whose
        commit is still in flight is waited for."""
        tenant = isolation.tenant()
        f, v = files, file_versions
        held = sa.select(f.c.id).where(f.c.tenant_id == tenant, f.c.id == file_id, team_visible(f))
        q = sa.select(v.c.version).where(v.c.tenant_id == tenant, v.c.file_id == file_id, v.c.storage_key == key)
        async with self.tx() as c:
            await c.execute(locked(held, f))
            return (await c.execute(q)).first() is not None

    async def create(
        self, new: NewUpload, version: NewVersion, revision: RevisionRow, *, claim: UploadClaim | None = None
    ) -> tuple[str, str] | None:
        """A new document: the file, already scanned clean since this service rendered its text, and revision 1. Its
        source key is its own id and it claims no digest, so two with the same text stay two files. `claim` is its
        Idempotency-Key: when another file holds it, nothing is written and (that file's id, its request hash) is
        answered."""
        row = {**new, "source_scope": "written", "source_key_hash": new["id"], "digest": version["digest"]}
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    if claim is not None:
                        await c.execute(
                            sa.insert(file_idempotency).values(
                                tenant_id=new["tenant_id"],
                                key_hash=claim["key_hash"],
                                request_hash=claim["request_hash"],
                                file_id=new["id"],
                                created_at=new["uploaded_at"],
                            )
                        )
                    await c.execute(
                        sa.insert(files).values(scan_engine="server", scan_at=version["uploaded_at"], **row)
                    )
                    await self._insert(c, version, revision)
            except IntegrityError:
                held = await held_claim(c, claim["key_hash"]) if claim is not None else None
                if held is None:
                    raise
                return held
        return None

    async def append(self, version: NewVersion, revision: RevisionRow, *, sensitivity: str) -> bool:
        """Writes `revision` when the one before it is still the newest; False, writing nothing, when another writer
        got there first or the file is gone. `sensitivity` is the file's level with this revision's sources."""
        tenant, file_id = isolation.tenant(), revision.file_id
        f, t, v = files, written_revisions, file_versions
        where = (f.c.tenant_id == tenant, f.c.id == file_id, team_visible(f))
        newest = sa.select(sa.func.max(t.c.version)).where(t.c.tenant_id == tenant, t.c.file_id == file_id)
        async with self.tx() as c:
            if (await c.execute(locked(sa.select(f.c.id).where(*where), f))).first() is None:
                return False
            if (await c.execute(newest)).scalar_one() != revision.version - 1:
                return False
            try:
                async with self.attempt(c):
                    await c.execute(
                        sa.update(v).where(v.c.tenant_id == tenant, v.c.file_id == file_id).values(current=False)
                    )
                    await self._insert(c, version, revision)
                    await c.execute(
                        sa.update(f)
                        .where(*where)
                        .values(
                            size=version["size"],
                            declared_size=version["size"],
                            digest=version["digest"],
                            storage_key=version["storage_key"],
                            version_count=revision.version,
                            sensitivity=sensitivity,
                        )
                    )
            except IntegrityError:
                return False
        return True

    @staticmethod
    async def _insert(c: AsyncConnection, version: NewVersion, revision: RevisionRow) -> None:
        await c.execute(
            sa.insert(file_versions).values(
                file_id=revision.file_id,
                tenant_id=revision.tenant_id,
                team=revision.team,
                scan_status="clean",
                scan_at=version["uploaded_at"],
                **version,
            )
        )
        await c.execute(sa.insert(written_revisions).values(**revision.model_dump()))
