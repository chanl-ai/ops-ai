"""models-service in-process on the compose PostgreSQL (`make db-up`), migrated by its own chain and seeded, and on a
scratch SQL Server database holding the chain's golden DDL when OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD are set
(ops_store.testing): every test that asks for `database_url` runs on both."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import Header, Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_access import ANY_TEAM, INSTALL_CELL, OWNER, builtin_roles_for, encode_grid
from ops_identity import Principal, dev_service_signer
from ops_identity.fastapi import current_principal, current_tenant_caller
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_identity.testing import service_token as lasting_service_token
from ops_models.app import create_models_app
from ops_models.seed import seed
from ops_models.store import Aliases, Providers
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings
from ops_service_kit.testapps import released_apps
from ops_service_kit.testdb import isolate_from_stack, refusal, use_worker_database
from ops_store import hang_watch, isolation
from ops_store.database import open_database
from ops_store.testing import DATABASES, NO_SQL_SERVER, postgresql_only, sql_server_schema

ROOT = Path(__file__).parents[1]
# agents-service's Ed25519 token for models-service's internal routes (dev key, dev only), naming its tenant. It holds
# settings:view, as agents-service's model picker claims it, so it reads the account's connections and aliases; only an
# account admin (ADMIN) changes them.
READS = ["settings:view"]
# Every alias version carries a price: the test models are not in the catalog, which would price them.
PRICE = {"inputPerMillion": "1.25", "outputPerMillion": "10"}
SERVICE = {
    "Authorization": "Bearer "
    + lasting_service_token(
        dev_service_signer(),
        service="agents",
        audience="models",
        tenant_id="local",
        ttl_s=TEST_TOKEN_TTL_S,
        scopes=[*READS, "models:budgets"],
    )
}
# The seeded account's admin, signed in (`people`): the one who connects providers and makes aliases.
ADMIN = {"X-Test-Person": "admin"}


def admin_as(tenant: str) -> dict[str, str]:
    """`tenant`'s account admin, signed in."""
    return {**ADMIN, "X-Tenant-Id": tenant}


async def save_key(client: Any, name: str, value: str, headers: dict[str, str] | None = None) -> None:
    """Saves `name` as the account's own provider key through its route: an account's call is signed only with a key
    the account saved, while the dev settings keys answer the install's shared scope alone."""
    r = await client.put(f"/v1/provider-keys/{name}", json={"value": value}, headers=headers or ADMIN)
    assert r.status_code == 200, r.text


# A caller's own tenant, as every real caller names it: the call log is that tenant's, read by its service token.
LOCAL = {"X-Tenant-Id": "local"}


# The test accounts' own scripted connection and bank aliases: alias -> (kind, model, cleared sensitivity, prices).
SCRIPTED = "prov_scripted"
BANK_ALIASES: dict[str, tuple[str, str, str, str, str]] = {
    "bank-standard": ("chat", "scripted-standard", "confidential", "1.25", "10"),
    "bank-reasoning": ("chat", "scripted-reasoning", "internal", "5", "20"),
    "bank-embed": ("embedding", "scripted-embed", "confidential", "0.10", "0"),
}


def connection_id(tenant: str) -> str:
    """The scripted connection's id in `tenant`: an id is unique across the install, so each account gets its own;
    `local` keeps the plain id the tests name."""
    return SCRIPTED if tenant == "local" else f"{SCRIPTED}_{tenant}"


async def accounts(engine: Any, *tenants: str) -> None:
    """Each of `tenants` with a scripted connection and the bank aliases of its own, written as that account; rows it
    holds are left alone."""
    providers, aliases = Providers(engine), Aliases(engine)
    for tenant in tenants:
        pid = connection_id(tenant)
        with isolation.scope(tenant, None):
            row = {"id": pid, "name": "scripted", "type": "scripted", "base_url": None, "key_ref": None}
            await providers.ensure({**row, "created_at": "2026-01-01T00:00:00Z"})  # type: ignore[typeddict-item]
            for name, (kind, model, ceiling, price_in, price_out) in BANK_ALIASES.items():
                fields = {
                    "provider_id": pid,
                    "model_id": model,
                    "cleared_sensitivity": ceiling,
                    "input_per_million": Decimal(price_in),
                    "output_per_million": Decimal(price_out),
                }
                await aliases.create(name, kind, fields)  # type: ignore[arg-type]


