"""A Split a file step parked on its split, on PostgreSQL with the real worker, by failure mode: documents-service's
split.finished does not wake the step that waits on it; a split that ends between the step's ask and its park wakes
nothing, so the step sits until its time limit; a refusal documents-service repeats (a team with no document types)
is tried again for ever instead of taking the error port; a split asked while the file's scan is still pending (409)
takes the error port at once, where Extract from file asks again; an Extract from file step given a page the file does
not have is asked again and leaves without the code that names the cause; a role refused the file (403) is asked again
by either step, though a later try is refused the same way; a 401 answered because the team's permissions changed
mid-run takes the error port at once, though the next ask carries a current token and passes. Of the two, only 403 is
final."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.engine_documents import DocumentsExtractions
from ops_agents.api.engine_resume import resume_link
from ops_agents.api.service_events import deliver
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_documents_client.testing import FakeDocumentsService
from ops_engine.definition import parse
from ops_engine.store import DefinitionStore, RunStore
from ops_engine.worker import Worker
from ops_service_kit.ids import new_id
from ops_service_kit.settings import Settings
from tests.conftest import SEED
from tests.engine.test_worker import CountingTools, drain, worker
from tests.run_rows import write_run

SPLIT_ID = "spl_9"
NOTICES: list[Any] = [
    {"id": "seg_1", "typeId": "levy_notice", "pages": [1, 2], "confidence": "high"},
    {"id": "seg_2", "typeId": "levy_notice", "pages": [3], "confidence": "high"},
]


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, seed_dir=SEED)


def _worker(engine: AsyncEngine, settings: Settings) -> Worker:
    w = worker(engine, CountingTools(), InMemorySaver())
    key = settings.session_token_key.get_secret_value()
    w.host.resume_link = lambda run, waiting, seconds: resume_link(
        key, tenant=run.tenant_id, team=run.team_id, run_id=run.id, waiting=waiting, seconds=seconds
    )
    return w


def _split(status: str, **more: Any) -> dict[str, Any]:
    return {"id": SPLIT_ID, "fileId": "fil_9", "status": status, "segments": [], "error": None, **more}


class Splits:
    """documents-service's split of one file: an ask answers it queued, a read by id answers it running until
    `finished` is set, and the step's asks are counted."""

    def __init__(self, *, finished: bool = False) -> None:
        self.finished, self.asked = finished, 0

    async def split(self, run_id: str, file_id: str, *, key: str) -> dict[str, Any]:
        self.asked += 1
        return _split("queued")

    async def split_state(self, run_id: str, split_id: str) -> dict[str, Any]:
        return _split("done", segments=NOTICES) if self.finished else _split("running")


async def _split_run(engine: AsyncEngine, tenant: str) -> str:
    def end(port: str) -> dict[str, Any]:
        out = {"outcome": port, "output": "$.nodes.split.out"}
        return {"id": port, "type": "ops.flow.end", "typeVersion": 1, "parameters": out}

    flow = parse(
        {
            "schemaVersion": 2,
            "id": f"split_{uuid4().hex[:6]}",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {
                    "id": "split",
                    "type": "ops.ai.split",
                    "typeVersion": 1,
                    "name": "Split the packet",
                    "parameters": {"file": "fil_9"},
                },
                end("ok"),
                end("review"),
                end("error"),
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "split", "port": "in"}},
                {"from": {"node": "split", "port": "ok"}, "to": {"node": "ok", "port": "in"}},
                {"from": {"node": "split", "port": "review"}, "to": {"node": "review", "port": "in"}},
                {"from": {"node": "split", "port": "error"}, "to": {"node": "error", "port": "in"}},
            ],
        }
    )
    return await _published(engine, tenant, flow)


async def _extract_run(engine: AsyncEngine, tenant: str, pages: list[int]) -> str:
    """A run of one Extract from file step over `pages` of fil_9, each port ending the run with the step's output."""
    ends = ("ok", "review", "unreadable", "error")
    flow = parse(
        {
            "schemaVersion": 2,
            "id": f"read_{uuid4().hex[:6]}",
            "nodes": [
                {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "parameters": {}},
                {
                    "id": "read",
                    "type": "ops.ai.extract",
                    "typeVersion": 1,
                    "name": "Read the notice",
                    "parameters": {"file": "fil_9", "pages": pages, "fields": [{"key": "debtor", "type": "text"}]},
                },
                *(
                    {
                        "id": e,
                        "type": "ops.flow.end",
                        "typeVersion": 1,
                        "parameters": {"outcome": e, "output": "$.nodes.read.out"},
                    }
                    for e in ends
                ),
            ],
            "connections": [
                {"from": {"node": "start", "port": "payload"}, "to": {"node": "read", "port": "in"}},
                *({"from": {"node": "read", "port": e}, "to": {"node": e, "port": "in"}} for e in ends),
            ],
        }
    )
    return await _published(engine, tenant, flow)


