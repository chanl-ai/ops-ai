# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The files-service client for other services: file ids in, bytes and metadata out, over `/v1/files`.

Every call names the tenant (in the service token) and the team the caller acts for; files-service answers 404 for a
file of another tenant or team, so a caller holding a stray id learns nothing. A hand-written client until clients
are generated from each service's openapi.json (service host and deployment, open question 3).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ops_access import can
from ops_identity import Principal, ServiceCallError, ServiceClient, ServiceUnreachable, segment
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.settings import Settings

__all__ = [
    "FileInfo",
    "FileNotFound",
    "FileNotReady",
    "FileRef",
    "FileScan",
    "FilesClient",
    "FilesRefused",
    "Purpose",
    "StoredFile",
    "WatchEvent",
    "WatchInfo",
    "may_read",
    "readable_by",
]

# How long `scanning` waits in all: a page is held until it answers.
SCANNING_WAIT_S = 1.5

ReferenceType = Literal["source", "case", "chat", "eval_set", "test_set", "evidence", "export", "tool_module"]
Purpose = Literal[
    "knowledge_source",
    "chat_attachment",
    "case_attachment",
    "document_type_sample",
    "email_body",
    "knowledge_snapshot",
    "knowledge_rendition",
    "test_import",
    "evidence_bundle",
    "export",
    "tool_spec",
    "avatar",
]


class _In(BaseModel):
    # Fields files-service adds later are ignored, so a newer service never breaks an older caller.
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class FileScan(_In):
    status: Literal["pending", "clean", "infected", "failed"]
    engine: str | None = None
    detail: str | None = None


class FileRef(_In):
    """What uses a file: a `source` is a knowledge base's source."""

    type: str
    id: str


class FileInfo(_In):
    id: str
    name: str
    mime: str
    size: int
    digest: str
    purpose: str
    team: str
    uploaded_by: str
    scan: FileScan
    reference_count: int = 0
    # public, internal, confidential or restricted (files-service's label); internal when an older service sends none.
    sensitivity: str = "internal"
    # Sent on one file's detail (`get`); a list or a write answers none.
    references: list[FileRef] = Field(default_factory=list[FileRef])

    @property
    def knowledge(self) -> bool:
        """A knowledge base's file, read only by whoever may read knowledge: a `knowledge_*` purpose, or any file a
        source uses (files-service's rule, tenant_files._knowledge_file)."""
        return self.purpose.startswith("knowledge_") or any(r.type == "source" for r in self.references)


def readable_by(person: Principal, file: FileInfo, *, team: str) -> FileInfo:
    """The file, when `person` may read it: a service reads Files with its own token, so files-service's person checks
    are skipped and this is where they are asked. A knowledge base's file needs `knowledge.view` in `team`, the cell
    knowledge search asks; Forbidden (403 `role_required`) otherwise. Every by-id read for a person goes through
    here."""
    if file.knowledge:
        can(person, "knowledge", "view", team=team, what="knowledge")
    return file


def may_read(person: Principal | None, file: FileInfo, *, team: str) -> bool:
    """Whether a call may read the file, by `readable_by`, for a caller that leaves a file out instead of refusing.
    `person` is None for a call with nobody behind it, which reads as its team. `file` is its own detail, since a list
    row names no references."""
    if person is None:
        return True
    try:
        readable_by(person, file, team=team)
    except Forbidden:
        return False
    return True


class StoredFile(_In):
    file: FileInfo
    deduplicated: bool


class WatchInfo(_In):
    """A watched folder as a Files changed trigger reads it: where its events end and how its last check ended."""

    id: str
    name: str
    plugin: str
    checking: bool
    last_event: int = 0
    last_check_at: str | None = None
    last_check: Json | None = None


class WatchEvent(_In):
    """One numbered finding of a watch's checks; `code` says why a failed one failed (too_large, fetch_failed)."""

    number: int
    file_id: str | None = None
    version: int | None = None
    kind: Literal["new", "changed", "renamed", "removed", "failed"]
    reason: str | None = None
    code: str | None = None
    size: int | None = None
    path: str | None = None
    at: str