@asynccontextmanager
async def as_account(engine: AsyncEngine, tenant: str) -> AsyncGenerator[AsyncConnection]:
    """One transaction as `tenant`'s service reads and writes: on SQL Server the tenant policy hides and refuses
    another account's rows even for the database owner, so raw SQL on a per-account table runs here."""
    with isolation.scope(tenant, None):
        async with isolation.isolated_tx(engine, role="ops_models_tenant") as c:
            yield c


def service_as(tenant: str) -> dict[str, str]:
    token = lasting_service_token(
        dev_service_signer(),
        service="agents",
        audience="models",
        tenant_id=tenant,
        ttl_s=TEST_TOKEN_TTL_S,
        scopes=[*READS, "models:budgets"],
    )
    return {"Authorization": f"Bearer {token}"}


# A service token naming `tenant`, for a test that calls as another tenant's service.
service_token = service_as


def people(tenant: str, *, owner: bool = False) -> Any:
    """A person signed in to `tenant` with the role X-Role names in the team X-Team-Id names (admin of team_security
    is the account admin); with `owner` or `X-Owner` also the workspace's Owner (the install admin), as an install's
    first admin is. A request with a bearer token (a service) is resolved as usual."""

    async def as_person(
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
        x_team_id: Annotated[str | None, Header()] = None,
        x_role: Annotated[str | None, Header()] = None,
        x_owner: Annotated[str | None, Header()] = None,
    ) -> Principal:
        if authorization:
            return await current_principal(request, authorization=authorization)
        team = x_team_id or "team_security"
        held = list(builtin_roles_for(x_role or "admin", security_team=team == "team_security"))
        p = Principal(
            kind="person",
            sub="usr_nadia",
            email="nadia@harborpine.example",
            name="nadia",
            tenant_id=tenant,
            team_id=team,
            team_ids=[team],
            roles={team: x_role or "admin"},
            access={team: held, **({ANY_TEAM: [OWNER.id]} if owner or x_owner else {})},
            # The install's own account's Owner holds install.manage in its stored grid, which platform-service puts in
            # the token's grids; the built-in Owner seed leaves it out, so an Owner of any other account has none.
            grids={OWNER.id: encode_grid([*OWNER.grants, INSTALL_CELL])} if x_owner else {},
            scopes=[],
            auth_method="session",
            # The workspace's Security team, which platform-service names in every person's token.
            security_team="team_security",
        )
        # As the real dependency does: the request acts in the person's tenant and team, which the database holds
        # provider keys to.
        isolation.enter_caller(p, dev=False)
        return p

    return as_person


def admins(real: Any) -> Any:
    """`real` (a caller dependency), except that a request marked X-Test-Person is that role, signed in to the account
    X-Tenant-Id names (default the seeded one), as `people` resolves it."""

    async def caller(
        request: Request,
        *,
        authorization: Annotated[str | None, Header()] = None,
        x_api_key: Annotated[str | None, Header()] = None,
        x_team_id: Annotated[str | None, Header()] = None,
        x_test_person: Annotated[str | None, Header()] = None,
        x_tenant_id: Annotated[str | None, Header()] = None,
    ) -> Principal:
        if x_test_person is None:
            return await real(request, authorization=authorization, x_api_key=x_api_key, x_team_id=x_team_id)
        return await people(x_tenant_id or "local")(request, None, x_team_id, x_test_person)

    return caller


