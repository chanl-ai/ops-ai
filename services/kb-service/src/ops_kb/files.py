"""Where a source's uploaded files are kept, behind one adapter: a source holds file ids, `FileIntake.put` stores an
upload and `FileIntake.read` gives its bytes back at sync. kb-service has no upload store of its own.

`FilesServiceIntake` stores through files-service (`ops_files_client`), the store every service shares; kb-service
uses it when `files_url` (OPS_FILES_URL) names files-service. `make up` sets it for kb-service (scripts/stack.sh, the
kb start line) and so does the use-case harness; unset, kb-service falls back to `KnowledgeFiles`.
`KnowledgeFiles` keeps files in a directory under `kb_files_dir`, for tests and a kb-service run without
files-service. kb-service never imports files-service's own code (tests/test_boundary.py). File ids from one are
unknown to the other, so switching a deployment re-uploads its files (the dev seed does this for the demo bases).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import AsyncIterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel, ValidationError

from ops_files_client import FileNotFound, FileNotReady, FilesClient, FilesRefused, Purpose
from ops_service_kit.errors import ServiceUnavailable
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings


class FileMissing(Exception):
    """The file id is not in storage, or not in this team."""


class FileNotScanned(Exception):
    """The file is stored but not yet scanned clean, so it cannot be read; a later sync reads it."""


@dataclass(frozen=True)
class Stored:
    file_id: str
    name: str
    mime: str
    size: int
    digest: str
    deduplicated: bool
    uploaded_at: datetime | None = None


class FileRejected(FileNotScanned):
    """The scan refused the file (infected, or the scan failed), so it is never read unless Files clears it; it carries
    what Files says of the file, so a sync can mark the document that version belongs to."""

    def __init__(self, stored: Stored, verdict: str) -> None:
        super().__init__(stored.file_id)
        self.stored, self.verdict = stored, verdict


class FileIntake(Protocol):
    async def put(
        self,
        tenant: str,
        team: str,
        data: bytes | AsyncIterable[bytes],
        *,
        name: str,
        mime: str,
        actor: str,
        purpose: Purpose = ...,
        size: int | None = None,
    ) -> Stored:
        """Stores bytes under `purpose` (`knowledge_source` by default; `knowledge_snapshot` for content a source
        fetched), read as they arrive when `data` is not bytes, `size` of them; ValueError when files refuses them (too
        large for the purpose, empty, a type it does not take)."""
        ...

    async def read(self, tenant: str, team: str, file_id: str) -> tuple[str, str, bytes]:
        """(name, mime, bytes); FileMissing when there is no such file, FileNotScanned before it is clean."""
        ...

    async def describe(self, tenant: str, team: str, file_id: str) -> Stored:
        """The file's name, type, size and content digest, without its bytes; FileMissing and FileNotScanned as
        `read`. The digest is the one documents-service keys the file's reading by."""
        ...

    async def use(self, tenant: str, team: str, file_id: str, *, source_id: str, source_name: str) -> str:
        """Records that the source reads a file already stored in `team` and returns its name; FileMissing when the
        team has no such file, FileNotScanned when it is not scanned clean."""
        ...

    async def release(self, tenant: str, team: str, file_id: str, *, source_id: str) -> None:
        """Removes the source's reference to the file; a file or reference already gone is not an error."""
        ...


def _unavailable(e: FilesRefused | httpx.HTTPError, doing: str) -> ServiceUnavailable:
    """What a person reads when files-service refuses or cannot be reached: which store failed, that nothing changed,
    and what to do, rather than a generic server error."""
    why = f"it refused the request ({e.status} {e.code})" if isinstance(e, FilesRefused) else "it could not be reached"
    return ServiceUnavailable(
        f"The file store could not {doing}: {why}. Nothing was changed; try again in a minute, and tell an admin if it "
        "keeps happening.",
        code="files_unavailable",
    )


