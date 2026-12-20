"""The workflow runner's DocumentsPort, DocumentTypesPort and FileDataPort in agents-service: an Extract from file step
asks documents-service's extraction API (its Full text the file's shared reading), Extract from text a document type's
fields, a Split a file step its split, a Purge step its purge, and a Save data on file step files-service, each as the
run's own team, through the services' clients (never their code). Another team's or tenant's file is not found, as the
service answers it."""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, cast

from ops_documents_client import DocumentsClient, DocumentsRefused
from ops_engine.ports import DocumentsRefusedError, OutsideAnswerError, outside_call
from ops_engine.store import RunStore
from ops_files_client import FilesClient
from ops_service_kit.http import Json

from ..store.engine import EngineTransactions
from ..store.tenancy import current_tenant
from .email_trigger import RETRYABLE_4XX

# email_trigger.RETRYABLE_4XX is the one list of 4xx statuses a later try can get past. It counts 401 and 403 as this
# service's own token refused. A 401 stays retryable here: the shared token check also answers it when a tenant's
# permissions change while a run is under way, and the next try carries the new ones. documents-service answers 403
# about the caller (a role that may not read the file, the same answer each time), so the split and Extract from file
# leave by the error port on the first one, with the code it sent, and keep the rest of the list.
RETRYABLE_DOCUMENT_4XX = RETRYABLE_4XX - {403}


class DocumentsNotReadyError(OutsideAnswerError):
    """A 4xx documents-service answers while a later try may pass (a file whose scan is not clean yet, a rate limit, a
    timeout). The status's own code (`conflict`) reads to the engine as input no retry can fix, so the step would fail
    at once; this code reads as a service that is not ready, which the step asks again."""

    code = "unavailable"


@dataclass
class DocumentsExtractions:
    client: DocumentsClient
    tx: EngineTransactions

    async def extract(self, run_id: str, file_id: str, request: Json, *, key: str) -> Json:
        run = await RunStore(self.tx).row(run_id)
        if run is None:
            raise LookupError(f"run {run_id} is gone")
        return await _answered(
            self.client.extract(current_tenant(), run.team_id, file_id, request, idempotency_key=key)
        )

    async def reading(self, run_id: str, file_id: str, *, ocr: str, ask: bool) -> Json:
        """The file's shared reading as it is now, asked for when `ask`; one still under way is never waited for here:
        the step parks on reading.finished instead."""
        team = await _team(self.tx, run_id)
        with outside_call():
            if ask:
                return await self.client.reading(current_tenant(), team, file_id, ocr=ocr)
            return await self.client.reading_now(current_tenant(), team, file_id, ocr=ocr)

    async def split(self, run_id: str, file_id: str, *, key: str) -> Json:
        """The file's split, asked for as the run's team: queued, running, or finished. documents-service keeps one
        split per team, file, content and set of types, so asking again answers the same split and a failed one is
        queued again; it reads no key, so `key` is not sent."""
        team = await _team(self.tx, run_id)
        return await _answered(self.client.split(current_tenant(), team, file_id))

    async def split_state(self, run_id: str, split_id: str) -> Json:
        """A split as it is now, never asked for (asking a failed split queues it again)."""
        team = await _team(self.tx, run_id)
        return await _answered(self.client.split_now(current_tenant(), team, split_id))

    async def purge(self, run_id: str, file_id: str) -> Json:
        team = await _team(self.tx, run_id)
        with outside_call():
            return await self.client.purge(current_tenant(), team, file_id)

    async def correct(self, run_id: str, extraction_id: str, corrections: list[Json], *, entered_by: str) -> Json:
        team = await _team(self.tx, run_id)
        return await _answered(
            self.client.correct(current_tenant(), team, extraction_id, corrections, entered_by=entered_by, checked=True)
        )

    async def fields(self, run_id: str, type_id: str, version: int | None) -> list[Json]:
        """The DocumentTypesPort: a document type's fields at `version`, the newest when None, read as the run's team
        (Extract from text). A version the type does not have is LookupError, so the step fails, not guesses."""
        return await type_fields(self.client, await _team(self.tx, run_id), type_id, version)


@dataclass
class RunFileData:
    client: FilesClient
    tx: EngineTransactions

    async def set_data(self, run_id: str, file_id: str, data: Json) -> Json:
        team = await _team(self.tx, run_id)
        with outside_call():
            return await self.client.set_data(current_tenant(), team, file_id, data)


async def _answered(call: Awaitable[Json]) -> Json:
    """What documents-service answered, or a refusal it will answer the same way again (a team with no document types,
    another team's file or a missing one, a page the file does not have, a role that may not read the file: 403) as
    DocumentsRefusedError, which the step takes to its error port. That error is raised outside `outside_call`: raised
    inside it, the engine reads it as the outside system failing and tries the step again for ever. A server error
    raises as the outside failing, and a 4xx a later try may get past (RETRYABLE_DOCUMENT_4XX: a timeout, a rate limit,
    a scan not clean yet, a token refused while a tenant's permissions change) as DocumentsNotReadyError, so the step
    is tried again either way."""
    try:
        with outside_call():
            return await call
    except DocumentsRefused as e:
        if not 400 <= e.status < 500:
            raise
        if e.status in RETRYABLE_DOCUMENT_4XX:
            raise DocumentsNotReadyError(str(e)) from e
        raise DocumentsRefusedError(e.message, e.code) from None


async def type_fields(client: DocumentsClient, team: str, type_id: str, version: int | None) -> list[Json]:
    """A document type's fields at `version`, the newest when None, read as `team`: a workflow's Extract from text step
    and the AI step route read them here alike. A version the type does not have is LookupError."""
    with outside_call():
        found = await client.document_type(current_tenant(), team, type_id)
    versions = [cast(Json, v) for v in cast(list[Any], found.get("versions") or [])]
    chosen = (
        next((v for v in versions if v.get("version") == version), None)
        if version is not None
        else max(versions, key=lambda v: int(cast(int | str, v.get("version") or 0)), default=None)
    )
    if chosen is None:
        raise LookupError(f"document type {type_id} has no version {version}")
    return [cast(Json, f) for f in cast(list[Any], chosen.get("fields") or [])]


async def _team(tx: EngineTransactions, run_id: str) -> str:
    run = await RunStore(tx).row(run_id)
    if run is None:
        raise LookupError(f"run {run_id} is gone")
    return run.team_id