def pytest_configure(config: pytest.Config) -> None:
    use_worker_database()
    hang_watch.register(config)
    isolate_from_stack()
    # Before any fixture or migration: the test database only, never the live one (ops_service_kit.testdb).
    if (why := refusal(Settings().database_url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.exit(why, returncode=4)
    config.addinivalue_line("markers", "postgresql_only(why): runs on PostgreSQL only, for the reason given")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    keep, dropped = postgresql_only(items)
    if dropped:
        config.hook.pytest_deselected(items=[i for i in items if i not in keep])
        items[:] = keep
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        for nodeid, why in dropped:
            if terminal is not None:
                terminal.write_line(f"postgresql only: {nodeid}: {why}")


@pytest.fixture(scope="session", params=DATABASES)
def database_url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("models", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as url:
        if url is None:
            pytest.skip(NO_SQL_SERVER)
        yield url


# SQL Server has no row_security setting: the administrator turns the call log's tenant policy off, in the transaction,
# when the policy exists (models_0012 adds it). Deferred in EXEC, as SQL Server resolves the name when it compiles.
CALL_LOG_POLICY = "ops_security.model_call_log_tenant"
_MSSQL_POLICY = (
    f"IF OBJECT_ID(N'{CALL_LOG_POLICY}', N'SP') IS NOT NULL "
    f"EXEC (N'ALTER SECURITY POLICY {CALL_LOG_POLICY} WITH (STATE = {{}})')"
)


@asynccontextmanager
async def past_the_call_log_policy(c: AsyncConnection) -> AsyncGenerator[None]:
    """The database owner's statements in this block read and write the call log past its tenant policy."""
    if c.dialect.name != "mssql":
        await c.execute(sa.text("SET LOCAL row_security = off"))
        yield
        return
    await c.execute(sa.text(_MSSQL_POLICY.format("OFF")))
    yield
    await c.execute(sa.text(_MSSQL_POLICY.format("ON")))


@dataclass
class Models:
    client: httpx.AsyncClient
    engine: AsyncEngine
    app: Any = None

    async def key(self, budget: str = "1", **extra: Any) -> tuple[str, str]:
        """A fresh key for a unique identity; returns (id, secret)."""
        # After "_", a run of digits is never masked as an account number in the log lines tests read.
        key_id = f"workflow:test_{uuid4().hex[:8]}"
        body = {"id": key_id, "kind": "workflow", "budget": budget, **extra}
        r = await self.client.post("/v1/models/keys", json=body, headers=SERVICE)
        assert r.status_code == 201, r.text
        return key_id, str(r.json()["data"]["secret"])

    async def complete(self, secret: str, alias: str = "bank-standard", **headers: str) -> httpx.Response:
        return await self.send(secret, alias, None, headers)

    async def complete_short(self, secret: str, **headers: str) -> httpx.Response:
        """A chat call that asks for one reply token, so a key's caps hold it at a tiny amount instead of the
        4,096-token ceiling a call with no limit is held at."""
        return await self.send(secret, "bank-standard", 1, headers)

    async def send(self, secret: str, alias: str, max_tokens: int | None, headers: dict[str, str]) -> httpx.Response:
        body: dict[str, Any] = {
            "model": alias,
            "messages": [{"role": "user", "content": "Summarise the dispute for case DSP-2210 please"}],
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        return await self.client.post(
            "/v1/models/chat/completions",
            json=body,
            # As the seeded account unless a test names another: every alias is an account's.
            headers={"Authorization": f"Bearer {secret}", **LOCAL, **headers},
        )

    async def calls(self, key_id: str, tenant: str = "local") -> list[dict[str, Any]]:
        """The key's calls that `tenant` made, every page of them, read with a service token naming it."""
        found: list[dict[str, Any]] = []
        page = 1
        while True:
            params = {"keyId": key_id, "page": page}
            r = await self.client.get("/v1/models/calls", params=params, headers=service_as(tenant))
            body = r.json()["data"]
            found += body["data"]
            if not body["pagination"]["hasNext"]:
                return found
            page += 1

    async def spent(self, key_id: str) -> Decimal:
        listed = await self.client.get("/v1/models/keys", params={"ids": key_id}, headers=SERVICE)
        keys = listed.json()["data"]["data"]
        return Decimal(next(k for k in keys if k["id"] == key_id)["spent"])


URL = "/v1/models/chat/completions"


async def hangs_up(
    app: Models,
    body: dict[str, Any],
    headers: dict[str, str],
    *,
    after: int,
    slow: bool = False,
    stays: asyncio.Event | None = None,
    gone: asyncio.Event | None = None,
) -> None:
    """Sends a call straight to the app, as a server does, and hangs up once `after` pieces of the reply have come:
    with none, as the reply's head comes. A `slow` caller leaves while the last of them, with none the head, is still
    being sent; one that `stays` reads no further and sets it instead. Setting `gone` hangs up at any time."""
    asked = [{"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}]
    came: list[bytes] = []
    gone = gone or asyncio.Event()

    async def receive() -> dict[str, Any]:
        if asked:
            return asked.pop()
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if piece := message.get("body"):
            came.append(piece)
        if len(came) >= after:
            (stays or gone).set()
            if slow:
                await asyncio.Event().wait()

    sent = {"host": "models", "content-type": "application/json", **headers}
    scope = {
        "type": "http",
        # A server on this version tells the app of a caller who left by a message, as uvicorn does.
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()],
        "client": ("127.0.0.1", 1),
        "server": ("models", 80),
    }
    await asyncio.wait_for(app.app(scope, receive, send), 20)


async def one_row(app: Models, key_id: str) -> dict[str, Any]:
    """The key's one call, once it is written."""
    rows: list[dict[str, Any]] = []
    for _ in range(250):
        if rows := await app.calls(key_id):
            break
        await asyncio.sleep(0.02)
    assert len(rows) == 1, rows
    return rows[0]


# An OpenAI answer in several message items, and the fake that gives it.
NOTE = "Send the wire ID and how long to hold it (up to 72 hours)."
SHOWN = "I need the wire ID to place the hold."
WITH_AN_EFFORT: dict[str, Any] = {
    "messages": [{"role": "user", "content": "Hold it"}],
    "tools": [{"type": "function", "function": {"name": "place_wire_hold", "parameters": {"type": "object"}}}],
    # With tools and an effort the call goes by the Responses API on any address.
    "reasoning_effort": "low",
}


def said(at: int, phase: str, text: str) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "output_text", "text": text, "annotations": []}]
    return {
        "id": f"msg_{at}",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": content,
        "phase": phase,
    }


def whole(items: list[dict[str, Any]]) -> dict[str, Any]:
    usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    made = {"id": "resp_1", "object": "response", "created_at": 1, "model": "gpt-5.4-mini", "status": "completed"}
    return {**made, "output": items, "usage": usage, "tools": [], "tool_choice": "auto", "parallel_tool_calls": True}


def events(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = [{"type": "response.created", "response": {**whole([]), "status": "in_progress"}}]
    for at, item in enumerate(items):
        opened: dict[str, Any] = {**item, "content": []} if item["type"] == "message" else {**item, "arguments": ""}
        sent.append({"type": "response.output_item.added", "output_index": at, "item": opened})
        if item["type"] == "message":
            part = {"output_index": at, "item_id": item["id"], "content_index": 0}
            for word in item["content"][0]["text"].split(" "):
                delta = word if word == item["content"][0]["text"].split(" ")[0] else f" {word}"
                sent.append({"type": "response.output_text.delta", **part, "delta": delta})
        else:
            part = {"output_index": at, "item_id": item["id"]}
            sent.append({"type": "response.function_call_arguments.delta", **part, "delta": item["arguments"]})
        sent.append({"type": "response.output_item.done", "output_index": at, "item": item})
    return [*sent, {"type": "response.completed", "response": whole(items)}]


@asynccontextmanager
async def openai_answering(items: list[dict[str, Any]]) -> AsyncGenerator[str]:
    """OpenAI on this machine, answering with `items`, as events when asked for a stream."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        fields = {name.lower(): value.strip() for name, _, value in (line.partition(":") for line in head[1:])}
        asked = json.loads(await reader.readexactly(int(fields.get("content-length", 0))))
        kind = "text/event-stream" if asked.get("stream") else "application/json"
        lines = [f"data: {json.dumps(e)}\n\n" for e in events(items)]
        body = ("".join(lines) if asked.get("stream") else json.dumps(whole(items))).encode()
        writer.write(f"HTTP/1.1 200 OK\r\ncontent-type: {kind}\r\nconnection: close\r\n".encode())
        writer.write(b"content-length: %d\r\n\r\n%s" % (len(body), body))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"


@pytest.fixture
async def models(database_url: str) -> AsyncIterator[Models]:
    # open_database, as __main__ opens it: its listeners count each request's statements and transactions.
    engine = open_database(database_url)
    await seed(engine)
    await accounts(engine, "local")
    app = create_models_app(engine, overlap_seconds=2)
    app.dependency_overrides[current_principal] = admins(current_principal)
    app.dependency_overrides[current_tenant_caller] = admins(current_tenant_caller)
    # Every JSON response is checked against the app's own OpenAPI document.
    hooks = {"response": [response_checker(app)]}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://models", event_hooks=hooks) as client:
        yield Models(client, engine, app)
    await engine.dispose()


@pytest.fixture(autouse=True)
def _release_apps() -> Iterator[None]:
    yield from released_apps()
