"""A knowledge source's file passed through the gateway as it arrives, on POST /v1/calls/stream: a large file is held
in memory, arrives changed or carries the connection's credential in its fields, a caller that syncs no source is
answered, a file of another size than the one named reads as whole, a failure the app reports inside a 200 answer is
passed on as the file, and a download nobody waits for stays open. The file store is an in-process stand-in behind the
real routes, OPA and plugin executor; its plugin names where the app reports a failure (`error_when`)."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import tracemalloc
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_plugin_sdk.loader import Loaded
from ops_service_kit.settings import Settings
from ops_tools.plugins import carrier, executor
from ops_tools.plugins.host import PluginHost
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings

from .conftest import build_app, opa_client, service_headers
from .plugin_stream import plugin as file_store
from .test_plugin_sign_in import TEAM, TOKEN, admin
from .test_review_decisions import introspect, jwks

MB = 1024 * 1024
FILE_BYTES, MAX_GROWTH = 40 * MB, 5 * MB
CHUNK = 64 * 1024
STREAMED = "application/vnd.ops-ai.item+stream"
# What kb-service's token holds when it syncs a source.
SYNC_SCOPES = ["tools:view", "tools:run", "knowledge:run"]
RUN = {"act": "source:files", "environment": "live"}


def pattern(size: int) -> Iterator[bytes]:
    """`size` bytes made as they are read, each chunk unlike the others, so a lost or repeated one changes the hash."""
    for n in range(0, size, CHUNK):
        yield (n.to_bytes(8, "big") * (CHUNK // 8))[: size - n]


@dataclass
class Body(httpx.AsyncByteStream):
    size: int
    # What it holds instead of the pattern.
    content: bytes | None = None
    closed: bool = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in pattern(self.size) if self.content is None else [self.content]:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class FileStore:
    """The stand-in app: it redirects a file to its download host, which names the credential it was asked with."""

    asked: list[str] = field(default_factory=list[str])
    holds: int = FILE_BYTES
    # The size it lists for a file whose download names no length; None when the download names its own.
    listed: int | None = None
    # Set by a test for an app that answers this JSON where the file should be.
    error_page: bytes | None = None
    # Set by a test for an app that answers the file at once, with no redirect, but only when the event is set.
    late: asyncio.Event | None = None
    opened: list[Body] = field(default_factory=list[Body])
    requests: list[asyncio.Task[Any]] = field(default_factory=list[asyncio.Task[Any]])

    async def answer(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(f"{request.url.host}{request.url.path}")
        if self.late is not None:
            task = asyncio.current_task()
            assert task is not None
            self.requests.append(task)
            await self.late.wait()
        elif request.url.host == "api.files.test":
            return httpx.Response(302, headers={"location": f"https://download.files.test{request.url.path}"})
        size = self.holds if self.error_page is None else len(self.error_page)
        headers = {
            "content-type": "application/octet-stream" if self.error_page is None else "application/json",
            **({"content-length": str(size)} if self.listed is None else {"x-listed-size": str(self.listed)}),
            "x-requested-by": request.headers.get("authorization", "nobody"),
        }
        self.opened.append(Body(size, self.error_page))
        return httpx.Response(200, headers=headers, stream=self.opened[-1])


@dataclass
class Answer:
    """An answer read chunk by chunk: up to its first newline kept, the rest only counted and hashed."""

    status: int = 0
    headers: dict[str, str] = field(default_factory=dict[str, str])
    line: bytes = b""
    size: int = 0
    sha256: Any = field(default_factory=hashlib.sha256)
    received: int = 0
    finished: bool = False
    _in_file: bool = False

    async def receive_part(self, message: Any) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            return
        chunk = bytes(message.get("body", b""))
        self.received += len(chunk)
        if not self._in_file:
            head, newline, chunk = chunk.partition(b"\n")
            self.line += head
            self._in_file = bool(newline)
        self.size += len(chunk)
        self.sha256.update(chunk)
        self.finished = not message.get("more_body", False)

    @property
    def complete(self) -> bool:
        """Whether an HTTP client takes the answer for whole: it counts to Content-Length and reads no further."""
        return self.received >= int(self.headers["content-length"])


@dataclass
class Rig:
    app: FastAPI
    store: FileStore

    async def call(self, path: str, headers: dict[str, str], *, key: str, run: dict[str, str] = RUN) -> Answer:
        """The app driven as a server drives it: httpx's ASGI transport would hold the whole body."""
        tool = file_store.manifest.operation("get_file")
        body = json.dumps({"tool": tool, "input": {"id": "f1"}, "key": key, "runContext": run})
        given = {**headers, "content-type": "application/json", "host": "tools"}
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
            "headers": [(k.lower().encode(), v.encode()) for k, v in given.items()],
            "client": ("127.0.0.1", 1), "server": ("tools", 80),
        }  # fmt: skip
        sent = False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if sent:
                await asyncio.Event().wait()  # the caller stays connected until the answer ends
            sent = True
            return {"type": "http.request", "body": body.encode(), "more_body": False}

        answer = Answer()
        async with asyncio.timeout(60):
            try:
                await self.app(scope, receive, answer.receive_part)
            except Exception:
                # An answer that breaks off raises after its start; what was sent until then is what a client reads.
                if not answer.status:
                    raise
        return answer


