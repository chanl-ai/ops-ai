"""Who a knowledge base's file is read for, on each route a `read_file` call arrives by: a person or an API key at the
team's MCP address, and a function's own call on the code-run route. Each asks `knowledge.view` of whoever is behind the
call; a run with nobody behind it reads as its team. files-service and documents-service are test_file_tools' fakes,
behind the real routes and the real gateway."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Implementation
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access.catalogue import Grant, encode_grid
from ops_files_client.testing import FakeFilesService
from ops_identity import ActingForPerson, Auth, Identity, Principal
from ops_identity.acting_for import HeldAccess
from ops_service_kit.settings import Settings
from ops_tools.code_runs import CodeExecutor, code_signer
from ops_tools.file_tools import FileTools
from ops_tools.modules.seed import load
from ops_tools.store.modules import ModuleStore
from ops_tools.tools import LocalToolRunner, ToolCaller

from . import conftest
from .conftest import build_app, no_keys, opa_client, service_headers

# pyright: reportPrivateUsage=false
from .test_file_tools import RATES, FakeDocuments, _no_wait

TEAM = "team_lending"
KEY = "ok_lending_key"
STAFF_RATES, LETTER = "staff-rates.txt", "levy-notice.txt"
LEVY = "Levy of 1,500.00 on account CHQ-2219"
RUN: list[Grant] = [("tools", "run", "all"), ("tools", "view", "all")]
# Each person's cells in the team: both may run its tools, one may also read its knowledge.
GRIDS: dict[str, list[Grant]] = {"clerk": RUN, "reader": [*RUN, ("knowledge", "view", "all")]}


def _held(who: str) -> HeldAccess:
    return {"roles": {TEAM: who}, "access": {TEAM: [who]}, "grids": {who: encode_grid(GRIDS[who])}}


def _signed_in(who: str, tenant: str) -> Principal:
    email = f"{who}@bank.test"
    return Principal(
        kind="person",
        sub=email,
        email=email,
        name=who,
        tenant_id=tenant,
        team_id=TEAM,
        team_ids=[TEAM],
        scopes=[],
        auth_method="session",
        **_held(who),
    )


class Callers(Identity):
    """Platform-service's sign-in answered from GRIDS: the bearer `ok_<who>` names the person, and KEY is the team's
    API key, introspected as platform-service would."""

    def __init__(self, tenant: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.tenant = tenant

    async def bearer(self, authorization: str | None, team: str | None = None, *, resource: str | None = None) -> Any:
        token = str(authorization).split()[-1]
        if token == KEY:
            return await super().bearer(authorization, team, resource=resource)
        return _signed_in(token.removeprefix("ok_"), self.tenant)


@dataclass
class Rig:
    engine: AsyncEngine
    seed: dict[str, Any]
    tenant: str
    documents: FakeDocuments
    # The team's knowledge base's file, and a letter anyone in the team may read.
    rates: str
    letter: str

    def app(self, opa: httpx.AsyncClient, **kw: Any) -> Any:
        return build_app(self.engine, self.seed, self.tenant, opa=opa, **kw)

    def mcp(self, opa: httpx.AsyncClient) -> Any:
        async def introspect(key: str) -> dict[str, Any] | None:
            return {
                "sub": f"key:{key}",
                "email": "",
                "name": "Lending key",
                "tenantId": self.tenant,
                "teamId": TEAM,
                "scopes": ["read", "write"],
                "apiKey": {"id": key, "target": None},
            }

        dev = Auth.for_dev(Settings(), audience="tools", name="dev", email="dev", tenant_id=self.tenant)
        identity = Callers(
            self.tenant,
            audience="tools",
            jwks=no_keys,
            introspect=introspect,
            dev_user=dev.identity.dev_user,
            services=dev.services,
        )
        return self.app(opa, auth=Auth(identity, dev.services), mcp=True)


def _session(app: Any, bearer: str) -> Client:
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://tools", headers={"Authorization": f"Bearer {bearer}"}
    )
    return Client(
        streamable_http_client(f"http://tools/mcp/{TEAM}", http_client=http),
        client_info=Implementation(name="pytest-assistant", version="1.0"),
        cache=None,
    )


@pytest.fixture
async def rig(
    engine: AsyncEngine,
    seed: dict[str, Any],
    tenant: str,
    catalog_tools: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Rig]:
    """A seeded tenant whose gateway reads files through the fakes: the team holds one knowledge file and one letter."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    files, documents = FakeFilesService(clean_on_write=("knowledge_source", "case_attachment")), FakeDocuments()
    ids: dict[str, str] = {}
    for name, text, purpose in ((STAFF_RATES, RATES, "knowledge_source"), (LETTER, LEVY, "case_attachment")):
        stored = await files.client().write(
            tenant, TEAM, name.encode(), name=name, mime="text/plain", purpose=purpose, uploaded_by="maya"
        )
        ids[name] = stored.file.id
        documents.texts[stored.file.id] = text
    tools = FileTools(files.client(service="tools", scopes=["files:view"]), documents.client(), sleep=_no_wait)
    monkeypatch.setattr(conftest, "LocalToolRunner", partial(LocalToolRunner, file_tools=tools))
    yield Rig(engine, seed, tenant, documents, ids[STAFF_RATES], ids[LETTER])


