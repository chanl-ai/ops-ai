# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The files-service client for other services: file ids in, bytes and metadata out, over `/v1/files`.

Every call names the tenant (in the service token) and the team the caller acts for; files-service answers 404 for a
file of another tenant or team, so a caller holding a stray id learns nothing. A hand-written client until clients
are generated from each service's openapi.json (service host and deployment, open question 3).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ops_access import can
from ops_identity import Principal, ServiceCallError, ServiceClient, ServiceUnreachable, segment
from ops_identity.acting_for import HEADER as ACTING_FOR_HEADER
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import json_list, json_object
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
    "WrittenEdit",
    "WrittenItem",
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
    "written_document",
    "written_picture",
    "written_export",
]


# Job ids named in one call for made files.
_IDS_A_CALL = 100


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
    # When the newest version was uploaded.
    uploaded_at: datetime | None = None
    scan: FileScan
    reference_count: int = 0
    # A written document's newest revision is this number.
    version_count: int = 0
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


class WrittenItem(_In):
    """A document, deck or sheet at one revision. `revision` moves on every write; `version` is the number people see.
    `pieces` are as files-service stores them (ops_contracts.pieces)."""

    id: str
    kind: str
    title: str
    revision: int
    version: int
    pieces: list[Json]
    sources: list[Json] = Field(default_factory=list[Json])
    # A document's paper, margins and running lines.
    page: Json | None = None
    # When the version read was saved.
    updated_at: datetime | None = None
    # The facts that have a value, by name, and what is known of every fact and every name the text uses.
    fields: dict[str, str] = Field(default_factory=dict[str, str])
    field_info: dict[str, Json] = Field(default_factory=dict[str, Json])
    # What is left to fill in, as files-service says it.
    to_fill: Json = Field(default_factory=lambda: {"count": 0, "items": []})
    # The item's look, whole, when any of it was set.
    theme: Json | None = None


class WrittenEdit(_In):
    """An edit as saved. `others` are the ids other saves wrote or removed since the revision it was sent from, and
    `pieces` those of them and of this edit's that are still in the item, as stored."""

    revision: int
    version: int
    pieces: list[Json]
    others: list[str] = Field(default_factory=list[str])
    # What is left to fill in the item now; None from a files-service that does not say.
    to_fill: Json | None = None