@pytest.fixture
async def rig(engine: AsyncEngine, seed: dict[str, Any], tenant: str) -> AsyncIterator[Rig]:
    """The gateway with the file store turned on for the team, signed in with its token."""
    settings, store = Settings(), FileStore()
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(
            audience="tools",
            verifiers=service_verifiers(settings, "tools"),
            scopes={**settings.service_scopes, "kb": SYNC_SCOPES},
        ),
    )
    host = PluginHost(
        ModuleStore(engine), PluginBindings(engine), {}, [Loaded("stream", file_store, None)], ConnectionStore(engine)
    )
    async with opa_client() as opa, httpx.AsyncClient(transport=httpx.MockTransport(store.answer)) as upstream:
        app = build_app(engine, seed, tenant, opa=opa, upstream=upstream, auth=auth, plugins=host)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as client,
        ):
            on = {"enabled": True, "credentials": {"token": TOKEN}}
            r = await client.put(f"/v1/apps/plugin:{file_store.manifest.id}/team", json=on, headers=admin(tenant))
            assert r.status_code == 200, r.text
            store.asked.clear()
            yield Rig(app, store)


async def test_a_large_file_passes_through_unchanged_without_being_held_in_memory(rig: Rig, tenant: str) -> None:
    """A source's large file was refused or held whole in the gateway's memory. The ordinary call still refuses it."""
    sync = service_headers(tenant, "kb", SYNC_SCOPES, TEAM)
    gc.collect()
    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        got = await rig.call("/v1/calls/stream", sync, key="streamed")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert got.status == 200, (got.status, got.line)
    assert got.headers["content-type"] == STREAMED, (got.headers, got.line)
    assert rig.store.asked == ["api.files.test/files/f1", "download.files.test/files/f1"]

    # The fields arrive first, as the ordinary call answers them, with the credential the store repeated masked.
    item = json.loads(got.line)["output"]
    assert (item["id"], item["encoding"], item["size"]) == ("f1", "stream", FILE_BYTES), item
    assert TOKEN not in got.line.decode() and "[secret]" in item["metadata"]["requested_by"], item

    expected = hashlib.sha256()
    for chunk in pattern(FILE_BYTES):
        expected.update(chunk)
    assert (got.complete, got.size, got.sha256.hexdigest()) == (True, FILE_BYTES, expected.hexdigest())
    assert int(got.headers["content-length"]) == len(got.line) + 1 + FILE_BYTES
    grew = peak - before
    assert grew < MAX_GROWTH, f"the gateway's memory grew by {grew / MB:.1f} MB while a 40 MB file passed"

    whole = await rig.call("/v1/calls", sync, key="whole")
    assert whole.headers["content-type"] == "application/json", whole.headers
    refused = json.loads(whole.line)["data"]
    assert (refused["ok"], refused["output"]["error"]["code"]) == (False, "RESPONSE_TOO_LARGE"), refused