def _answer(result: Any, name: str) -> str:
    """What a tool result says, apart from its own call id and the name asked for."""
    said = {k: v for k, v in (result.structured_content or {}).items() if k != "callId"}
    return json.dumps([result.is_error, said], sort_keys=True).replace(name, "<name>")


async def test_a_knowledge_file_is_read_over_mcp_only_for_a_person_who_may_read_knowledge(rig: Rig) -> None:
    async with opa_client() as opa:
        app = rig.mcp(opa)
        async with app.router.lifespan_context(app):
            async with _session(app, "ok_reader") as c:
                may = await c.call_tool("read_file", {"file": rig.rates})
            async with _session(app, "ok_clerk") as c:
                by_id = await c.call_tool("read_file", {"file": rig.rates})
                by_name = await c.call_tool("read_file", {"file": STAFF_RATES})
                nobody_has = await c.call_tool("read_file", {"file": "no-such-file.txt"})
    assert may.is_error is False and (may.structured_content or {}).get("text") == RATES, may
    assert by_id.is_error is True and (by_id.structured_content or {}).get("code") == "role_required", by_id
    assert RATES not in str(by_id) and RATES not in str(by_name), (by_id, by_name)
    # By name the file is not found, in the words a name nobody has is answered with.
    assert _answer(by_name, STAFF_RATES) == _answer(nobody_has, "no-such-file.txt"), (by_name, nobody_has)


async def test_a_knowledge_file_is_not_read_over_mcp_for_an_api_key(rig: Rig) -> None:
    async with opa_client() as opa:
        app = rig.mcp(opa)
        async with app.router.lifespan_context(app), _session(app, KEY) as c:
            letter = await c.call_tool("read_file", {"file": rig.letter})
            by_id = await c.call_tool("read_file", {"file": rig.rates})
            by_name = await c.call_tool("read_file", {"file": STAFF_RATES})
    assert letter.is_error is False and (letter.structured_content or {}).get("text") == LEVY, letter
    assert by_id.is_error is True and (by_id.structured_content or {}).get("code") == "role_required", by_id
    assert by_name.is_error is True and RATES not in str(by_id) + str(by_name), (by_id, by_name)


async def test_a_functions_read_of_a_knowledge_file_asks_the_person_its_run_acts_for(rig: Rig) -> None:
    """The function's `ops.call` comes back on its own route with the run's token, minted as the gateway mints it for
    the call that started the run."""
    code = CodeExecutor(None, code_signer("test-secrets-key"))
    operation: Any = {"name": "summarise", "access": "read"}
    function: Any = {"source": "def main(i): ...", "bindings": ["read_file"]}

    def token(key: str, who: str | None) -> str:
        person = (
            ActingForPerson(sub=f"usr_{who}", email=f"{who}@bank.test", name=who, team_id=TEAM, access=_held(who))
            if who
            else None
        )
        caller = ToolCaller(tenant_id=rig.tenant, team_id=TEAM, sub="service:agents", kind="service", acting_for=person)
        return code.token(operation, function, caller, key, "test", module_team=TEAM)

    def pressed_run(who: str) -> str:
        """The token of a tool page's Real run: the person who pressed Run is the caller, and the person the call acts
        for is named without their rights."""
        me = _signed_in(who, rig.tenant)
        named = ActingForPerson(sub=me.sub, email=me.email, name=me.name, team_id=TEAM)
        caller = ToolCaller.of(me, acting_for=named)
        return code.token(operation, function, caller, f"console-{who}", "test", module_team=TEAM)

    async with opa_client() as opa:
        app = rig.app(opa, code=code)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as client,
        ):

            async def read(who: str | None, run: str | None = None) -> dict[str, Any]:
                r = await client.post(
                    "/v1/code-runs/calls",
                    json={"tool": "read_file", "input": {"file": rig.rates}},
                    headers={
                        **service_headers(rig.tenant, "runner", ["tools:run"], team=TEAM),
                        "X-Code-Run": run or token(f"run-{who}", who),
                    },
                )
                assert r.status_code == 200, r.text
                return r.json()["data"]

            as_team, clerk, reader = await read(None), await read("clerk"), await read("reader")
            console_clerk = await read("clerk", pressed_run("clerk"))
            console_reader = await read("reader", pressed_run("reader"))
    # A run with nobody behind it, such as a schedule's, reads as its team.
    assert as_team["ok"] is True and as_team["output"]["text"] == RATES, as_team
    assert clerk["ok"] is False and RATES not in json.dumps(clerk), clerk
    assert reader["ok"] is True and reader["output"]["text"] == RATES, reader
    # A tool page's Real run of the function reads with the rights of the person who pressed Run.
    assert console_clerk["ok"] is False and RATES not in json.dumps(console_clerk), console_clerk
    assert console_reader["ok"] is True and console_reader["output"]["text"] == RATES, console_reader