async def _published(engine: AsyncEngine, tenant: str, flow: Any) -> str:
    """The workflow published live for team_a, and one run of it queued."""
    tx = EngineTransactions(engine)
    with tenant_scope(tenant):
        version, _ = await DefinitionStore(tx).publish(
            flow.id, name="Split", definition=flow.wire(), digest=flow.digest(), now="n", by="a@x", stage="live",
            team="team_a",
        )  # fmt: skip
        run_id = new_id("wfrun")
        await write_run(
            tx,
            {"id": run_id, "team_id": "team_a", "workflow_id": flow.id, "version": version, "digest": flow.digest()}
            | {"run_key": run_id, "mode": "live", "input": {}, "created_by": "a@x"},
        )
    return run_id


@dataclass
class CountedDocuments(FakeDocumentsService):
    """documents-service as the adapter reaches it over HTTP, keeping every request it is asked and answering the first
    `scanning` split asks 409, as it does while the file's scan is not clean, and the first `stale` asks 401, as it does
    when the team's permissions changed after the run's token was issued."""

    asked: list[str] = field(default_factory=list[str])
    scanning: int = 0
    stale: int = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(f"{request.method} {request.url.path}")
        if request.method == "POST" and self.stale:
            self.stale -= 1
            changed = "Your roles or permissions changed since this token was issued. Refresh it or sign in again."
            return httpx.Response(
                401, json={"success": False, "error": {"code": "permissions_changed", "message": changed}}
            )
        if request.method == "POST" and request.url.path == "/v1/documents/splits" and self.scanning:
            self.scanning -= 1
            error = {"code": "conflict", "message": "fil_9 scan is pending"}
            return httpx.Response(409, json={"success": False, "error": error})
        return super().handle(request)


async def _run(engine: AsyncEngine, tenant: str, run_id: str) -> dict[str, Any]:
    with tenant_scope(tenant):
        return await RunStore(EngineTransactions(engine)).get(run_id) or {}


async def _finished(engine: AsyncEngine, tenant: str) -> list[str]:
    """documents-service's split.finished as it posts it: keyed by the split's id, with the split's documents."""
    with tenant_scope(tenant):
        out = await deliver(
            engine, None, name="split.finished", key=SPLIT_ID, team_id="team_a", source="documents", actor=None,
            payload={"splitId": SPLIT_ID, "fileId": "fil_9", "status": "done", "documents": NOTICES, "errorCode": None},
        )  # fmt: skip
    return list(out["woke"])