@pytest.mark.parametrize(
    ("caller", "status"),
    [("an agent", 403), ("a workflow", 403), ("a person", 401), ("nobody", 401), ("kb-service", 200)],
)
async def test_only_a_service_that_syncs_sources_is_answered(rig: Rig, tenant: str, caller: str, status: int) -> None:
    """The route admits a service holding knowledge:run and refuses every other caller before the app is asked."""
    # Both arrive with agents-service's token, holding every scope it may hold.
    agents = service_headers(tenant, scopes=Settings().service_scopes["agents"], team=TEAM)
    headers = {
        "an agent": agents,
        "a workflow": agents,
        "a person": admin(tenant),
        "nobody": {},
        "kb-service": service_headers(tenant, "kb", SYNC_SCOPES, TEAM),
    }[caller]
    run = {**RUN, "thread": "run-1", "step": "fetch"} if caller == "a workflow" else RUN
    got = await rig.call("/v1/calls/stream", headers, key="s1", run=run)
    assert got.status == status, (got.status, got.line)
    assert bool(rig.store.asked) == (status == 200), rig.store.asked


@pytest.mark.parametrize(
    ("listed", "holds"),
    [(0, 10), (CHUNK, 2 * CHUNK), (2 * CHUNK, CHUNK)],
    ids=["listed empty", "larger than listed", "smaller than listed"],
)
async def test_a_file_of_another_size_than_listed_never_reads_as_complete(
    rig: Rig, tenant: str, listed: int, holds: int
) -> None:
    """A file larger than its listed size was cut at that size and read as whole, so a source indexed part of it."""
    rig.store.listed, rig.store.holds = listed, holds
    got = await rig.call("/v1/calls/stream", service_headers(tenant, "kb", SYNC_SCOPES, TEAM), key="s1")
    assert (got.status, got.headers["content-type"]) == (200, STREAMED), (got.headers, got.line)
    assert not got.complete, f"{got.received} bytes sent of the {got.headers['content-length']} named, read as whole"
    assert [b.closed for b in rig.store.opened] == [True]


@pytest.mark.parametrize("listed", [None, CHUNK], ids=["names its length", "names no length"])
async def test_a_failure_reported_inside_a_200_answer_fails_the_call(rig: Rig, tenant: str, listed: int | None) -> None:
    """An app that answered 200 with a JSON error in place of the file had that error passed on as the file, so a
    source indexed it. The streamed call fails with the error the ordinary call gives for the same answer."""
    rig.store.error_page, rig.store.listed = json.dumps({"error": "file_locked"}).encode(), listed
    sync = service_headers(tenant, "kb", SYNC_SCOPES, TEAM)
    whole = json.loads((await rig.call("/v1/calls", sync, key="whole")).line)["data"]
    assert whole["ok"] is False and "file_locked" in whole["output"]["error"]["message"], whole

    got = await rig.call("/v1/calls/stream", sync, key="streamed")
    assert got.headers["content-type"] == "application/json", (got.headers["content-type"], got.line)
    failed = json.loads(got.line)["data"]
    assert (failed["ok"], failed["output"]) == (False, whole["output"]), failed


async def test_a_download_answered_after_the_wait_for_it_ended_is_closed(
    rig: Rig, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app that answered after the call had failed left its download open, holding a connection for good."""
    monkeypatch.setattr(executor, "DEADLINE_S", 0.2)
    rig.store.late = asyncio.Event()
    got = await rig.call("/v1/calls/stream", service_headers(tenant, "kb", SYNC_SCOPES, TEAM), key="s1")
    assert json.loads(got.line)["data"]["ok"] is False, got.line
    assert len(rig.store.requests) == 1

    rig.store.late.set()
    _, running = await asyncio.wait(rig.store.requests, timeout=10)
    assert not running
    assert all(b.closed for b in rig.store.opened), "the late download was left open"

    # One that starts as the call ends, too late to be cancelled.
    ended, body = carrier.Carrier(), Body(10)
    await ended.close()
    await ended.hold(httpx.Response(200, stream=body))
    assert body.closed, "a download given to a closed carrier was left open"