class FilesServiceIntake:
    def __init__(self, client: FilesClient) -> None:
        self._client = client

    async def put(
        self,
        tenant: str,
        team: str,
        data: bytes | AsyncIterable[bytes],
        *,
        name: str,
        mime: str,
        actor: str,
        purpose: Purpose = "knowledge_source",
        size: int | None = None,
    ) -> Stored:
        # files-service's purpose limits decide the size and type; kb-service sets none of its own.
        try:
            stored = await self._client.write(
                tenant, team, data, name=name, mime=mime, purpose=purpose, uploaded_by=actor, size=size
            )
        except FileNotReady as e:
            raise ValueError(str(e)) from e
        except (FilesRefused, httpx.HTTPError) as e:
            raise _unavailable(e, "store the file") from e
        f = stored.file
        return Stored(f.id, f.name, f.mime, f.size, f.digest, stored.deduplicated)

    async def read(self, tenant: str, team: str, file_id: str) -> tuple[str, str, bytes]:
        try:
            info = await self._client.get(tenant, team, file_id)
            return info.name, info.mime, await self._client.read(tenant, team, file_id)
        except FileNotFound as e:
            raise FileMissing(file_id) from e
        except FileNotReady as e:
            raise FileNotScanned(file_id) from e
        except (FilesRefused, httpx.HTTPError) as e:
            raise _unavailable(e, "read this source's files") from e

    async def describe(self, tenant: str, team: str, file_id: str) -> Stored:
        try:
            info = await self._client.get(tenant, team, file_id)
        except FileNotFound as e:
            raise FileMissing(file_id) from e
        except (FilesRefused, httpx.HTTPError) as e:
            raise _unavailable(e, "read this source's files") from e
        stored = Stored(info.id, info.name, info.mime, info.size, info.digest, False, info.uploaded_at)
        if info.scan.status in ("infected", "failed"):
            raise FileRejected(stored, info.scan.status)
        if info.scan.status != "clean":
            raise FileNotScanned(file_id)
        return stored

    async def use(self, tenant: str, team: str, file_id: str, *, source_id: str, source_name: str) -> str:
        # The reference keeps the file in Files while the source reads it; attaching the same source again is a no-op.
        try:
            info = await self._client.attach(tenant, team, file_id, type="source", ref_id=source_id, name=source_name)
        except FileNotFound as e:
            raise FileMissing(file_id) from e
        except FileNotReady as e:
            raise FileNotScanned(file_id) from e
        except (FilesRefused, httpx.HTTPError) as e:
            raise _unavailable(e, "add the file") from e
        return info.name

    async def release(self, tenant: str, team: str, file_id: str, *, source_id: str) -> None:
        try:
            with contextlib.suppress(FileNotFound):
                await self._client.detach(tenant, team, file_id, type="source", ref_id=source_id)
        except (FilesRefused, httpx.HTTPError) as e:
            raise _unavailable(e, "let go of the file") from e


class _Storage(BaseModel):
    key: str


class _Stored(BaseModel):
    """A file's record as the local folder keeps it: files-service's own row (with its storage key) or the older
    blob record (keyed by its digest)."""

    id: str | None = None
    file_id: str | None = None
    status: str | None = None
    storage: _Storage | None = None
    name: str
    mime: str
    size: int
    digest: str
    team: str


@dataclass(frozen=True)
class _Record:
    stored: Stored
    team: str
    bytes_at: Path