async def test_documents_service_split_finished_wakes_the_step_that_waits_on_it(
    engine: AsyncEngine, settings: Settings
) -> None:
    tenant = f"t-{uuid4().hex[:8]}"
    docs = Splits()
    run_id = await _split_run(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = docs  # type: ignore[assignment]
    await drain(w)
    parked = await _run(engine, tenant, run_id)
    docs.finished = True
    woke = await _finished(engine, tenant)
    await drain(w)
    done = await _run(engine, tenant, run_id)
    waiting: dict[str, Any] = parked["waiting"] or {}
    assert (parked["status"], waiting.get("node"), woke) == ("waiting", "split", [run_id]), (parked, woke)
    assert (done["outcome"], done["output"]["count"], docs.asked) == ("ok", 2, 1), done


async def test_a_split_that_ends_between_the_ask_and_the_park_wakes_the_step_at_once_and_its_late_event_wakes_nothing(
    engine: AsyncEngine, settings: Settings
) -> None:
    """Its split.finished was posted before the wait was written, so nothing woke the step until its time limit."""
    tenant = f"t-{uuid4().hex[:8]}"
    docs = Splits(finished=True)
    run_id = await _split_run(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = docs  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    late = await _finished(engine, tenant)
    assert (done["status"], done["outcome"], done["output"]["count"]) == ("succeeded", "ok", 2), done
    assert (late, docs.asked) == ([], 1), (late, docs.asked)


async def test_a_refusal_documents_service_will_repeat_takes_the_error_port_instead_of_a_retry(
    engine: AsyncEngine, settings: Settings
) -> None:
    """The adapter raised it inside the outside call, so the engine read it as the outside system failing and tried
    the step again; a team with no document types is answered the same way every time."""
    tenant = f"t-{uuid4().hex[:8]}"
    refused = FakeDocumentsService(refuse=(400, "validation_failed", "The team has no document types"))
    run_id = await _split_run(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = DocumentsExtractions(refused.client(), EngineTransactions(engine))  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    assert (done["status"], done["outcome"], done["output"]["code"]) == ("succeeded", "error", "validation_failed"), (
        done
    )


async def test_a_split_asked_while_the_files_scan_is_pending_is_asked_again_and_is_not_sent_to_the_error_port(
    engine: AsyncEngine, settings: Settings
) -> None:
    """A packet split right after its upload meets a 409 until the scan is clean. Extract from file asks the same 409
    again; the split took the error port at once, so a packet that would split a moment later failed for good."""
    tenant = f"t-{uuid4().hex[:8]}"
    docs = CountedDocuments(segments={"fil_9": NOTICES}, scanning=1)
    run_id = await _split_run(engine, tenant)
    w = _worker(engine, settings)
    w.host.ports.documents = DocumentsExtractions(docs.client(), EngineTransactions(engine))  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    asks = [a for a in docs.asked if a == "POST /v1/documents/splits"]
    assert (done["outcome"], len(asks)) == ("ok", 2), (done, docs.asked)


async def test_a_page_the_file_does_not_have_is_asked_once_and_takes_the_error_port_with_its_code(
    engine: AsyncEngine, settings: Settings
) -> None:
    """documents-service refuses it the same way every time, so a second request only repeats the refusal; the step
    left by the error port after retrying, with no code to say the page was missing."""
    tenant = f"t-{uuid4().hex[:8]}"
    docs = CountedDocuments(refuse=(400, "page_out_of_range", "Page 5 is past the end: the file has 3 pages"))
    run_id = await _extract_run(engine, tenant, [5])
    w = _worker(engine, settings)
    w.host.ports.documents = DocumentsExtractions(docs.client(), EngineTransactions(engine))  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    asks = [a for a in docs.asked if a == "POST /v1/documents/extractions"]
    output: dict[str, Any] = done["output"] or {}
    code: str | None = output.get("code")
    assert (done["outcome"], code, len(asks)) == ("error", "page_out_of_range", 1), (done, docs.asked)


@pytest.mark.parametrize("entry", ["split", "extract"])
async def test_a_refused_permission_is_asked_once_and_takes_the_error_port_with_its_code(
    engine: AsyncEngine, settings: Settings, entry: str
) -> None:
    """A role that may not read the file is refused 403 the same way every time, so a second ask only repeats it: 403 is
    the one status here that is final. A timeout, a rate limit, a scan not clean yet and a 401 can change on a later
    try (the next test)."""
    tenant = f"t-{uuid4().hex[:8]}"
    docs = CountedDocuments(refuse=(403, "role_required", "Your role in this team cannot read this file"))
    run_id = await (_split_run(engine, tenant) if entry == "split" else _extract_run(engine, tenant, [1]))
    w = _worker(engine, settings)
    w.host.ports.documents = DocumentsExtractions(docs.client(), EngineTransactions(engine))  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    asks = [a for a in docs.asked if a.startswith("POST ")]
    output: dict[str, Any] = done["output"] or {}
    code: str | None = output.get("code")
    assert (done["outcome"], code, len(asks)) == ("error", "role_required", 1), (done, docs.asked)


@pytest.mark.parametrize("entry", ["split", "extract"])
async def test_a_401_from_permissions_changing_mid_run_is_asked_again_and_the_step_finishes(
    engine: AsyncEngine, settings: Settings, entry: str
) -> None:
    """The team's roles changed after the run's token was issued, so documents-service answers 401 `permissions_changed`
    (ops_identity resolve.py) to that token; the next ask is made with a current one and passes. Taking the error port
    on the 401 failed a run that a second ask would have finished."""
    tenant = f"t-{uuid4().hex[:8]}"
    docs = CountedDocuments(pages={"fil_9": ["Levy notice"]}, segments={"fil_9": NOTICES}, stale=1)
    run_id = await (_split_run(engine, tenant) if entry == "split" else _extract_run(engine, tenant, [1]))
    w = _worker(engine, settings)
    w.host.ports.documents = DocumentsExtractions(docs.client(), EngineTransactions(engine))  # type: ignore[assignment]
    await drain(w)
    done = await _run(engine, tenant, run_id)
    asks = [a for a in docs.asked if a.startswith("POST ")]
    assert (done["outcome"], len(asks)) == ("ok", 2), (done, docs.asked)