class TemplateRef(_In):
    """One of a team's templates, as a list names it."""

    id: str
    name: str
    kind: str
    description: str = ""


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
    """files-service refused the call; `status`, `code` and `details` are its answer."""

    def __init__(self, status: int, code: str, message: str, details: Json | None = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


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
    details = cast(Json | None, error.get("details"))
    if response.status_code == 404:
        raise FileNotFound(404, code, message, details)
    if response.status_code in (409, 423):
        raise FileNotReady(response.status_code, code, message, details)
    raise FilesRefused(response.status_code, code, message, details)


def _refused(e: ServiceCallError) -> FilesRefused:
    code, message = e.code or "error", str(e)
    if e.status == 404:
        return FileNotFound(404, code, message, e.details)
    if e.status in (409, 423):
        return FileNotReady(e.status, code, message, e.details)
    return FilesRefused(e.status, code, message, e.details)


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
        data: bytes | AsyncIterable[bytes],
        *,
        name: str,
        mime: str,
        purpose: Purpose,
        uploaded_by: str,
        idempotency_key: str | None = None,
        sensitivity: str | None = None,
        size: int | None = None,
    ) -> StoredFile:
        """Stores `data` as a new file of `team`, or returns the team's file with the same bytes (`deduplicated`).
        A retry with the same `idempotency_key` returns the file the first call stored. A file made from another one
        passes that file's `sensitivity`; left out, files-service gives it `internal`. A file read as it
        arrives names its `size`: files-service keeps nothing of one that is shorter or longer, and an error `data`
        raises is raised here."""
        params = {"name": name, "purpose": purpose, "uploadedBy": uploaded_by}
        if sensitivity is not None:
            params["sensitivity"] = sensitivity
        headers = {**self._files.headers(tenant=tenant, team=team), "Content-Type": mime}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if not isinstance(data, bytes):
            if size is None:
                raise ValueError("A file read as it arrives names its size.")
            headers["Content-Length"] = str(size)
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

    async def _written(
        self,
        method: str,
        path: str,
        tenant: str,
        team: str,
        acting_for: str,
        *,
        json: Json | None = None,
        params: Mapping[str, str | int | list[str]] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
        retries: int | None = None,
    ) -> JsonValue:
        # Only a written item's own calls claim its scope, so a client made for reads carries no other.
        tries = self._files.retries if retries is None else retries
        files = replace(self._files, scopes=["files:letters"], retries=tries)
        try:
            return await files.request(
                method,
                f"/v1/files/written{path}",
                json=json,
                params=None if params is None else dict(params),
                headers={**(headers or {}), ACTING_FOR_HEADER: acting_for},
                tenant=tenant,
                team=team,
                timeout=timeout,
            )
        except ServiceCallError as e:
            raise _refused(e) from e

    async def create_written(
        self,
        tenant: str,
        team: str,
        body: Json,
        *,
        acting_for: str,
        idempotency_key: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> WrittenItem:
        """A new item, as the person the `acting_for` token names, who is its author. The same `idempotency_key` and
        body answer the item the first call made."""
        keyed = {"Idempotency-Key": idempotency_key}
        made = await self._written("POST", "", tenant, team, acting_for, json=body, headers=keyed, timeout=timeout)
        return WrittenItem.model_validate(made)

    async def templates(
        self,
        tenant: str,
        team: str,
        *,
        search: str = "",
        limit: int,
        acting_for: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> tuple[list[TemplateRef], int]:
        """The first `limit` of the team's templates by name, and how many there are, for the person the `acting_for`
        token names. `search` is matched as it stands in the name and the description."""
        params: dict[str, str | int | list[str]] = {
            "page": 1,
            "pageSize": limit,
            **({"search": search} if search else {}),
        }
        found = json_object(
            await self._written("GET", "/templates", tenant, team, acting_for, params=params, timeout=timeout)
        )
        rows = [TemplateRef.model_validate(row) for row in json_list(found.get("data"))]
        total = json_object(found.get("pagination")).get("total")
        return rows, total if isinstance(total, int) else len(rows)

    async def compose_template(
        self,
        tenant: str,
        team: str,
        template_id: str,
        *,
        acting_for: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> Json:
        """What `create_written` takes to make a document from the template as it is now. Saves nothing."""
        path = f"/templates/{segment(template_id)}/compose"
        return json_object(await self._written("POST", path, tenant, team, acting_for, json={}, timeout=timeout))

    async def written_titles(
        self,
        tenant: str,
        team: str,
        *,
        search: str,
        limit: int,
        acting_for: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> list[tuple[str, str]]:
        """The id and title of the person's own items whose title holds `search`, the last written first."""
        params: dict[str, str | int | list[str]] = {"page": 1, "pageSize": limit, "search": search}
        found = json_object(await self._written("GET", "", tenant, team, acting_for, params=params, timeout=timeout))
        rows = [json_object(row) for row in json_list(found.get("data"))]
        return [(str(row.get("id")), str(row.get("title"))) for row in rows]

    async def save_as_template(
        self,
        tenant: str,
        team: str,
        item_id: str,
        body: Json,
        *,
        acting_for: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> Json:
        """A written item as a new template of the team. Sent once: a second try after a lost reply would find the
        name taken."""
        path = f"/{_file(item_id)}/save-as-template"
        return json_object(
            await self._written("POST", path, tenant, team, acting_for, json=body, timeout=timeout, retries=0)
        )

    async def written_turns(self, tenant: str, team: str, turn_ids: Sequence[str], *, acting_for: str) -> list[str]:
        """Which of the replies `turn_ids` wrote an item of the person the `acting_for` token names; at most 50."""
        params: dict[str, str | int | list[str]] = {"ids": ",".join(turn_ids)}
        found = await self._written("GET", "/turns", tenant, team, acting_for, params=params)
        return [str(json_object(t).get("turnId")) for t in json_list(json_object(found).get("turns"))]

    async def read_written(
        self,
        tenant: str,
        team: str,
        item_id: str,
        *,
        acting_for: str,
        revision: int | None = None,
        version: int | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
        retries: int | None = None,
    ) -> WrittenItem:
        """The item at `revision` or `version`, the newest when neither is given, as the person the
        `acting_for` token names.
        A lost connection
        is tried again `retries` times, as often as files-service's endpoint says when None."""
        asked = {"revision": revision, "version": version}
        params = {name: value for name, value in asked.items() if value is not None} or None
        path = f"/{_file(item_id)}"
        found = await self._written(
            "GET", path, tenant, team, acting_for, params=params, timeout=timeout, retries=retries
        )
        return WrittenItem.model_validate(found)

    async def edit_written(
        self,
        tenant: str,
        team: str,
        item_id: str,
        body: Json,
        *,
        acting_for: str,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> WrittenEdit:
        """Operations on the item, all or none, as the person the `acting_for` token names. `FileNotReady` with code
        `stale_piece` when anyone else wrote one of their pieces after the body's `baseRevision`; its `details` hold
        the item's revision and those pieces as they are now. The same edit sent again in one turn is applied once."""
        path = f"/{_file(item_id)}/edits"
        saved = await self._written("POST", path, tenant, team, acting_for, json=body, timeout=timeout)
        return WrittenEdit.model_validate(saved)

    async def close_written_version(
        self, tenant: str, team: str, item_id: str, version: int, *, acting_for: str
    ) -> None:
        """No later save joins `version`; safe to repeat."""
        path = f"/{_file(item_id)}/versions/{version}/close"
        await self._written("POST", path, tenant, team, acting_for)

    async def export_scans(
        self, tenant: str, team: str, item_id: str, export_ids: Sequence[str], *, acting_for: str
    ) -> Json:
        """The item's version now, and the file and scan state of each job of `export_ids` that made one."""
        path = f"/{_file(item_id)}/exports"
        data: list[JsonValue] = []
        version: JsonValue = None
        # A few ids a call, so the address stays short; with none, one call for the version alone.
        for at in range(0, max(len(export_ids), 1), _IDS_A_CALL):
            chunk = list(export_ids[at : at + _IDS_A_CALL])
            page = 1
            while True:
                params = {"ids": chunk, "page": page, "pageSize": _IDS_A_CALL} if chunk else {"pageSize": 1}
                found = cast(Json, await self._written("GET", path, tenant, team, acting_for, params=params))
                version = found["version"]
                if not chunk:
                    break
                data += cast("list[JsonValue]", found["data"])
                if not cast(Json, found["pagination"])["hasNext"]:
                    break
                page += 1
        return {"version": version, "data": data}

    async def keep_export(
        self,
        tenant: str,
        team: str,
        item_id: str,
        export_id: str,
        data: bytes,
        *,
        acting_for: str,
        file_format: str,
        version: int,
        mime: str,
    ) -> None:
        """Keeps a made file as the job's; a job that already has one keeps it."""
        files = replace(self._files, scopes=["files:letters"])
        headers = {**files.headers(tenant=tenant, team=team), ACTING_FOR_HEADER: acting_for, "Content-Type": mime}
        response = await files.http.put(
            f"/v1/files/written/{_file(item_id)}/exports/{segment(export_id)}",
            params={"format": file_format, "version": version},
            content=data,
            headers=headers,
        )
        _raise_for(response)

    async def read_picture(self, tenant: str, team: str, file_id: str, *, acting_for: str) -> bytes:
        """A clean picture's bytes for the person drawing their own document, their private pictures included."""
        files = replace(self._files, scopes=["files:view", "files:letters"])
        headers = {**files.headers(tenant=tenant, team=team), ACTING_FOR_HEADER: acting_for}
        response = await files.http.get(f"/v1/files/{_file(file_id)}/content", headers=headers)
        _raise_for(response)
        return response.content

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