class FilesRefused(Exception):
    """files-service refused the call; `status` and `code` are its answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class FileNotFound(FilesRefused):
    """No such file in this tenant and team."""


def _file(file_id: str) -> str:
    """The file id as one path segment; an id that cannot be one names no file."""
    try:
        return segment(file_id)
    except ValueError:
        raise FileNotFound(404, "not_found", f"No file {file_id!r}") from None


class FileNotReady(FilesRefused):
    """The file is not scanned clean (pending, infected or failed), or its state forbids the change."""


def _raise_for(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        error: Json = response.json().get("error") or {}
    except ValueError:
        error = {}
    code, message = str(error.get("code", "error")), str(error.get("message", response.text[:200]))
    if response.status_code == 404:
        raise FileNotFound(404, code, message)
    if response.status_code in (409, 423):
        raise FileNotReady(response.status_code, code, message)
    raise FilesRefused(response.status_code, code, message)


def _refused(e: ServiceCallError) -> FilesRefused:
    code, message = e.code or "error", str(e)
    if e.status == 404:
        return FileNotFound(404, code, message)
    if e.status in (409, 423):
        return FileNotReady(e.status, code, message)
    return FilesRefused(e.status, code, message)


class FilesClient:
    def __init__(self, files: ServiceClient) -> None:
        """`files` calls files-service as this service; each call names the tenant and the team it acts in, which
        files-service reads from the token instead of any query parameter. JSON calls go through it; an upload
        and a download send bytes on its connection with its token."""
        self._files = files

    @classmethod
    def from_settings(cls, settings: Settings, *, service: str, scopes: list[str] | None = None) -> FilesClient:
        """files-service at the files endpoint (its address, timeout and retries), with this service's signing key.
        `scopes` are the `area:action` grants the token claims, `files:view`, `files:create` and `files:edit` unless
        given; a scanner claims `files:decide` for `report_scan`. files-service accepts only the scopes its
        Settings.service_scopes gives the calling service."""
        return cls(
            ServiceClient.for_settings(
                settings,
                service=service,
                audience="files",
                scopes=scopes if scopes is not None else ["files:view", "files:create", "files:edit"],
            )
        )

    async def _json(self, method: str, path: str, tenant: str, team: str | None, **kw: Any) -> FileInfo:
        try:
            data = await self._files.request(method, path, tenant=tenant, team=team, **kw)
        except ServiceCallError as e:
            raise _refused(e) from e
        return FileInfo.model_validate(data)

    async def write(
        self,
        tenant: str,
        team: str,
        data: bytes,
        *,
        name: str,
        mime: str,
        purpose: Purpose,
        uploaded_by: str,
        idempotency_key: str | None = None,
        sensitivity: str | None = None,
    ) -> StoredFile:
        """Stores `data` as a new file of `team`, or returns the team's file with the same bytes (`deduplicated`).
        A retry with the same `idempotency_key` returns the file the first call stored. A file made from another one
        passes that file's `sensitivity`; left out, files-service gives it `internal`."""
        params = {"name": name, "purpose": purpose, "uploadedBy": uploaded_by}
        if sensitivity is not None:
            params["sensitivity"] = sensitivity
        headers = {**self._files.headers(tenant=tenant, team=team), "Content-Type": mime}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        response = await self._files.http.post("/v1/files", params=params, content=data, headers=headers)
        _raise_for(response)
        return StoredFile.model_validate(response.json()["data"])

    async def get(self, tenant: str, team: str, file_id: str) -> FileInfo:
        return await self._json("GET", f"/v1/files/{_file(file_id)}", tenant, team)

    async def find(self, tenant: str, team: str, search: str, *, limit: int = 10) -> list[FileInfo]:
        """The team's available files whose name matches `search`, newest first, at most `limit`."""
        try:
            page: JsonValue = await self._files.request(
                "GET", "/v1/files", params={"search": search, "pageSize": limit}, tenant=tenant, team=team
            )
        except ServiceCallError as e:
            raise _refused(e) from e
        rows = cast(JsonList, page.get("data") if isinstance(page, dict) else page)
        return [FileInfo.model_validate(r) for r in rows or []]

    async def scanning(self, tenant: str, team: str) -> bool:
        """Whether files-service has uploads scanned, as its upload limits say. `SCANNING_WAIT_S` is the whole wait,
        whatever the endpoint's own limits are, a second try after a refused connection included. ServiceUnreachable
        past that, or for an answer that cannot be read."""
        try:
            async with asyncio.timeout(SCANNING_WAIT_S):
                limits: JsonValue = await self._files.request("GET", "/v1/files/limits", tenant=tenant, team=team)
        except ServiceCallError as e:
            raise _refused(e) from e
        # An error in plain text, not the envelope's object, is an AttributeError in ServiceClient.
        except (TimeoutError, httpx.DecodingError, AttributeError) as e:
            raise ServiceUnreachable(f"files gave no answer about scanning: {e!r}") from e
        return bool(isinstance(limits, dict) and limits.get("scanning"))

    async def stream(self, tenant: str, team: str, file_id: str) -> AsyncIterator[bytes]:
        """A clean file's bytes as they arrive; raises `FileNotReady` before the first byte when it is not clean."""
        http = self._files.http
        headers = self._files.headers(tenant=tenant, team=team)
        request = http.build_request("GET", f"/v1/files/{_file(file_id)}/content", headers=headers)
        response = await http.send(request, stream=True)
        try:
            if not response.is_success:
                await response.aread()
                _raise_for(response)
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()

    async def read(self, tenant: str, team: str, file_id: str) -> bytes:
        return b"".join([chunk async for chunk in self.stream(tenant, team, file_id)])

    async def attach(
        self,
        tenant: str,
        team: str,
        file_id: str,
        *,
        type: ReferenceType,
        ref_id: str,
        name: str,
        href: str | None = None,
    ) -> FileInfo:
        """Records that `ref_id` uses the file; `FileNotReady` when the file is not scanned clean (files 5.3.4)."""
        body = {"type": type, "refId": ref_id, "name": name, "href": href}
        return await self._json("POST", f"/v1/files/{_file(file_id)}/references", tenant, team, json=body)

    async def set_data(self, tenant: str, team: str, file_id: str, data: Json) -> Json:
        """Records what was read from the file; needs `files:edit`. Answers the stored data."""
        try:
            detail = await self._files.request(
                "PUT", f"/v1/files/{_file(file_id)}/data", json=data, tenant=tenant, team=team
            )
        except ServiceCallError as e:
            raise _refused(e) from e
        # Not narrowed, as files-service answers an object: another shape fails here or at the caller's first read.
        return cast(Json, cast(Json, detail).get("data") or {})

    async def detach(self, tenant: str, team: str, file_id: str, *, type: ReferenceType, ref_id: str) -> FileInfo:
        return await self._json(
            "DELETE", f"/v1/files/{_file(file_id)}/references/{segment(type)}/{segment(ref_id)}", tenant, team
        )

    async def report_scan(
        self,
        tenant: str,
        file_id: str,
        *,
        status: Literal["clean", "infected", "failed"],
        engine: str,
        detail: str | None = None,
        version: int | None = None,
        digest: str | None = None,
    ) -> FileInfo:
        """A scanner adapter's verdict, through the scan hook; the token needs `files:decide`. `version` or `digest`
        names the version scanned, which a file of several versions needs."""
        body: dict[str, JsonValue] = {"fileId": file_id, "status": status, "engine": engine, "detail": detail}
        if version is not None:
            body["version"] = version
        if digest is not None:
            body["digest"] = digest
        return await self._json("POST", "/v1/files/scan-results", tenant, None, json=body)

    async def watch(self, tenant: str, team: str, watch_id: str) -> WatchInfo:
        """The team's watch; `FileNotFound` when it is gone or another team's."""
        try:
            data = await self._files.request("GET", f"/v1/watches/{_file(watch_id)}", tenant=tenant, team=team)
        except ServiceCallError as e:
            raise _refused(e) from e
        return WatchInfo.model_validate(data)

    async def watch_events(
        self, tenant: str, team: str, watch_id: str, *, after: int, limit: int = 500
    ) -> tuple[list[WatchEvent], int | None]:
        """The watch's events after number `after`, oldest first, and the `after` of the next page (None at the end)."""
        try:
            page: JsonValue = await self._files.request(
                "GET",
                f"/v1/watches/{_file(watch_id)}/events",
                params={"after": after, "limit": limit},
                tenant=tenant,
                team=team,
            )
        except ServiceCallError as e:
            raise _refused(e) from e
        body = cast(Json, page if isinstance(page, dict) else {})
        rows = cast(JsonList, body.get("data") or [])
        more = body.get("nextAfter")
        return [WatchEvent.model_validate(r) for r in rows], int(more) if isinstance(more, int) else None

    async def ask_check(self, tenant: str, team: str, watch_id: str, *, by: str) -> bool:
        """Asks a check of the watch as `by` (the audit actor); False when one is already asked for or running.
        Needs the files:check scope."""
        try:
            await self._files.request(
                "POST", f"/v1/watches/{_file(watch_id)}/check", json={"by": by}, tenant=tenant, team=team
            )
        except ServiceCallError as e:
            if e.status == 409 and e.code == "already_checking":
                return False
            raise _refused(e) from e
        return True

    async def aclose(self) -> None:
        await self._files.http.aclose()