class KnowledgeFiles:
    """Files in a directory: each file's bytes under its digest and its record as JSON, so a restart keeps every
    uploaded file readable. One team's identical upload is stored once, under its first name, as files-service does.

    Older directories hold the files-service library's layout: a StoredFile record (`id`, `storage.key`)
    with the bytes at `objects/data/<key>`. Both are read, so a stack that has not moved to files-service keeps its
    files; new uploads use the digest layout."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._blobs = root / "blobs"
        self._records = root / "records"
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._records.mkdir(parents=True, exist_ok=True)

    def _load(self, path: Path) -> _Record | None:
        try:
            rec = _Stored.model_validate_json(path.read_text())
        except ValidationError:
            return None
        if rec.storage is not None and rec.id is not None:
            if rec.status != "available":
                return None
            at = self._root / "objects" / "data" / rec.storage.key
            file_id = rec.id
        else:
            at = self._blobs / rec.digest
            file_id = str(rec.file_id)
        # A record is written once, when its file is uploaded.
        uploaded_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        stored = Stored(file_id, rec.name, rec.mime, rec.size, rec.digest, False, uploaded_at)
        return _Record(stored, rec.team, at)

    async def put(
        self,
        tenant: str,
        team: str,
        data: bytes | AsyncIterable[bytes],
        *,
        name: str,
        mime: str,
        actor: str,
        purpose: Purpose = "knowledge_source",
        size: int | None = None,
    ) -> Stored:
        # One store per deployment under kb_files_dir: the tenant is not part of a file's key here, nor the purpose.
        del purpose
        if not isinstance(data, bytes):
            data = b"".join([chunk async for chunk in data])
            if len(data) != size:
                raise ValueError(f"The file holds {len(data)} bytes, not the {size} it was said to.")
        digest = hashlib.sha256(data).hexdigest()
        for path in self._records.glob("*.json"):
            rec = self._load(path)
            if rec is not None and rec.team == team and rec.stored.digest == digest and rec.bytes_at.exists():
                return replace(rec.stored, deduplicated=True)
        stored = Stored(new_id("fil"), name, mime, len(data), digest, False)
        (self._blobs / digest).write_bytes(data)
        (self._records / f"{stored.file_id}.json").write_text(json.dumps({**asdict(stored), "team": team}))
        return stored

    async def read(self, tenant: str, team: str, file_id: str) -> tuple[str, str, bytes]:
        path = self._records / f"{file_id}.json"
        if not file_id.replace("_", "").isalnum() or not path.exists():
            raise FileMissing(file_id)
        rec = self._load(path)
        if rec is None or rec.team != team or not rec.bytes_at.exists():
            raise FileMissing(file_id)
        return rec.stored.name, rec.stored.mime, rec.bytes_at.read_bytes()

    async def describe(self, tenant: str, team: str, file_id: str) -> Stored:
        path = self._records / f"{file_id}.json"
        if not file_id.replace("_", "").isalnum() or not path.exists():
            raise FileMissing(file_id)
        rec = self._load(path)
        if rec is None or rec.team != team or not rec.bytes_at.exists():
            raise FileMissing(file_id)
        return rec.stored

    async def use(self, tenant: str, team: str, file_id: str, *, source_id: str, source_name: str) -> str:
        # No scan and no references in this store: a file of the team is always readable. Named from its record, as
        # files-service does, so holding a file never counts as reading its bytes.
        return (await self.describe(tenant, team, file_id)).name

    async def release(self, tenant: str, team: str, file_id: str, *, source_id: str) -> None:
        return None


async def move_files(
    tenant: str, team: str, file_ids: list[str], names: dict[str, str], *, to: FileIntake, old: FileIntake
) -> dict[str, str]:
    """Copies each file `to` cannot read but `old` can into `to`, under the name the source gave it; returns the
    moved ids, old to new. A file neither store has is left for sync to report as missing."""
    moved: dict[str, str] = {}
    for file_id in file_ids:
        try:
            await to.read(tenant, team, file_id)
            continue
        except FileMissing:
            pass
        except (FileNotScanned, FilesRefused):
            # Not readable yet, or files-service could not answer: left as it is, and sync says why.
            continue
        try:
            name, mime, data = await old.read(tenant, team, file_id)
        except FileMissing:
            continue
        stored = await to.put(tenant, team, data, name=names.get(file_id, name), mime=mime, actor="kb-service")
        moved[file_id] = stored.file_id
    return moved


def file_intake(settings: Settings) -> FileIntake:
    """files-service when its endpoint is set; otherwise the in-process store under `kb_files_dir`."""
    if settings.files is not None:
        return FilesServiceIntake(FilesClient.from_settings(settings, service="kb"))
    return KnowledgeFiles(settings.kb_files_dir)
